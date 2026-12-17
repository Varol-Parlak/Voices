"""Measure first navigation and reload on synthetic histories. Never touches the user's DB."""

import json
import os
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import sync_playwright
from desktop import serve_locally
from server import create_app


def seed(path, count, turns):
    with closing(sqlite3.connect(path)) as db, db:
        for i in range(count):
            chat = str(uuid4())
            for j in range(turns):
                task = str(uuid4())
                payload = dict(
                    project="Voices",
                    mode="read",
                    provider="ollama",
                    model="demo",
                    prompt=f"Thread {i} turn {j}",
                    answer="x" * 4096,
                    changed=[],
                )
                db.execute(
                    "INSERT INTO tasks VALUES(?,?,?,?,?,?)",
                    (task, chat, "completed", i * turns + j, i * turns + j, json.dumps(payload)),
                )
                db.execute(
                    "INSERT INTO events(task,kind,data) VALUES(?,?,?)",
                    (task, "status", json.dumps(dict(status="completed"))),
                )


def wait_until(page, expression):
    end = time.monotonic() + 8
    while not page.evaluate(expression):
        if time.monotonic() >= end:
            raise AssertionError(expression)
        page.wait_for_timeout(25)


def benchmark(browser, path, count, turns):
    app = create_app(path)
    seed(path, count, turns)
    with serve_locally(app) as url:
        page = browser.new_page(viewport=dict(width=1200, height=700))
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(8000)
        page.add_init_script("""window.ready={};
          const mark=()=>{
            if (!ready.composer && document.querySelector('#msgInput:enabled')?.offsetWidth)
                ready.composer=Math.round(performance.now());
            if (document.querySelector('.folder-count')) ready.sidebar=Math.round(performance.now());
            else requestAnimationFrame(mark);
          };requestAnimationFrame(mark);""")
        for phase in ("first", "reload"):
            page.goto(url)
            wait_until(
                page, "ready.sidebar && document.querySelector('#modelLabel').textContent !== 'No model'"
            )
            stats = page.evaluate("""() => {
              const entries=performance.getEntriesByType('resource');
              return {...ready,requests:entries.length, bytes:entries.reduce((s,e)=>s+e.transferSize,0)
                + performance.getEntriesByType('navigation')[0].transferSize,
                history:entries.filter(e=>e.name.includes('/api/conversations')||e.name.includes('/api/tasks')).length};
            }""")
            print(count, turns, phase, stats, flush=True)
            assert stats["history"] == 0
        if count:
            folder = page.locator(".folder-name").first
            folder.focus()
            folder.press("Enter")
            page.locator(".conv-row").first.wait_for()
            assert page.locator(".conv-row").count() == min(30, count)
            if count == 500:
                page.locator("#historySearch").fill("Thread 499")
                wait_until(page, "document.querySelectorAll('.conv-row').length===1")
            page.locator(".conv-row").first.click()
            page.locator(".msg-user").first.wait_for()
            if turns > 10:
                page.locator("#earlier").wait_for()
                assert page.locator(".msg-user").count() == 10
        page.evaluate("localStorage.setItem('voices-sidebar-collapsed','1')")
        page.reload()
        page.wait_for_timeout(650)
        assert not page.evaluate(
            "performance.getEntriesByType('resource').some(e=>/api\\/(projects|conversations)/.test(e.name))"
        )
        page.close()
        assert not errors, errors


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as engine, patch(
        "server.project_options", return_value={"Voices": "Voices", "Second": "Second"}
    ), patch("server.voice_options", return_value={}), patch("providers.HTTPConnection", side_effect=OSError):
        browser = engine.chromium.launch(
            channel=os.getenv("VOICES_BROWSER_CHANNEL") or ("msedge" if sys.platform == "win32" else None)
        )
        for n, turns in [(0, 1), (500, 1), (1, 500)]:
            benchmark(browser, Path(folder) / f"{n}.sqlite3", n, turns)
        browser.close()
