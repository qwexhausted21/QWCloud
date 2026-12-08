"""HTTP-контракт файлового менеджера. Только приватные временные каталоги."""

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 128 * 1024
API = "/api/files"


class FileServerCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.storage = Path(tmp.name) / "storage"
        password = secrets.token_urlsafe(24)
        env = {k: v for k, v in os.environ.items() if not k.startswith("QWC_")}
        env.update(QWC_OWNER_USERNAME="files-test", QWC_OWNER_PASSWORD=password,
                   QWC_DB_PATH=f"{tmp.name}/db", QWC_STORAGE_DIR=str(self.storage),
                   QWC_MAX_UPLOAD_BYTES=str(LIMIT))
        self.env = env
        self.server = self.start_server()
        status, headers, _ = self.http("POST", "/api/auth/login", auth=False,
                                       data={"username": "files-test", "password": password})
        self.assertEqual(status, 200)
        c, = SimpleCookie(headers["Set-Cookie"]).values()
        self.cookie = f"{c.key}={c.coded_value}"

    def start_server(self, setup=""):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
            fd = sock.fileno()
            command = [sys.executable, "-m", "uvicorn", "backend.main:app", "--fd", str(fd),
                       "--no-access-log"]
            if setup:  # Только для fault injection в изолированном тестовом процессе.
                runner = f"\nimport uvicorn\nuvicorn.run('backend.main:app', fd={fd}, access_log=False)"
                command = [sys.executable, "-c", setup + runner]
            server = subprocess.Popen(command, cwd=ROOT, env=self.env, pass_fds=(fd,),
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop_server, server)
        deadline = time.monotonic() + 15
        while server.poll() is None and time.monotonic() < deadline:
            try:
                status, _, _ = self.http("GET", "/api/health", auth=False)
                if status == 200:
                    return server
            except OSError:
                pass
            time.sleep(.05)
        self.fail("Uvicorn не запустился")

    @staticmethod
    def stop_server(server):
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)

    def http(self, method, url, *, data=None, raw=None, media=None, query=None, auth=True, csrf=True):
        if query is not None:
            url += "?" + urlencode(query)
        headers = {}
        if auth:
            headers["Cookie"] = self.cookie
        if csrf and method != "GET":
            headers["X-QWC-CSRF"] = "1"
        if data is not None:
            raw = json.dumps(data).encode()
            media = "application/json"
        if media:
            headers["Content-Type"] = media
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request(method, url, raw, headers)
            response = conn.getresponse()
            return response.status, response.headers, response.read()

    def check(self, expected, method, url, **kwargs):
        status, _, body = self.http(method, url, **kwargs)
        self.assertEqual(status, expected, body[:512])
        if body:
            self.assertNotIn(os.fsencode(self.storage.parent), body)
            return json.loads(body)

    def upload(self, path, *files, closed=True, **kwargs):
        boundary = secrets.token_hex(16)
        chunks = []
        for name, data in files:
            chunks.extend([f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                           f'filename="{name}"\r\n\r\n'.encode("utf-8"), data, b"\r\n"])
        if closed:
            chunks.append(f"--{boundary}--\r\n".encode())
        return self.http("POST", API+"/upload", query={"path": path}, raw=b"".join(chunks),
                         media="multipart/form-data; boundary="+boundary, **kwargs)


class FileOperationsTest(FileServerCase):
    def test_unicode_roundtrip_listing_search_and_metadata(self):
        folder = "Моя папка 📁"
        name = "Чай & ёж + 50%.bin"
        path = folder + "/" + name
        data = bytes(range(256)) * 258
        meta = self.check(201, "POST", API+"/mkdir", data={"path": folder})
        self.assertEqual((meta["type"], meta["size"]), ("directory", 0))
        code, _, body = self.upload(folder, (name, data), ("empty", b""))
        self.assertEqual(code, 201, body)
        self.assertEqual(len(json.loads(body)["items"]), 2)
        meta = self.check(200, "GET", API+"/meta", query={"path": path})
        self.assertEqual((meta["name"], meta["path"], meta["size"], meta["type"]),
                         (name, path, len(data), "file"))
        self.assertEqual(datetime.fromisoformat(meta["modified"]).utcoffset().total_seconds(), 0)
        status, headers, body = self.http("GET", API+"/download", query={"path": path})
        self.assertEqual((status, body), (200, data))
        self.assertTrue(headers["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(headers["Content-Length"], str(len(data)))
        self.assertEqual(headers["Content-Type"], "application/octet-stream")
        # Изменение на диске должно появиться без внесения записи в SQLite.
        (self.storage / folder / "внешний.txt").touch()
        items = self.check(200, "GET", API, query={"path": folder})["items"]
        self.assertEqual({i["name"] for i in items}, {name, "empty", "внешний.txt"})
        self.assertEqual(self.check(200, "GET", API+"/search", query={"q":"ЁЖ"})["items"], [meta])
        self.assertEqual([x["name"] for x in self.check(200, "GET", API)["items"]], [folder])

    def test_copy_move_rename_delete_file_and_tree(self):
        d = self.storage / "source"
        d.mkdir()
        (d / "a").write_bytes(b"original")
        for src, dst in [("source", "tree"), ("source/a", "file")]:
            self.check(201, "POST", API+"/copy", data={"path":src,"destination":dst})
        (d / "a").write_bytes(b"changed")
        for src, dst in [("tree", "new tree"), ("file", "новый файл")]:
            self.check(200, "POST", API+"/rename", data={"path":src,"name":dst})
            self.check(200, "POST", API+"/move", data={"path":dst,"destination":"source/"+dst})
            self.assertFalse((self.storage / src).exists() or (self.storage / dst).exists())
        for path in ["source/new tree/a", "source/новый файл"]:
            self.assertEqual((self.storage / path).read_bytes(), b"original")
        for path in ["source/новый файл", "source"]:
            self.check(204, "DELETE", API, query={"path":path})
            self.assertFalse((self.storage / path).exists())

    def test_conflicts_keep_originals(self):
        (self.storage / "old").write_bytes(b"old")
        (self.storage / "taken").write_bytes(b"keep")
        for action, data in [("mkdir", {"path":"taken"}), ("rename", {"path":"old","name":"taken"}),
                             ("copy", {"path":"old","destination":"taken"}),
                             ("move", {"path":"old","destination":"taken"})]:
            with self.subTest(action=action):
                self.check(409, "POST", f"{API}/{action}", data=data)
        for name in ("taken", "fresh"):
            self.assertEqual(self.upload("", ("fresh", b"first"), (name, b"second"))[0], 409)
            self.assertFalse((self.storage / "fresh").exists())
        self.assertEqual((self.storage / "taken").read_bytes(), b"keep")
        self.assertEqual((self.storage / "old").read_bytes(), b"old")

    def test_upload_limits_and_incomplete_body(self):
        data = b"\xff" * LIMIT
        self.assertEqual(self.upload("", ("one",data), ("two",data))[0], 201)
        self.assertEqual((self.storage / "two").read_bytes(), data)
        self.assertEqual(self.upload("", ("first", b"ok"), ("large", data+b"!"))[0], 413)
        self.assertEqual(self.upload("", ("partial", b"bytes"), closed=False)[0], 400)
        self.assertEqual({p.name for p in self.storage.iterdir()}, {".qwc-internal","one","two"})
        self.assertEqual(list((self.storage / ".qwc-internal").iterdir()), [])

    def test_authenticated_and_csrf_protected(self):
        actions = [("POST", API+"/"+a) for a in ("mkdir","rename","move","copy","upload")]
        actions.append(("DELETE", API))
        for method, url in actions:
            self.check(401, method, url, auth=False)
            self.check(403, method, url, csrf=False)
        for url in (API, API+"/meta", API+"/search?q=x", API+"/download"):
            self.check(401, "GET", url, auth=False)
        # Обычная HTML-форма не может завершить сессию.
        self.check(415, "POST", "/api/auth/logout", media="application/x-www-form-urlencoded")
        self.check(200, "GET", API)
        self.check(204, "POST", "/api/auth/logout", data={})
        self.check(401, "GET", API)

    def test_reject_invalid_paths_and_protect_root(self):
        for path in ("../outside", "/absolute", "a//b", "a/../b", "\0", ".qwc-internal", "x"*256):
            with self.subTest(path=path):
                self.check(400, "GET", API+"/meta", query={"path":path})
                self.check(400, "POST", API+"/mkdir", data={"path":path})
        self.check(400, "DELETE", API, query={"path":""})
        self.check(404, "GET", API+"/download", query={"path":"missing"})
        self.assertEqual(self.upload("missing", ("a",b"data"))[0], 404)
        (self.storage / "d").mkdir()
        for action in ("move","copy"):
            self.check(400, "POST", API+"/"+action, data={"path":"","destination":"new"})
            self.check(409, "POST", API+"/"+action, data={"path":"d","destination":"d/sub"})
        self.check(400, "POST", API+"/rename", data={"path":"d","name":"sub/name"})
        self.assertEqual(self.upload("", ("../invalid", b"data"))[0], 400)

    def test_unsupported_links_are_not_followed(self):
        outside = self.storage.parent / "outside"
        outside.mkdir()
        (outside / "sentinel").write_bytes(b"unchanged")
        (self.storage / "link").symlink_to(outside, target_is_directory=True)
        (self.storage / "leaf").symlink_to(outside / "sentinel")
        (self.storage / "local").touch()
        for path in ("leaf", "link/sentinel"):
            self.check(400,"GET", API+"/download", query={"path":path})
            self.check(400,"DELETE", API, query={"path":path})
        for action in ("move","copy"):
            self.check(400,"POST", API+"/"+action, data={"path":"local","destination":"link/new"})
        self.assertEqual(self.upload("link", ("new", b"data"))[0], 400)
        self.assertEqual(self.upload("", ("leaf", b"data"))[0], 409)
        self.assertEqual(self.check(200,"GET",API+"/search",query={"q":"sentinel"})["items"], [])
        self.assertEqual([p.name for p in outside.iterdir()], ["sentinel"])
        self.assertEqual((outside / "sentinel").read_bytes(), b"unchanged")

    def test_concurrent_publication(self):
        for op, success in [("upload",201), ("mkdir",201), ("rename",200)]:
            barrier = threading.Barrier(2, timeout=5)
            def contender(i):
                name = f"source{i}"
                payload = bytes([i])
                if op == "rename":
                    (self.storage / name).write_bytes(payload)
                barrier.wait()
                if op == "upload":
                    return self.upload("", (op,payload))[0]
                data = {"path":op} if op == "mkdir" else {"path":name,"name":op}
                return self.http("POST", f"{API}/{op}", data=data)[0]
            with self.subTest(op=op), ThreadPoolExecutor(max_workers=2) as pool:
                statuses = list(pool.map(contender, [0,1]))
                self.assertCountEqual(statuses, [success,409])
                if op != "mkdir":
                    winner = statuses.index(success)
                    self.assertEqual((self.storage / op).read_bytes(), bytes([winner]))
