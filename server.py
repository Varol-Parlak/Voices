"""Loopback web interface for Voices."""

import json
import os
import sqlite3
import tempfile
import time
from pathlib import Path
from uuid import UUID

from flask import Flask, Response, jsonify, request

from project_registry import configured_folders, register_project
from prompts import build_system_prompt
from providers import model_catalog
from tasks import TERMINAL, Tasks

BASE_DIR = Path(__file__).resolve().parent
PROFILES = BASE_DIR / "profiles"


def project_options():
    return configured_folders()


def voice_options():
    return {path.stem.removeprefix("p_"): path for path in PROFILES.glob("p_*.md")}


def create_app(database=None, *, permissions=None):
    app = Flask(__name__, static_folder=str(BASE_DIR / "templates"), static_url_path="")
    app.config.update(TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"], MAX_CONTENT_LENGTH=12 * 1024 * 1024)
    tasks = Tasks(database or BASE_DIR / "memory" / "tasks.sqlite3", permissions=permissions)

    @app.before_request
    def same_origin():
        origin = request.headers.get("Origin")
        if origin and origin != request.host_url.rstrip("/"):
            return jsonify(error="Open Voices directly on its local address."), 403

    @app.after_request
    def secure_response(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; "
            "frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.errorhandler(ValueError)
    def invalid(error):
        return jsonify(error=str(error)), 400

    @app.errorhandler(KeyError)
    def missing(_error):
        return jsonify(error="Task not found."), 404

    @app.get("/")
    def home():
        return app.send_static_file("index.html")

    @app.get("/api/options")
    def options():
        return jsonify(models=model_catalog(), projects=project_options(), voices=list(voice_options()),
                       gemini_configured=bool(os.getenv("GEMINI_API_KEY")))

    @app.post("/api/projects")
    def add_project():
        data = request.get_json()
        if not isinstance(data, dict):
            raise ValueError("Send the project folder as an object.")
        try:
            path, goal, created = register_project(data.get("path"))
        except (OSError, sqlite3.Error):
            return jsonify(error="Could not save the local project registry. Check its permissions."), 500
        return jsonify(path=path, goal=goal), 201 if created else 200

    @app.get("/api/tasks")
    def listing():
        return jsonify(tasks.list())

    @app.post("/api/tasks")
    def create():
        data = request.get_json()
        if not isinstance(data, dict):
            raise ValueError("Send task options as an object.")
        task = str(UUID(str(data.get("id", ""))))
        conversation = str(UUID(str(data.get("conversation", ""))))
        provider, model = data.get("provider"), data.get("model")
        mode, project, prompt = data.get("mode"), data.get("project"), data.get("prompt")
        if provider not in ("ollama", "gemini") or not isinstance(model, str) or not 0 < len(model) < 200:
            raise ValueError("Select a valid provider and model.")
        if provider == "gemini" and not os.getenv("GEMINI_API_KEY"):
            raise ValueError("Set GEMINI_API_KEY in the backend environment.")
        if provider == "gemini" and model not in model_catalog()["gemini"]:
            raise ValueError("Select a model configured in VOICES_GEMINI_MODELS.")
        flex = data.get("flex", False)
        if type(flex) is not bool:
            raise ValueError("Flex must be a boolean.")
        if mode not in ("read", "edit") or type(project) is not str:
            raise ValueError("Select a permission mode and project.")
        selected = project_options() if project else {}
        if (project and project not in selected) or (mode == "edit" and not project):
            raise ValueError("Select a configured project folder.")
        if type(prompt) is not str or not prompt.strip() or len(prompt) > 12000:
            raise ValueError("Enter a task of at most 12000 characters.")

        voice = data.get("voice") if isinstance(data.get("voice"), str) else None
        goal = selected.get(project)
        use_context = data.get("use_context") is True

        def system_for_task():
            persona, profile = "", ""
            voice_file = voice_options().get(voice)
            if voice_file:
                try:
                    with voice_file.open(encoding="utf-8") as stream:
                        persona = stream.read(2500)
                except (OSError, UnicodeError):
                    pass
            if goal and use_context:
                from context import get_goal_profile, load_goals
                try:
                    profile = get_goal_profile(goal, load_goals())
                except (OSError, ValueError):
                    pass
            return build_system_prompt(root=project or None, mode=mode, provider=provider, model=model,
                                       profile=profile, persona=persona)

        config = {"provider": provider, "model": model, "mode": mode, "project": project,
                  "flex": provider == "gemini" and flex, "goal": goal, "voice": voice,
                  "prompt": prompt, "use_context": use_context}
        return jsonify(tasks.create(task, conversation, config, build_system=system_for_task)), 202

    @app.get("/api/permissions")
    def permission_list():
        project = request.args.get("project")
        if project not in project_options():
            raise ValueError("Select a configured project folder.")
        return jsonify(rules=tasks.permissions.listing(project))

    @app.delete("/api/permissions")
    def permission_remove():
        data = request.get_json()
        if not isinstance(data, dict) or not isinstance(data.get("project"), str):
            raise ValueError("Select a configured project folder.")
        project = data["project"]
        if project not in project_options():
            raise ValueError("Select a configured project folder.")
        tasks.permissions.remove(project, data.get("id"))
        return jsonify(rules=tasks.permissions.listing(project))

    @app.get("/api/tasks/<task>")
    def detail(task):
        return jsonify(tasks.get(task))

    @app.post("/api/tasks/<task>/decision")
    def decision(task):
        data = request.get_json()
        if not isinstance(data, dict) or type(data.get("approved")) is not bool:
            raise ValueError("Specify the pending action ID and approval decision.")
        if "remember" in data and data["remember"] not in ("once", "task", "project"):
            raise ValueError("Remember must be once, task, or project.")
        tasks.decide(task, data.get("action"), data["approved"], data.get("remember"))
        return jsonify(tasks.get(task))

    @app.post("/api/tasks/<task>/cancel")
    def cancel(task):
        request.get_json()
        tasks.cancel(task)
        return jsonify(tasks.get(task))

    @app.post("/api/tasks/<task>/resume")
    def resume(task):
        request.get_json()
        tasks.resume(task)
        return jsonify(tasks.get(task))

    @app.post("/api/tasks/<task>/undo")
    def undo(task):
        request.get_json()
        return jsonify(tasks.undo(task))

    @app.get("/api/tasks/<task>/events")
    def events(task):
        tasks.get(task)
        after = max(0, int(request.headers.get("Last-Event-ID", "0")))

        def generate():
            cursor = after
            for _ in range(60):
                while batch := tasks.events(task, cursor):
                    for event in batch:
                        cursor = event["id"]
                        yield f"id: {cursor}\ndata: {json.dumps(event)}\n\n"
                if tasks.get(task)["status"] in TERMINAL:
                    # Terminal state and its event are committed together.
                    for event in tasks.events(task, cursor):
                        yield f"id: {event['id']}\ndata: {json.dumps(event)}\n\n"
                    yield "event: end\ndata: {}\n\n"
                    return
                yield ": heartbeat\n\n"
                time.sleep(0.5)

        return Response(generate(), mimetype="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.post("/upload_image")
    def upload_image():
        from vision.text_reader import read_text

        file = request.files.get("file")
        if not file or not file.mimetype.startswith("image/"):
            raise ValueError("Select an image.")
        prompt = request.form.get("prompt", "").strip()[:12000] or "Describe this image."
        with tempfile.NamedTemporaryFile(delete=False) as temporary:
            file.save(temporary)
            path = Path(temporary.name)

        def generate():
            try:
                yield from read_text(path, prompt)
            except Exception:
                yield "Image analysis failed. Start Ollama and check that minicpm-v is installed."
            finally:
                path.unlink(missing_ok=True)

        return Response(generate(), mimetype="text/plain")

    return app


if __name__ == "__main__":
    from context import start_background_watcher

    start_background_watcher()
    create_app().run(host="127.0.0.1", port=5500, debug=False)
