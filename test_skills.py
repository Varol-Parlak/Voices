import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from context_budget import summarized_messages
from prompts import build_system_prompt
from providers import clear_tool_results, message_text, tool_messages, user_message
from skills import catalog, discover, fit_result, load
from task_tools import execute, schemas, validate


def add_round(provider, messages, calls, results):
    if provider == "gemini":
        messages.append({"role": "model", "parts": [{"function_call": call} for call in calls]})
    else:
        messages.append({"role": "assistant", "tool_calls": [{"function": call} for call in calls]})
    messages.extend(tool_messages(provider, calls, results))


def tool_results(provider, messages):
    if provider == "gemini":
        return [part["function_response"]["response"] for item in messages for part in item.get("parts", [])
                if "function_response" in part]
    return [json.loads(item["content"]) for item in messages if item.get("role") == "tool"]


class SkillTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.root, self.app = base / "project", base / "app"
        self.root.mkdir()
        self.app.mkdir()
        self.project_skills = self.root / ".voices" / "skills"
        self.user_skills = self.app / "skills"
        patcher = patch("skills.APP_DATA", self.app)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_skill(self, name, description="Description", body="Instructions", *, user=False, frontmatter=None):
        folder = (self.user_skills if user else self.project_skills) / name
        folder.mkdir(parents=True)
        header = frontmatter if frontmatter is not None else f"---\nname: {name}\ndescription: {description}\n---\n"
        (folder / "SKILL.md").write_text(header + body, encoding="utf-8")
        return folder

    def test_frontmatter_and_progressive_disclosure(self):
        self.assertEqual(catalog(discover(self.root)), "")
        self.assertNotIn("# Skills", build_system_prompt(root=self.root))
        folder = self.write_skill("valid-1", body="Private guidance\n", frontmatter=(
            "\ufeff---\nname: 'valid-1'\ndescription: >-\n  First line.\n  Second line.\nignored: value\n---\n"
        ))
        self.write_skill("wrong-name", frontmatter="---\nname: mismatch\ndescription: Desc\n---\n")
        self.write_skill("Uppercase")
        self.write_skill("z" * 65)
        self.write_skill("missing-desc", frontmatter="---\nname: missing-desc\n---\n")
        self.write_skill("empty-desc", description='""')
        self.write_skill("unfinished", frontmatter="---\nname: unfinished\ndescription: Missing end\n")
        self.write_skill("duplicate", frontmatter="---\nname: duplicate\nname: duplicate\ndescription: Desc\n---\n")
        (self.root / "AGENTS.md").write_text("Project rules", encoding="utf-8")
        skills = discover(self.root)
        self.assertEqual(list(skills), ["valid-1"])
        self.assertEqual(skills["valid-1"].description, "First line. Second line.")
        system = build_system_prompt(root=self.root, profile="Profile")
        self.assertLess(system.index("Project rules"), system.index("# Skills"))
        self.assertLess(system.index("# Skills"), system.index("# Project profile"))
        self.assertIn("- valid-1: First line. Second line.", system)
        self.assertIn("approvals or permissions", system)
        self.assertNotIn("Private guidance", system)
        self.assertEqual(load(self.root, "valid-1"),
                         {"skill": "valid-1", "file": "SKILL.md", "text": "Private guidance\n", "truncated": False})
        (folder / "refs").mkdir()
        (folder / "refs" / "guide.txt").write_text("---\nSupporting text", encoding="utf-8")
        self.assertEqual(load(self.root, "valid-1", "refs/guide.txt")["text"], "---\nSupporting text")

    def test_sorted_caps_and_project_override(self):
        self.write_skill("skill-00", "User description", "User body", user=True)
        for index in reversed(range(45)):
            self.write_skill(f"skill-{index:02}", "é" * 300, "λ" * 16_001)
        found = discover(self.root)
        self.assertEqual(list(found), [f"skill-{index:02}" for index in range(40)])
        self.assertEqual(catalog(found), catalog(discover(self.root)))
        self.assertEqual(len(catalog(found).splitlines()), 42)
        self.assertEqual(found["skill-00"].description, "é" * 240)
        result = load(self.root, "skill-00")
        self.assertEqual(result["text"], "λ" * 16_000)
        self.assertTrue(result["truncated"])
        self.assertEqual(load(None, "skill-00")["text"], "User body")
        with self.assertRaisesRegex(ValueError, "Available skills: skill-00"):
            load(self.root, "skill-44")

    def test_smaller_tool_budget_keeps_structured_text(self):
        self.write_skill("sample", body='é"\n' * 100)
        result = load(self.root, "sample")
        capped = fit_result(result, 200)
        self.assertLessEqual(len(json.dumps(capped, ensure_ascii=False)), 200)
        self.assertEqual(capped["skill"], "sample")
        self.assertTrue(capped["truncated"])
        self.assertTrue(capped["text"])
        self.assertTrue(result["text"].startswith(capped["text"]))

    def test_tool_schema_and_default(self):
        for mode in ("read", "edit"):
            self.assertNotIn("use_skill", [tool["name"] for tool in schemas(mode)])
            spec = next(tool for tool in schemas(mode, skills=True) if tool["name"] == "use_skill")
            self.assertEqual(set(spec["parameters"]["properties"]), {"name", "file"})
            self.assertEqual(spec["parameters"]["required"], ["name"])
        self.assertNotIn("use_skill", [tool["name"] for tool in schemas("read", skills=True, explorer=True)])
        args = {"name": "sample"}
        self.assertEqual(validate(self.root, "read", "use_skill", args), {**args, "file": "SKILL.md"})
        with self.assertRaisesRegex(ValueError, "active task"):
            execute(self.root, "read", "use_skill", args, False, lambda *_: None, lambda: None, 1000)

    def test_load_rejects_escaping_and_unsupported_paths(self):
        folder = self.write_skill("sample")
        (folder / "data.json").write_text("{}", encoding="utf-8")
        for file in ("../../.env", r"..\..\.env", "../other.md", "/other.md", "C:/other.md", "C:other.md",
                     str(folder / "SKILL.md"), ".env.txt", ".git/config.txt", "data.json"):
            with self.subTest(file=file), self.assertRaises(ValueError):
                load(self.root, "sample", file)

    def test_symlinked_skills_and_files_are_rejected(self):
        folder = self.write_skill("sample")
        outside = self.app / "outside"
        outside.mkdir()
        external = outside / "secret.txt"
        external.write_text("outside", encoding="utf-8")
        (outside / "SKILL.md").write_text("---\nname: linked\ndescription: Outside\n---\n", encoding="utf-8")
        header = outside / "header.md"
        header.write_text("---\nname: linked-file\ndescription: Outside\n---\n", encoding="utf-8")
        linked_file = self.project_skills / "linked-file"
        linked_file.mkdir()
        try:
            (self.project_skills / "linked").symlink_to(outside, target_is_directory=True)
            (linked_file / "SKILL.md").symlink_to(header)
            (folder / "outside.md").symlink_to(external)
            (folder / "nested").symlink_to(outside, target_is_directory=True)
            (folder / "inside.md").symlink_to(folder / "SKILL.md")
        except (OSError, NotImplementedError):
            self.skipTest("This environment does not permit creating symlinks.")
        self.assertEqual(list(discover(self.root)), ["sample"])
        for file in ("outside.md", "nested/secret.txt", "inside.md"):
            with self.subTest(file=file), self.assertRaisesRegex(ValueError, "symlink"):
                load(self.root, "sample", file)

    def test_pinned_results_survive_clearing_until_oldest_exceeds_cap(self):
        skill = {"name": "use_skill", "id": "skill", "args": {"name": "sample"}}
        read = {"name": "read_file", "id": "read", "args": {"path": "notes.txt"}}
        for provider in ("ollama", "gemini"):
            with self.subTest(provider=provider):
                messages = [user_message(provider, "Request")]
                first = {"skill": "sample", "file": "SKILL.md", "text": "a" * 12_000}
                add_round(provider, messages, [skill, read], [first, {"text": "Notes"}])
                cleared, cut = clear_tool_results(provider, messages, 0, 0)
                retained, ordinary = tool_results(provider, cleared)
                self.assertEqual(retained, first)
                self.assertTrue(ordinary["cleared"])
                self.assertEqual(ordinary["args"], {"path": "notes.txt"})
                second = {**first, "file": "guide.md", "text": "b" * 12_001}
                add_round(provider, cleared, [skill], [second])
                capped, same_cut = clear_tool_results(provider, cleared, cut, 6)
                old, ordinary, new = tool_results(provider, capped)
                self.assertEqual(cut, same_cut)
                self.assertTrue(old["cleared"])
                self.assertTrue(ordinary["cleared"])
                self.assertEqual(new, second)
                self.assertEqual(tool_results(provider, messages)[0], first)
                if provider == "gemini":
                    self.assertEqual(capped[2]["parts"][0]["function_response"]["id"], "skill")

    def test_compaction_reinjects_loaded_files_without_duplicating_the_tail(self):
        self.write_skill("sample", body="Main instructions")
        loaded = load(self.root, "sample")
        other = {**loaded, "file": "details.md", "text": "Supporting instructions"}
        for provider in ("ollama", "gemini"):
            with self.subTest(provider=provider):
                skill = {"name": "use_skill", "args": {"name": "sample"}}
                read = {"name": "read_file", "args": {"path": "notes.txt"}}
                messages = [user_message(provider, "Request")]
                add_round(provider, messages, [skill], [loaded])
                add_round(provider, messages, [read], [{"text": "Notes"}])
                add_round(provider, messages, [skill], [other])
                data = {"provider": provider, "messages": messages, "prompt": "Request",
                        "skills_used": ["sample"], "skill_results": [loaded, other]}
                compacted = summarized_messages(data, "Summary")
                for current in (compacted, summarized_messages({**data, "messages": compacted}, "New summary")):
                    first = message_text(provider, current[0])
                    self.assertIn("Main instructions", first)
                    self.assertIn("Supporting instructions", first)
                    self.assertIn("lower priority", first)
                    self.assertNotIn("description:", first)
                    self.assertEqual(tool_results(provider, current)[0], {"text": "Notes"})
                    self.assertTrue(tool_results(provider, current)[1]["cleared"])
