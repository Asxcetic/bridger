import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "bridger" / "skills" / "bridger" / "scripts"
WATCHER_SH = SCRIPTS_DIR / "antigem_watcher.sh"
AUTOSTART_SH = SCRIPTS_DIR / "bridger_autostart.sh"

sys.path.insert(0, str(SCRIPTS_DIR))
import bridger_setup  # noqa: E402
import bridger_ui_server  # noqa: E402


class TestSharedFolderAndBashFixes(unittest.TestCase):
    def _source_watcher(self, env_content: str | None, snippet: str, extra_env: dict[str, str] | None = None):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env_file = tmp_path / ".env"
            if env_content is not None:
                env_file.write_text(env_content, encoding="utf-8")
            env = os.environ.copy()
            env.pop("RCLONE_REMOTE", None)
            env.pop("DRIVE_BRIDGE_DIR", None)
            env.pop("BRIDGER_REMOTE_ROOT", None)
            env.pop("BRIDGER_REMOTE_PREFIX", None)
            env["LOCAL_BRIDGE_DIR"] = str(tmp_path)
            env["BRIDGE_ENV_FILE"] = str(env_file)
            env["ANTIGEM_WATCHER_SOURCE_ONLY"] = "1"
            if extra_env:
                env.update(extra_env)
            cmd = f'source "{WATCHER_SH}"\n{snippet}'
            proc = subprocess.run(
                ["bash", "-c", cmd],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            return proc

    def test_shared_folder_root_folder_id_and_empty_drive_bridge_dir(self):
        env_text = (
            "RCLONE_REMOTE=gdrive,root_folder_id=14lgSharedFolderID\n"
            "DRIVE_BRIDGE_DIR=\n"
        )
        proc = self._source_watcher(
            env_text,
            'printf "REMOTE=%s\\nROOT=%s\\nPREFIX=%s\\nEXPORT=%s\\n" '
            '"$REMOTE_NAME" "$BRIDGE_ROOT" "$BRIDGER_REMOTE_ROOT" "$BRIDGER_REMOTE_PREFIX"',
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = dict(line.split("=", 1) for line in proc.stdout.strip().splitlines())
        self.assertEqual(lines["REMOTE"], "gdrive,root_folder_id=14lgSharedFolderID")
        self.assertEqual(lines["ROOT"], "")
        self.assertEqual(lines["PREFIX"], "gdrive,root_folder_id=14lgSharedFolderID:")
        self.assertEqual(lines["EXPORT"], "gdrive,root_folder_id=14lgSharedFolderID:")

    def test_default_drive_bridge_dir_when_unset(self):
        proc = self._source_watcher(
            "POLL_INTERVAL=5\n",
            'printf "REMOTE=%s\\nROOT=%s\\nPREFIX=%s\\n" "$REMOTE_NAME" "$BRIDGE_ROOT" "$BRIDGER_REMOTE_ROOT"',
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = dict(line.split("=", 1) for line in proc.stdout.strip().splitlines())
        self.assertEqual(lines["REMOTE"], "gdrive")
        self.assertEqual(lines["ROOT"], "AntiGem_Bridge")
        self.assertEqual(lines["PREFIX"], "gdrive:AntiGem_Bridge/")

    def test_custom_drive_bridge_dir_strips_slashes(self):
        proc = self._source_watcher(
            "RCLONE_REMOTE=myremote\nDRIVE_BRIDGE_DIR=/Custom_Bridge/\n",
            'printf "%s" "$BRIDGER_REMOTE_ROOT"',
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "myremote:Custom_Bridge/")

    def test_bash_subprocess_inherits_bridger_remote_root_and_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            script_file = Path(tmp) / "task.sh"
            script_file.write_text(
                'echo "ROOT=$BRIDGER_REMOTE_ROOT"\necho "PREFIX=$BRIDGER_REMOTE_PREFIX"\n',
                encoding="utf-8",
            )
            proc = self._source_watcher(
                "RCLONE_REMOTE=gdrive,root_folder_id=XYZ999\nDRIVE_BRIDGE_DIR=\n",
                f'run_bash "{script_file}" "{tmp}"',
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("ROOT=gdrive,root_folder_id=XYZ999:", proc.stdout)
            self.assertIn("PREFIX=gdrive,root_folder_id=XYZ999:", proc.stdout)

    def test_silent_nonzero_bash_exit_produces_diagnostic_output_and_log_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script_file = tmp_path / "silent_fail.sh"
            script_file.write_text("false\n", encoding="utf-8")
            env_file = tmp_path / ".env"
            env_file.write_text("", encoding="utf-8")
            (tmp_path / "watcher.log").write_text(
                "line1\n[watcher] picked up silent_fail.md\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["LOCAL_BRIDGE_DIR"] = str(tmp_path)
            env["BRIDGE_ENV_FILE"] = str(env_file)
            env["ANTIGEM_WATCHER_SOURCE_ONLY"] = "1"
            cmd = (
                f'source "{WATCHER_SH}"\n'
                f'set +e\n'
                f'out="$(run_bash "{script_file}" "{tmp}" 2>&1)"\n'
                f'rc=$?\n'
                f'final="$(_ensure_nonzero_output "$rc" "$out" "silent_fail.md" "bash" "{tmp}")"\n'
                f'printf "RC=%s\\n%s\\n" "$rc" "$final"\n'
            )
            proc = subprocess.run(["bash", "-c", cmd], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("RC=1", proc.stdout)
            self.assertIn("exited with code 1 and produced no stdout/stderr", proc.stdout)
            self.assertIn("--- Tail of watcher.log ---", proc.stdout)
            self.assertIn("[watcher] picked up silent_fail.md", proc.stdout)

    def test_bash_syntax_error_is_captured(self):
        with tempfile.TemporaryDirectory() as tmp:
            script_file = Path(tmp) / "bad_syntax.sh"
            script_file.write_text("if true; then\n  echo hi\n", encoding="utf-8")
            proc = self._source_watcher(
                "",
                f'set +e; out="$(run_bash "{script_file}" "{tmp}" 2>&1)"; rc=$?; printf "RC=%s\\n%s\\n" "$rc" "$out"',
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("RC=2", proc.stdout)
            self.assertIn("Bash syntax error", proc.stdout)

    def test_bridger_setup_helpers_and_inspect_with_root_folder_id(self):
        self.assertEqual(bridger_setup.base_remote_name("gdrive,root_folder_id=ABC123"), "gdrive")
        self.assertEqual(
            bridger_setup.format_remote_prefix("gdrive,root_folder_id=ABC123", ""),
            "gdrive,root_folder_id=ABC123:",
        )
        self.assertEqual(
            bridger_setup.format_remote_prefix("gdrive", "AntiGem_Bridge"),
            "gdrive:AntiGem_Bridge/",
        )
        with tempfile.TemporaryDirectory() as tmp:
            fake_rclone = Path(tmp) / "rclone"
            cfg = {"gdrive": {"type": "drive", "token": json.dumps({"refresh_token": "rt_ok"})}}
            fake_rclone.write_text(
                f"#!/usr/bin/env bash\necho '{json.dumps(cfg)}'\n",
                encoding="utf-8",
            )
            fake_rclone.chmod(fake_rclone.stat().st_mode | stat.S_IXUSR)
            res = bridger_setup.inspect_rclone_remote(
                remote="gdrive,root_folder_id=ABC123",
                rclone_bin=str(fake_rclone),
            )
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["state"], "configured")

    def test_ui_server_parse_args_preserves_empty_drive_bridge_dir(self):
        old_val = os.environ.get("DRIVE_BRIDGE_DIR")
        try:
            os.environ["DRIVE_BRIDGE_DIR"] = ""
            args = bridger_ui_server.parse_args([])
            self.assertEqual(args.drive_dir, "")
        finally:
            if old_val is None:
                os.environ.pop("DRIVE_BRIDGE_DIR", None)
            else:
                os.environ["DRIVE_BRIDGE_DIR"] = old_val


if __name__ == "__main__":
    unittest.main()
