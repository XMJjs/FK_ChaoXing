import hashlib
import os
from pathlib import Path
import socket
import sqlite3
import stat
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from api.updates import read_json, write_json
from scripts.supervise_web import ManualUpdateRequired, Supervisor, stage_zip


TAG = "v1.2.0"
PREFIX = "chaoxing-webui-" + TAG + "/"
SERVER = """
import json, pathlib, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({'status': 'ok', 'tag': 'v1.2.0',
            'build': int(pathlib.Path('BUILD_NUMBER').read_text())}).encode())
    def log_message(self, *args):
        pass

HTTPServer(('127.0.0.1', PORT), Health).serve_forever()
"""


class WebUpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            self.port = listener.getsockname()[1]
        self.server = SERVER.replace("PORT", str(self.port))
        self.db = self.root / "var" / "chaoxing_web.db"
        self.db.parent.mkdir()
        with sqlite3.connect(self.db) as connection:
            connection.execute("CREATE TABLE fixture (data TEXT)")
            connection.execute("INSERT INTO fixture VALUES ('preserved')")
        connection.close()
        self.write(".env", "private=1")
        self.write("VERSION", "1.2.0")
        self.write("BUILD_NUMBER", "3")
        self.write("requirements.txt", "fixture\n")
        self.write("serve.py", self.server)
        env = patch.dict(os.environ, CHAOXING_HOST="127.0.0.1", CHAOXING_SECRET_KEY="fixture",
                         CHAOXING_ENCRYPTION_KEY="fixture")
        env.start()
        self.addCleanup(env.stop)
        self.supervisor = Supervisor(self.root, self.db, self.port)
        self.addCleanup(self.supervisor.stop)

    def write(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")

    def stage(self, source, extra=()):
        update = self.supervisor
        with ZipFile(update.release, "w") as archive:
            for name, data in (
                ("VERSION", "1.2.0"), ("BUILD_NUMBER", "4"), ("serve.py", source),
                ("requirements.txt", (self.root / "requirements.txt").read_bytes()),
                ("scripts/supervise_web.py", "# fixture"), ("webapp/__init__.py", "# fixture"),
                *extra,
            ):
                archive.writestr(name if isinstance(name, ZipInfo) else PREFIX + name, data)
        payload = update.release.read_bytes()
        plan = {"id": "fixture", "tag": TAG, "build": 4, "notes": "Release notes",
                "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
        write_json(update.pending, plan)
        return plan

    def test_restarts_child_and_preserves_data(self):
        plan = self.stage(self.server)
        update = self.supervisor
        update.start()
        self.assertTrue(update.ready({"tag": TAG, "build": 3}))
        old_pid = update.child.pid
        update.apply()
        self.assertNotEqual(update.child.pid, old_pid)
        self.assertTrue(update.ready(plan))
        self.assertEqual(read_json(update.result)["notes"], "Release notes")
        self.assertEqual((self.root / ".env").read_text(), "private=1")
        self.assertFalse(update.pending.exists())

    def test_failed_child_restores_source_and_database(self):
        self.stage("import sqlite3\nwith sqlite3.connect('var/chaoxing_web.db') as db:\n"
                   "    db.execute('DELETE FROM fixture')\nraise SystemExit(7)\n")
        update = self.supervisor
        update.start()
        update.apply()
        self.assertTrue(update.ready({"tag": TAG, "build": 3}))
        self.assertEqual(read_json(update.result)["state"], "failed")
        self.assertFalse((self.root / "webapp" / "__init__.py").exists())
        with sqlite3.connect(self.db) as connection:
            self.assertEqual(connection.execute("SELECT data FROM fixture").fetchone(), ("preserved",))
        connection.close()

    def test_zip_rejects_private_and_unsafe_files(self):
        link = ZipInfo(PREFIX + "webapp/link")
        link.create_system = 3
        link.external_attr = stat.S_IFLNK << 16
        for name in ("../outside", ".env", "webapp/.Git/config", link):
            with self.subTest(name=name), tempfile.TemporaryDirectory(dir=self.root) as directory:
                plan = self.stage(self.server, [(name, "invalid")])
                with self.assertRaises(ValueError):
                    stage_zip(self.supervisor.release, plan, Path(directory))

    def test_dependency_change_requires_manual_update(self):
        plan = self.stage(self.server)
        self.write("requirements.txt", "custom\n")
        with tempfile.TemporaryDirectory(dir=self.root) as directory:
            staged = Path(directory)
            names = stage_zip(self.supervisor.release, plan, staged)
            with self.assertRaises(ManualUpdateRequired):
                self.supervisor.check_targets(names, staged)
