"""HTTP smoke-тест; TLS завершается у прокси, в тесте cookie передаётся явно."""

from contextlib import closing
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
import os
import platform
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ServerSmokeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "db" / "test.sqlite3"
        self.storage = Path(tmp.name) / "files"
        self.password = secrets.token_urlsafe(32)
        env = {k: v for k, v in os.environ.items() if not k.startswith("QWC_")}
        env.update(QWC_OWNER_USERNAME="smoke", QWC_OWNER_PASSWORD=self.password,
                   QWC_DB_PATH=str(self.db), QWC_STORAGE_DIR=str(self.storage))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
            fd = sock.fileno()
            self.server = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "backend.main:app", "--fd", str(fd),
                 "--no-access-log"], cwd=ROOT, env=env, pass_fds=(fd,),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
        self.addCleanup(self.stop_server)
        deadline = time.monotonic() + 15
        while self.server.poll() is None and time.monotonic() < deadline:
            try:
                if self.request("GET", "/api/health")[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(0.05)
        self.fail("Uvicorn не вышел в рабочее состояние")

    def stop_server(self):
        self.server.terminate()
        try:
            out, _ = self.server.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            self.server.kill()
            out, _ = self.server.communicate()
        for secret in [self.password, getattr(self, "token", "")]:
            if secret:
                self.assertFalse(secret.encode() in out, "Секрет попал в журнал")

    def request(self, method, path, body=None, cookie=None):
        headers = {"Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=3)) as http:
            http.request(method, path, None if body is None else json.dumps(body), headers)
            response = http.getresponse()
            return response.status, response.headers, response.read()

    def test_owner_session_storage_and_logout(self):
        status, _, body = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(set(json.loads(body)), {"status"})
        self.assertEqual(self.request("GET", "/api/system")[0], 401)

        for username, password in [("smoke", "incorrect-password"), ("another", self.password)]:
            status, headers, _ = self.request("POST", "/api/auth/login",
                                              {"username": username, "password": password})
            self.assertEqual(status, 401)
            self.assertIsNone(headers.get("Set-Cookie"))

        status, headers, _ = self.request("POST", "/api/auth/login",
                                          {"username": "smoke", "password": self.password})
        self.assertIn(status, (200, 204))
        cookies = SimpleCookie(headers["Set-Cookie"])
        self.assertEqual(len(cookies), 1)
        c = next(iter(cookies.values()))
        self.assertTrue(c["secure"] and c["httponly"])
        self.assertIn(c["samesite"].lower(), ("strict", "lax"))
        self.token = c.value
        cookie = f"{c.key}={c.coded_value}"

        status, _, body = self.request("GET", "/api/system", cookie=cookie)
        self.assertEqual(status, 200)
        system = json.loads(body)
        self.assertEqual(system["server"]["architecture"], platform.machine())
        self.assertEqual(system["server"]["os"], platform.system())
        storage = system["storage"]
        disk = shutil.disk_usage(self.storage)
        self.assertEqual(storage["total_bytes"], disk.total)
        for key in ("free", "used"):
            self.assertAlmostEqual(storage[key + "_bytes"], getattr(disk, key), delta=16 << 20)
        with closing(sqlite3.connect(f"{self.db.as_uri()}?mode=ro", uri=True)) as db:
            dump = "\n".join(db.iterdump())
            self.assertIn("CREATE TABLE", dump)
            for secret in (self.token, self.password):
                self.assertFalse(secret in dump or secret.encode().hex() in dump.lower(),
                                 "SQLite содержит секрет в открытом виде")

        self.assertIn(self.request("POST", "/api/auth/logout", {}, cookie)[0], (200, 204))
        self.assertEqual(self.request("GET", "/api/system", cookie=cookie)[0], 401)
