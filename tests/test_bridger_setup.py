#!/usr/bin/env python3
"""Unit and integration tests for Bridger v2.6.0 setup, OAuth validation, and Setup Wizard API."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "bridger" / "skills" / "bridger" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import bridger_setup  # noqa: E402
import bridger_ui_server  # noqa: E402
import gmail_push  # noqa: E402


class TestRcloneAndOAuthHelpers(unittest.TestCase):
    def test_extract_oauth_client_installed_web_and_errors(self) -> None:
        installed = json.dumps({"installed": {"client_id": "cid-1", "client_secret": "sec-1"}})
        self.assertEqual(bridger_setup.extract_oauth_client_from_json(installed), ("cid-1", "sec-1"))

        web = json.dumps({"web": {"client_id": "cid-2", "client_secret": "sec-2"}})
        self.assertEqual(bridger_setup.extract_oauth_client_from_json(web), ("cid-2", "sec-2"))

        with self.assertRaises(ValueError):
            bridger_setup.extract_oauth_client_from_json("{bad json")
        with self.assertRaises(ValueError):
            bridger_setup.extract_oauth_client_from_json('{"installed": {"client_id": "only"}}')

    def test_inspect_rclone_remote_states(self) -> None:
        with mock.patch("subprocess.run") as m_run:
            m_run.return_value = mock.Mock(returncode=0, stdout="{}", stderr="")
            res = bridger_setup.inspect_rclone_remote("gdrive", rclone_bin="/usr/bin/rclone")
            self.assertEqual(res["state"], "not_configured")
            self.assertFalse(res["ok"])

            # Interrupted OAuth leaves an empty token
            m_run.return_value = mock.Mock(
                returncode=0,
                stdout=json.dumps({"gdrive": {"type": "drive", "token": ""}}),
                stderr="",
            )
            res = bridger_setup.inspect_rclone_remote("gdrive", rclone_bin="/usr/bin/rclone")
            self.assertEqual(res["state"], "incomplete_token")
            self.assertFalse(res["ok"])

            # Valid token with custom client_id
            m_run.return_value = mock.Mock(
                returncode=0,
                stdout=json.dumps(
                    {
                        "gdrive": {
                            "type": "drive",
                            "client_id": "custom-id",
                            "token": json.dumps({"access_token": "abc", "refresh_token": "def"}),
                        }
                    }
                ),
                stderr="",
            )
            res = bridger_setup.inspect_rclone_remote("gdrive", rclone_bin="/usr/bin/rclone")
            self.assertEqual(res["state"], "configured")
            self.assertTrue(res["ok"])
            self.assertTrue(res["has_custom_client"])


class TestInstallAndEnvPreservation(unittest.TestCase):
    def test_install_preserves_gmail_and_enforces_0600_and_rule_idempotence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bridge_dir = tmp_path / ".antigem_bridge"
            home_dir = tmp_path / "home"
            (home_dir / ".gemini" / "config").mkdir(parents=True, exist_ok=True)

            # First install
            res1 = bridger_setup.install_local(
                bridge_dir=bridge_dir,
                source_dir=SCRIPTS_DIR,
                agent_bin="agy",
                reply_mode="email",
                run_autostart=False,
                home_dir=home_dir,
            )
            self.assertTrue(res1["ok"])
            env_file = bridge_dir / ".env"
            self.assertTrue(env_file.is_file())
            self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)

            # Simulate user saving Gmail credentials
            bridger_setup.upsert_env_vars(
                env_file,
                {"GMAIL_ADDRESS": "user@gmail.com", "GMAIL_APP_PASSWORD": "abcd efgh ijkl mnop"},
            )

            # Second install must preserve Gmail secrets and not duplicate GEMINI.md rule
            res2 = bridger_setup.install_local(
                bridge_dir=bridge_dir,
                source_dir=SCRIPTS_DIR,
                agent_bin="agy",
                reply_mode="both",
                run_autostart=False,
                home_dir=home_dir,
            )
            self.assertTrue(res2["ok"])
            parsed = bridger_setup.parse_env_file(env_file)
            self.assertEqual(parsed["GMAIL_ADDRESS"], "user@gmail.com")
            self.assertEqual(parsed["GMAIL_APP_PASSWORD"], "abcd efgh ijkl mnop")
            self.assertEqual(parsed["REPLY_MODE"], "both")

            gemini_md = (home_dir / ".gemini" / "config" / "GEMINI.md").read_text(encoding="utf-8")
            self.assertEqual(gemini_md.count(bridger_setup.REPORTING_RULE_HEADER), 1)


class TestGmailVerifyFlag(unittest.TestCase):
    def test_verify_only_missing_env_returns_1_without_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_env = Path(tmp) / "missing.env"
            rc = gmail_push.main(["--verify-only", "--env-file", str(missing_env)])
            self.assertEqual(rc, 1)


class TestSetupWizardServer(unittest.TestCase):
    def test_setup_wizard_routes_and_config_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bridge_dir = tmp_path / ".antigem_bridge"
            bridger_setup.install_local(
                bridge_dir=bridge_dir,
                source_dir=SCRIPTS_DIR,
                agent_bin="agy",
                reply_mode="email",
                run_autostart=False,
                home_dir=tmp_path,
            )
            backend = bridger_ui_server.BridgerBackend(
                bridge_dir=bridge_dir,
                mcp_config_path=tmp_path / "mcp_config.json",
                projects_root=tmp_path / "projects",
            )
            server = ThreadingHTTPServer(("127.0.0.1", 0), bridger_ui_server.make_handler(backend))
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                # GET /setup HTML
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/setup", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    html = resp.read().decode("utf-8")
                    self.assertIn("Bridger Guided Setup", html)
                    self.assertIn("rate_limit_exceeded", html)

                # GET /api/setup/status
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/setup/status", timeout=5) as resp:
                    status_data = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(status_data["ok"])
                    self.assertGreaterEqual(len(status_data["checks"]), 8)

                # POST /api/setup/config
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/setup/config",
                    data=json.dumps({"agent_bin": "claude", "reply_mode": "both"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    cfg_data = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(cfg_data["ok"])
                    self.assertEqual(cfg_data["defaults"]["agent_bin"], "claude")
                    self.assertEqual(cfg_data["defaults"]["reply_mode"], "both")

                # POST /api/setup/gmail validation error on short password
                bad_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/setup/gmail",
                    data=json.dumps({"email": "test@gmail.com", "app_password": "short"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_req, timeout=5)
                self.assertEqual(ctx.exception.code, 400)
                ctx.exception.close()
            finally:
                server.shutdown()
                server.server_close()

    def test_cloud_setup_bundle_fallback_and_manifest_parity(self):
        repo_root = Path(__file__).resolve().parents[1]
        manifest = json.loads((repo_root / "bridger" / "manifest.json").read_text(encoding="utf-8"))
        index = json.loads((repo_root / "antigem-plugins.json").read_text(encoding="utf-8"))
        plugin_entry = next(p for p in index["plugins"] if p["id"] == "bridger")
        self.assertEqual(manifest["id"], "bridger")
        self.assertEqual(manifest["manifest_version"], 3)
        self.assertEqual(manifest["version"], plugin_entry["version"])
        self.assertTrue((repo_root / "bridger" / "skills" / "bridger" / "cloud-setup" / "SETUP_CLOUD.md").is_file())
        self.assertTrue((repo_root / "bridger" / "skills" / "bridger" / "cloud-setup" / "cloud-skills").is_dir())
        found = bridger_setup.find_repo_root(repo_root / "bridger" / "skills" / "bridger" / "cloud-setup")
        self.assertIsNotNone(found)
        self.assertTrue((found / "SETUP_CLOUD.md").is_file())


if __name__ == "__main__":
    unittest.main()
