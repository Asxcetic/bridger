"""Unit tests for On-device (AgentKind.LOCAL) Bridger chat mirroring & subagent nesting."""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
LOGGER_PATH = REPO_ROOT / "bridger" / "skills" / "bridger" / "scripts" / "ui_activity_logger.py"


def _load_logger():
    spec = importlib.util.spec_from_file_location("ui_activity_logger", LOGGER_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class TestOnDeviceChatMirror(unittest.TestCase):
    def setUp(self):
        self.mod = _load_logger()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.local_chats = Path(self.tmp.name) / "local_chats"
        self.chats_dir = Path(self.tmp.name) / "chats"
        self.chats_dir.mkdir(parents=True, exist_ok=True)
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "BRIDGER_LOCAL_CHATS_DIR": str(self.local_chats),
                "BRIDGER_CHATS_DIR": str(self.chats_dir),
                "BRIDGER_CHAT_STORE": "local",
                "BRIDGER_LOCAL_SUBAGENT_CHATS": "1",
                "BRIDGER_MIRROR_ZERO_TOKEN_CHATS": "1",
            },
            clear=False,
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def test_parent_uses_gemini_chat_title_from_registry_and_spawns_nested_child(self):
        (self.chats_dir / "bridger-chat-visibility.json").write_text(
            json.dumps({"slug": "bridger-chat-visibility", "title": "Bridger Chat Visibility"}),
            encoding="utf-8",
        )

        parent_p, child_p = self.mod.mirror_to_local_chat(
            task="task_probe_ondevice.md",
            mode="bash",
            exit_code="0",
            inp="ls -la /data/user/0/ai.antigem/files/local_chats",
            out="total 11\ndrwx------ media",
            project="bridger",
            workdir="/tmp/bridger",
            chat_slug="bridger-chat-visibility",
        )
        self.assertIsNotNone(parent_p)
        self.assertIsNotNone(child_p)

        parent = json.loads(Path(parent_p).read_text(encoding="utf-8"))
        child = json.loads(Path(child_p).read_text(encoding="utf-8"))

        self.assertEqual(parent["id"], "bridger_chat_bridger-chat-visibility")
        self.assertEqual(parent["title"], "Bridger Chat Visibility")
        self.assertEqual(len(parent["messages"]), 2)
        self.assertFalse(parent["messages"][1]["error"])

        self.assertEqual(child["parentConversationId"], parent["id"])
        self.assertEqual(child["subagentRole"], "Bash: probe_ondevice")
        self.assertEqual(child["subagentTypeName"], "bash")
        self.assertTrue(child["readOnly"])
        self.assertEqual(len(child["messages"]), 2)

    def test_second_run_appends_to_parent_and_creates_second_subagent_child(self):
        parent1, child1 = self.mod.mirror_to_local_chat(
            task="task_first_check.md",
            mode="harness",
            exit_code="0",
            inp="apply bundle",
            out="ok",
            project="bridger",
            workdir="/tmp/bridger",
            chat_slug="my-feature-chat",
        )
        parent2, child2 = self.mod.mirror_to_local_chat(
            task="task_fix_ui.md",
            mode="agent",
            agent="agy",
            exit_code="1",
            inp="fix drawer",
            out="compile error",
            project="bridger",
            workdir="/tmp/bridger",
            chat_slug="my-feature-chat",
        )
        self.assertEqual(parent1, parent2)
        self.assertNotEqual(child1, child2)

        parent = json.loads(Path(parent2).read_text(encoding="utf-8"))
        child = json.loads(Path(child2).read_text(encoding="utf-8"))
        self.assertEqual(parent["title"], "My Feature Chat")
        self.assertEqual(len(parent["messages"]), 4)
        self.assertTrue(parent["messages"][3]["error"])
        self.assertEqual(child["subagentRole"], "Agent (agy): fix_ui")
        self.assertEqual(child["subagentTypeName"], "agent:agy")
        self.assertTrue(child["messages"][1]["error"])

    def test_subagent_toggle_off_writes_only_parent(self):
        with mock.patch.dict(os.environ, {"BRIDGER_LOCAL_SUBAGENT_CHATS": "0"}):
            parent_p, child_p = self.mod.mirror_to_local_chat(
                task="task_quick.md",
                mode="mcp",
                exit_code="0",
                inp="notes_list",
                out="[]",
                project="bridger",
                workdir="/tmp/bridger",
                chat_slug="flat-chat",
            )
        self.assertIsNotNone(parent_p)
        self.assertIsNone(child_p)
        self.assertEqual(len(list(self.local_chats.glob("*.json"))), 1)



    def test_autostart_on_app_open_toggle(self):
        import subprocess
        autostart = REPO_ROOT / "bridger" / "skills" / "bridger" / "scripts" / "bridger_autostart.sh"
        bridge_dir = Path(self.tmp.name) / "bridge_test"
        bridge_dir.mkdir(parents=True, exist_ok=True)
        (bridge_dir / ".env").write_text("BRIDGER_AUTOSTART=1\nBRIDGER_AUTO_RESTART_ON_OPEN=0\n", encoding="utf-8")
        env = os.environ.copy()
        env["LOCAL_BRIDGE_DIR"] = str(bridge_dir)
        env["BRIDGE_ENV_FILE"] = str(bridge_dir / ".env")
        proc = subprocess.run(["bash", str(autostart), "--on-app-open", "--verbose"], capture_output=True, text=True, env=env, timeout=10)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("App-open auto-restart disabled", proc.stderr)



    def test_default_single_chat_per_gemini_chat(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BRIDGER_LOCAL_SUBAGENT_CHATS", None)
            p1, c1 = self.mod.mirror_to_local_chat(
                task="task_one.md",
                mode="bash",
                exit_code="0",
                inp="echo 1",
                out="1",
                project="bridger",
                workdir="/tmp/bridger",
                chat_slug="single-thread",
            )
            p2, c2 = self.mod.mirror_to_local_chat(
                task="task_two.md",
                mode="bash",
                exit_code="0",
                inp="echo 2",
                out="2",
                project="bridger",
                workdir="/tmp/bridger",
                chat_slug="single-thread",
            )
        self.assertEqual(p1, p2)
        self.assertIsNone(c1)
        self.assertIsNone(c2)
        self.assertEqual(len(list(self.local_chats.glob("*.json"))), 1)
        doc = json.loads(Path(p1).read_text(encoding="utf-8"))
        self.assertEqual(doc["title"], "Single Thread")
        self.assertEqual(len(doc["messages"]), 4)


if __name__ == "__main__":
    unittest.main()


class TestJarvisRunnerSingleChatReuse(unittest.TestCase):
    def _load_jarvis_runner(self):
        import importlib.util
        script = Path(__file__).resolve().parent.parent / "bridger" / "skills" / "bridger" / "scripts" / "jarvis_runner.py"
        spec = importlib.util.spec_from_file_location("jarvis_runner", str(script))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_chat_registry_key_prefers_chat_slug_over_project(self):
        jr = self._load_jarvis_runner()
        self.assertEqual(
            jr._chat_registry_key("agy", "projA", "bridger-chat-visibility"),
            "agy:chat:bridger-chat-visibility",
        )
        self.assertEqual(
            jr._chat_registry_key("agy", "projB", "bridger-chat-visibility"),
            "agy:chat:bridger-chat-visibility",
        )
        self.assertEqual(
            jr._chat_registry_key("agy", "projA", ""),
            "",
        )

    def test_empty_chat_slug_never_hijacks_existing_chat(self):
        jr = self._load_jarvis_runner()

        class ExplodingClient:
            def call_tool(self, name, args):
                raise AssertionError(f"Should not query Jarvis when chat_slug is empty: {name}")

        cid, busy = jr._find_reusable_project_chat(
            ExplodingClient(),
            "agy",
            "sss-revival-hunter-ch163",
            "[Bridge] sss-revival-hunter-ch163",
            chat_slug="",
        )
        self.assertIsNone(cid)
        self.assertFalse(busy)

    def test_find_reusable_chat_matches_across_projects_by_chat_slug(self):
        jr = self._load_jarvis_runner()
        calls = []

        class FakeClient:
            def call_tool(self, name, args):
                calls.append((name, args))
                if name == "jarvis_list_chats":
                    return json.dumps({
                        "chats": [
                            {"id": "c-other", "title": "Other Chat", "project": "General"},
                            {"id": "c-target", "title": "Bridger Chat Visibility in AntiGem", "project": "bridger"},
                        ]
                    })
                if name == "jarvis_get_chat":
                    return json.dumps({"id": args["id"], "running": False})
                return "{}"

        with tempfile.TemporaryDirectory() as td:
            reg_path = Path(td) / "project_chats.json"
            old_reg = jr.PROJECT_CHATS_REGISTRY
            jr.PROJECT_CHATS_REGISTRY = str(reg_path)
            try:
                cid, busy = jr._find_reusable_project_chat(
                    FakeClient(),
                    "agy",
                    "different_project",
                    "Bridger Chat Visibility in AntiGem",
                    chat_slug="bridger-chat-visibility",
                )
            finally:
                jr.PROJECT_CHATS_REGISTRY = old_reg

        self.assertEqual(cid, "c-target")
        self.assertFalse(busy)
        list_calls = [a for n, a in calls if n == "jarvis_list_chats"]
        self.assertEqual(len(list_calls), 1)
        self.assertNotIn("project", list_calls[0])

    def test_find_reusable_chat_flags_busy_primary_for_ephemeral_overflow(self):
        jr = self._load_jarvis_runner()
        deleted = []

        class FakeClient:
            def call_tool(self, name, args):
                if name == "jarvis_list_chats":
                    return json.dumps({
                        "chats": [
                            {"id": "c-primary", "title": "Bridger Chat Visibility in AntiGem"},
                        ]
                    })
                if name == "jarvis_get_chat":
                    return json.dumps({"id": args["id"], "running": True})
                if name == "jarvis_delete_chat":
                    deleted.append(args["id"])
                    return "{}"
                return "{}"

        client = FakeClient()
        with tempfile.TemporaryDirectory() as td:
            reg_path = Path(td) / "project_chats.json"
            old_reg = jr.PROJECT_CHATS_REGISTRY
            jr.PROJECT_CHATS_REGISTRY = str(reg_path)
            try:
                cid, busy = jr._find_reusable_project_chat(
                    client,
                    "agy",
                    "bridger",
                    "Bridger Chat Visibility in AntiGem",
                    chat_slug="bridger-chat-visibility",
                )
            finally:
                jr.PROJECT_CHATS_REGISTRY = old_reg

        self.assertIsNone(cid)
        self.assertTrue(busy)

        old_keep = os.environ.get("KEEP_JARVIS_UI_CHAT")
        os.environ["KEEP_JARVIS_UI_CHAT"] = "1"
        try:
            jr._maybe_delete_ui_chat(client, "c-overflow", keep_ui_chat=True, force_delete=True)
        finally:
            if old_keep is None:
                os.environ.pop("KEEP_JARVIS_UI_CHAT", None)
            else:
                os.environ["KEEP_JARVIS_UI_CHAT"] = old_keep
        self.assertEqual(deleted, ["c-overflow"])
