"""
Settings, General's Development: gen-center opened in VS Code on the PC, from any device signed in. Real
processes are never started here: Popen and the process list are stand-ins.
"""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakes  # noqa: F401  (keeps the real .env out of the tests)

from panel import app as _both_pipelines  # noqa: F401
from panel import dev_session
from panel import server as webapp

CODE = r"C:\VS Code\Code.exe"


class DevSessionTest(unittest.TestCase):
    def setUp(self):
        self.running = []
        for patcher in (mock.patch.object(dev_session.os, "name", "nt"),
                        mock.patch.object(dev_session, "vscode_program", return_value=CODE),
                        mock.patch.object(dev_session.psutil, "process_iter",
                                          side_effect=lambda attrs: iter(types.SimpleNamespace(info={"name": n}) for n in self.running)),
                        mock.patch.dict(os.environ, {"APP_PASSWORD": ""})):
            patcher.start()
            self.addCleanup(patcher.stop)
        sessions = tempfile.TemporaryDirectory()
        self.addCleanup(sessions.cleanup)
        self.sessions = sessions.name
        mock.patch.object(dev_session, "CLAUDE_SESSIONS", self.sessions).start()
        self.popen = mock.patch.object(dev_session.subprocess, "Popen").start()
        self.addCleanup(mock.patch.stopall)
        self.client = webapp.app.test_client()

    def test_opens_the_project_in_vscode_from_any_device(self):
        reply = self.client.post("/api/dev", environ_base={"REMOTE_ADDR": "100.64.0.9"}).get_json()
        self.assertEqual(reply, {"ok": True, "vscode": True, "claude": 0, "remote": 0})
        self.assertEqual(self.popen.call_args.args[0], [CODE, dev_session.PROJECT_ROOT])
        self.assertEqual(len(self.popen.call_args_list), 1, "VS Code only: its Claude sessions have Remote Control on")

    def test_open_already_brings_it_forward(self):
        """VS Code may be open on another project: asked again, it shows gen-center's window, or opens one."""
        self.running = ["Code.exe"]
        self.client.post("/api/dev")
        self.popen.assert_called_once()

    def test_status_says_whether_vscode_is_open(self):
        self.assertEqual(self.client.get("/api/dev").get_json(), {"ok": True, "vscode": False, "claude": 0, "remote": 0})
        self.running = ["Code.exe"]
        self.assertTrue(self.client.get("/api/dev").get_json()["vscode"])

    def write_session(self, pid, cwd, remote):
        record = {"pid": pid, "cwd": cwd, **({"bridgeSessionId": "session_x"} if remote else {})}
        with open(os.path.join(self.sessions, f"{pid}.json"), "w", encoding="utf-8") as f:
            json.dump(record, f)

    def test_status_says_whether_a_claude_session_here_is_in_remote_control(self):
        """Only live sessions on gen-center count: one on another project, or one whose process has gone, doesn't."""
        self.write_session(101, dev_session.PROJECT_ROOT.upper(), remote=True)
        self.write_session(102, dev_session.PROJECT_ROOT, remote=False)
        self.write_session(103, os.path.join(dev_session.PROJECT_ROOT, "elsewhere"), remote=True)
        self.write_session(104, dev_session.PROJECT_ROOT, remote=True)
        with open(os.path.join(self.sessions, "105.json"), "w") as f:
            f.write("not json")
        with mock.patch.object(dev_session.psutil, "pid_exists", side_effect=lambda pid: pid != 104):
            reply = self.client.get("/api/dev").get_json()
        self.assertEqual((reply["claude"], reply["remote"]), (2, 1))

    def test_signed_in_only(self):
        with mock.patch.dict(os.environ, {"APP_PASSWORD": "open sesame"}):
            self.assertEqual(webapp.app.test_client().post("/api/dev").status_code, 302)
        self.popen.assert_not_called()

    def test_shown_in_settings_on_any_device(self):
        with mock.patch.object(webapp.dev_session, "available", return_value=True):
            page = self.client.get("/", environ_base={"REMOTE_ADDR": "100.64.0.9"}).get_data(as_text=True)
        self.assertIn('id="devStart">Start development</button>', page)
        self.assertIn('id="devState"', page)
        self.assertIn('href="https://claude.ai/code"', page)

    def test_vscode_found_beside_the_code_command(self):
        """Code.exe itself, not code.cmd: that would flash a console window first."""
        mock.patch.stopall()
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "bin"))
            program = os.path.join(root, "Code.exe")
            open(program, "w").close()
            with mock.patch.object(dev_session.shutil, "which", return_value=os.path.join(root, "bin", "code.cmd")):
                self.assertEqual(dev_session.vscode_program(), program)


if __name__ == "__main__":
    unittest.main()
