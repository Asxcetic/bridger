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


class TestAntiFragilityHardening(unittest.TestCase):
    def test_watcher_heartbeat_writer_and_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env_file = tmp_path / ".env"
            env_file.write_text("RCLONE_REMOTE=gdrive,root_folder_id=HB123\nDRIVE_BRIDGE_DIR=\n", encoding="utf-8")
            env = os.environ.copy()
            env.pop("RCLONE_REMOTE", None)
            env.pop("DRIVE_BRIDGE_DIR", None)
            env["LOCAL_BRIDGE_DIR"] = str(tmp_path)
            env["BRIDGE_ENV_FILE"] = str(env_file)
            env["ANTIGEM_WATCHER_SOURCE_ONLY"] = "1"
            cmd = (
                f'source "{WATCHER_SH}"\n'
                '_write_heartbeat 7 "test warning"\n'
                'fp1="$(_file_fingerprint "$ENV_FILE")"\n'
                'echo "POLL_INTERVAL=5" >> "$ENV_FILE"\n'
                'fp2="$(_file_fingerprint "$ENV_FILE")"\n'
                'printf "FP1=%s\\nFP2=%s\\n" "$fp1" "$fp2"\n'
            )
            proc = subprocess.run(["bash", "-c", cmd], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            hb = json.loads((tmp_path / "watcher_heartbeat.json").read_text(encoding="utf-8"))
            self.assertEqual(hb["remote_root"], "gdrive,root_folder_id=HB123:")
            self.assertEqual(hb["poll_cycle"], 7)
            self.assertEqual(hb["last_rclone_error"], "test warning")
            lines = dict(line.split("=", 1) for line in proc.stdout.strip().splitlines())
            self.assertNotEqual(lines["FP1"], lines["FP2"])

    def test_apply_bundle_handles_both_head_and_main_only_bundles(self):
        harness_py = SCRIPTS_DIR / "bridger_harness.py"
        for ref_spec in ("HEAD", "main"):
            with self.subTest(ref_spec=ref_spec):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_path = Path(tmp)
                    src_repo = tmp_path / "src"
                    dst_repo = tmp_path / "dst"
                    src_repo.mkdir()
                    subprocess.run(["git", "init", "-b", "main"], cwd=src_repo, check=True, capture_output=True)
                    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=src_repo, check=True)
                    subprocess.run(["git", "config", "user.name", "Test"], cwd=src_repo, check=True)
                    (src_repo / "a.txt").write_text("v1\n", encoding="utf-8")
                    subprocess.run(["git", "add", "a.txt"], cwd=src_repo, check=True)
                    subprocess.run(["git", "commit", "-m", "init"], cwd=src_repo, check=True, capture_output=True)
                    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=src_repo, text=True).strip()

                    subprocess.run(["git", "clone", str(src_repo), str(dst_repo)], check=True, capture_output=True)
                    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=dst_repo, check=True)
                    subprocess.run(["git", "config", "user.name", "Test"], cwd=dst_repo, check=True)

                    (src_repo / "a.txt").write_text(f"v2-{ref_spec}\n", encoding="utf-8")
                    subprocess.run(["git", "add", "a.txt"], cwd=src_repo, check=True)
                    subprocess.run(["git", "commit", "-m", f"update-{ref_spec}"], cwd=src_repo, check=True, capture_output=True)

                    bundle_file = tmp_path / f"test_{ref_spec}.bundle"
                    subprocess.run(
                        ["git", "bundle", "create", str(bundle_file), f"{base_sha}..{ref_spec}"],
                        cwd=src_repo,
                        check=True,
                        capture_output=True,
                    )

                    proc = subprocess.run(
                        [
                            sys.executable,
                            str(harness_py),
                            "apply-bundle",
                            "--workdir",
                            str(dst_repo),
                            "--bundle",
                            str(bundle_file),
                            "--project",
                            "testproj",
                            "--task",
                            f"task_{ref_spec}.md",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    self.assertEqual((dst_repo / "a.txt").read_text(encoding="utf-8").strip(), f"v2-{ref_spec}")

    def test_ui_backend_reads_shared_folder_env_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / ".env").write_text(
                "RCLONE_REMOTE=gdrive,root_folder_id=UI_SHARED\nDRIVE_BRIDGE_DIR=\n",
                encoding="utf-8",
            )
            backend = bridger_ui_server.BridgerBackend(
                bridge_dir=tmp_path,
                mcp_config_path=tmp_path / "mcp.json",
                projects_root=tmp_path / "projects",
            )
            self.assertEqual(backend.rclone_remote, "gdrive,root_folder_id=UI_SHARED")
            self.assertEqual(backend.drive_bridge_dir, "")

    def test_autostart_starts_watcher_with_and_without_rclone_remote_in_env(self):
        for env_body in ("POLL_INTERVAL=5\n", "RCLONE_REMOTE=gdrive,root_folder_id=SHARED123\nDRIVE_BRIDGE_DIR=\n"):
            with self.subTest(env_body=env_body.strip()):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_path = Path(tmp)
                    fake_bin = tmp_path / "bin"
                    fake_bin.mkdir()

                    # Fake rclone with valid gdrive token
                    cfg = {"gdrive": {"type": "drive", "token": json.dumps({"refresh_token": "ok_tok"})}}
                    fake_rclone = fake_bin / "rclone"
                    fake_rclone.write_text(
                        "#!/usr/bin/env bash\n"
                        'if [[ "$1" == "listremotes" ]]; then echo "gdrive:"; exit 0; fi\n'
                        f'if [[ "$1" == "config" && "$2" == "dump" ]]; then echo \'{json.dumps(cfg)}\'; exit 0; fi\n'
                        "exit 0\n",
                        encoding="utf-8",
                    )
                    fake_rclone.chmod(0o755)

                    # Fake tmux that fails so fallback detached background path is exercised cleanly
                    fake_tmux = fake_bin / "tmux"
                    fake_tmux.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
                    fake_tmux.chmod(0o755)

                    # Fake watcher that writes watcher.pid + marker + sleeps briefly
                    local_dir = tmp_path / "bridge"
                    local_dir.mkdir()
                    (local_dir / ".env").write_text(env_body, encoding="utf-8")
                    fake_watcher = local_dir / "antigem_watcher.sh"
                    marker = local_dir / "started.ok"
                    fake_watcher.write_text(
                        "#!/usr/bin/env bash\n"
                        f'echo "$$" > "{local_dir}/watcher.pid"\n'
                        f'echo "started" > "{marker}"\n'
                        "sleep 5\n",
                        encoding="utf-8",
                    )
                    fake_watcher.chmod(0o755)

                    env = os.environ.copy()
                    env.pop("RCLONE_REMOTE", None)
                    env.pop("DRIVE_BRIDGE_DIR", None)
                    env["LOCAL_BRIDGE_DIR"] = str(local_dir)
                    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

                    proc = subprocess.run(
                        ["bash", str(AUTOSTART_SH), "--verbose"],
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    # Wait briefly for detached child to write marker
                    import time
                    for _ in range(20):
                        if marker.is_file():
                            break
                        time.sleep(0.1)
                    self.assertTrue(marker.is_file(), f"Watcher did not start. stderr={proc.stderr}")
                    pid = int((local_dir / "watcher.pid").read_text(encoding="utf-8").strip())
                    try:
                        os.kill(pid, 15)
                    except OSError:
                        pass

    def test_autostart_does_not_leak_flock_fd_to_background_watcher(self):
        import time
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_bin = tmp_path / "bin"
            fake_bin.mkdir()

            cfg = {"gdrive": {"type": "drive", "token": json.dumps({"refresh_token": "ok_tok"})}}
            fake_rclone = fake_bin / "rclone"
            fake_rclone.write_text(
                "#!/usr/bin/env bash\n"
                'if [[ "$1" == "listremotes" ]]; then echo "gdrive:"; exit 0; fi\n'
                f'if [[ "$1" == "config" && "$2" == "dump" ]]; then echo \'{json.dumps(cfg)}\'; exit 0; fi\n'
                "exit 0\n",
                encoding="utf-8",
            )
            fake_rclone.chmod(0o755)
            fake_tmux = fake_bin / "tmux"
            fake_tmux.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
            fake_tmux.chmod(0o755)

            local_dir = tmp_path / "bridge"
            local_dir.mkdir()
            (local_dir / ".env").write_text("RCLONE_REMOTE=gdrive,root_folder_id=LOCKTEST\nDRIVE_BRIDGE_DIR=\n", encoding="utf-8")
            fake_watcher = local_dir / "antigem_watcher.sh"
            fake_watcher.write_text(
                "#!/usr/bin/env bash\n"
                f'echo "$$" > "{local_dir}/watcher.pid"\n'
                "sleep 15\n",
                encoding="utf-8",
            )
            fake_watcher.chmod(0o755)

            env = os.environ.copy()
            env.pop("RCLONE_REMOTE", None)
            env.pop("DRIVE_BRIDGE_DIR", None)
            env["LOCAL_BRIDGE_DIR"] = str(local_dir)
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

            # 1. Start watcher via autostart
            p1 = subprocess.run(["bash", str(AUTOSTART_SH), "--verbose"], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(p1.returncode, 0, p1.stderr)
            for _ in range(20):
                if (local_dir / "watcher.pid").is_file():
                    break
                time.sleep(0.1)
            pid1 = int((local_dir / "watcher.pid").read_text(encoding="utf-8").strip())

            # 2. Immediately check that autostart.lock is NOT held by the spawned watcher!
            lock_check = subprocess.run(
                ["flock", "-n", str(local_dir / "autostart.lock"), "true"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(lock_check.returncode, 0, "FD 9 lock leaked to spawned background watcher!")

            # 3. Immediately run --restart and verify a brand-new watcher PID is started
            p2 = subprocess.run(["bash", str(AUTOSTART_SH), "--restart", "--verbose"], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            pid2 = pid1
            for _ in range(30):
                if (local_dir / "watcher.pid").is_file():
                    cur = (local_dir / "watcher.pid").read_text(encoding="utf-8").strip()
                    if cur.isdigit() and int(cur) != pid1:
                        pid2 = int(cur)
                        break
                time.sleep(0.1)
            self.assertNotEqual(pid1, pid2, f"--restart did not spawn a new watcher PID! stderr={p2.stderr}")
            for pid in (pid1, pid2):
                try:
                    os.kill(pid, 15)
                except OSError:
                    pass

    def test_git_noninteractive_and_bash_task_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env_file = tmp_path / ".env"
            env_file.write_text("BASH_TASK_TIMEOUT=1\n", encoding="utf-8")
            script_file = tmp_path / "hang.sh"
            script_file.write_text('echo "PROMPT=$GIT_TERMINAL_PROMPT"\nsleep 5\n', encoding="utf-8")
            env = os.environ.copy()
            env.pop("BASH_TASK_TIMEOUT", None)
            env.pop("GIT_TERMINAL_PROMPT", None)
            env["LOCAL_BRIDGE_DIR"] = str(tmp_path)
            env["BRIDGE_ENV_FILE"] = str(env_file)
            env["ANTIGEM_WATCHER_SOURCE_ONLY"] = "1"
            cmd = (
                f'source "{WATCHER_SH}"\n'
                'set +e\n'
                f'out="$(run_bash "{script_file}" "{tmp}" 2>&1)"\n'
                'rc=$?\n'
                'printf "RC=%s\\n%s\\n" "$rc" "$out"\n'
            )
            proc = subprocess.run(["bash", "-c", cmd], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("RC=124", proc.stdout)
            self.assertIn("PROMPT=0", proc.stdout)
            self.assertIn("Bash task timed out after 1s", proc.stdout)

    def test_task_watchdog_sends_periodic_stall_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env_file = tmp_path / ".env"
            env_file.write_text("TASK_HEARTBEAT_SECS=1\nALERT_ON_ERROR=1\n", encoding="utf-8")
            capture_file = tmp_path / "alert_capture.txt"
            fake_gmail = tmp_path / "gmail_push.py"
            fake_gmail.write_text(
                "import sys\n"
                "args = sys.argv[1:]\n"
                "body_file = args[args.index('--body-file') + 1]\n"
                "body = open(body_file, encoding='utf-8').read()\n"
                f"with open({str(capture_file)!r}, 'a', encoding='utf-8') as f:\n"
                "    f.write(' '.join(args) + '\\n' + body + '\\n')\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env.pop("TASK_HEARTBEAT_SECS", None)
            env["LOCAL_BRIDGE_DIR"] = str(tmp_path)
            env["BRIDGE_ENV_FILE"] = str(env_file)
            env["GMAIL_PUSH"] = str(fake_gmail)
            env["ANTIGEM_WATCHER_SOURCE_ONLY"] = "1"
            cmd = (
                f'source "{WATCHER_SH}"\n'
                'TASK_WATCHDOG_PID=""\n'
                '_start_task_watchdog "task_slow.md" "bash" "bridger" "/tmp" "mychat" "u@example.com"\n'
                'sleep 1.6\n'
                '_stop_task_watchdog "task_slow.md"\n'
            )
            proc = subprocess.run(["bash", "-c", cmd], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(capture_file.is_file(), "Watchdog did not trigger gmail_push.py")
            captured = capture_file.read_text(encoding="utf-8")
            self.assertIn("--tag AntiGem-Alert", captured)
            self.assertIn("status=STILL_RUNNING", captured)
            self.assertIn("task=task_slow.md", captured)


class TestNonZeroExitEmailPing(unittest.TestCase):
    def test_nonzero_exit_uses_done_tag_by_default(self):
        watcher = Path(__file__).resolve().parent.parent / "bridger" / "skills" / "bridger" / "scripts" / "antigem_watcher.sh"
        content = watcher.read_text(encoding="utf-8")
        self.assertIn('ALERT_USE_DONE_TAG="${ALERT_USE_DONE_TAG:-1}"', content)
        self.assertIn('FAILED: ', content)
        self.assertIn('err_tag="AntiGem-Done"', content)
        self.assertIn('if [[ -z "$batch_id" || -n "$force_tag" || ( "$exit_code" -ne 0 && "$ALERT_ON_ERROR" == "1" ) ]]; then', content)
