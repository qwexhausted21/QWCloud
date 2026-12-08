"""Сбои передачи/записи: реальный локальный HTTP, только временное хранилище."""

import time
from http.client import HTTPConnection

from tests.test_file_operations import FileServerCase


class UploadRecoveryTest(FileServerCase):
    @property
    def stage(self):
        return self.storage / ".qwc-internal"

    def until(self, condition, message):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(.02)
        self.fail(message)

    def partial_upload(self):
        # Отправить только часть обещанного Content-Length. Перед разрывом убеждаемся,
        # что данные *действительно записаны*, иначе проверка очистки ничего не докажет.
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        prefix = (b'--recovery\r\nContent-Disposition: form-data; name="file"; '
                  b'filename="partial.bin"\r\n\r\n' + b"x" * 32768)
        suffix = b"\r\n--recovery--\r\n"
        conn.putrequest("POST", "/api/files/upload")
        for key, value in {
            "Cookie": self.cookie, "X-QWC-CSRF": "1",
            "Content-Type": "multipart/form-data; boundary=recovery",
            "Content-Length": str(len(prefix) + len(suffix)),
        }.items():
            conn.putheader(key, value)
        conn.endheaders(prefix)
        self.until(lambda: any(p.stat().st_size > 0 for p in self.stage.glob("*/part-0")),
                   "Часть файла не записана во временную область")
        self.assertFalse((self.storage / "partial.bin").exists())
        return conn, suffix

    def test_socket_disconnect_cleans_staging(self):
        conn, _ = self.partial_upload()
        conn.close()
        self.until(lambda: not any(self.stage.iterdir()), "После disconnect остались данные")
        self.assertFalse((self.storage / "partial.bin").exists())

    def test_sigkill_restart_reaps_only_owned_staging(self):
        conn, _ = self.partial_upload()
        self.server.kill()
        self.server.wait(timeout=5)
        conn.close()
        self.assertTrue(list(self.stage.glob("*/part-0")))
        sentinel = self.stage / "not-a-workspace"
        sentinel.write_bytes(b"keep")
        self.start_server()
        self.assertEqual(list(self.stage.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_bytes(), b"keep")
        self.assertFalse((self.storage / "partial.bin").exists())

    def test_start_of_second_worker_preserves_active_upload(self):
        conn, suffix = self.partial_upload()
        self.start_server()  # Та же SQLite и та же файловая система.
        self.assertEqual(self.check(200, "GET", "/api/files")["items"], [])
        conn.send(suffix)
        response = conn.getresponse()
        self.assertEqual(response.status, 201, response.read())
        self.assertEqual((self.storage / "partial.bin").read_bytes(), b"x" * 32768)
        self.assertFalse(any(self.stage.iterdir()))

    def test_insufficient_space_before_write_and_during_write(self):
        # Fault injection только в дочернем тестовом worker, без квот/монтирования.
        full = """
import os
from types import SimpleNamespace
os.fstatvfs = lambda fd: SimpleNamespace(f_bavail=0, f_frsize=4096)
"""
        write_failure = """
import errno
from backend import uploads
write = uploads.write_chunk
def fail_after_partial_write(fd, data):
    write(fd, data[:1])
    raise OSError(errno.ENOSPC, "simulated full disk")
uploads.write_chunk = fail_after_partial_write
"""
        for phase, setup in [("free-space", full), ("write", write_failure)]:
            with self.subTest(phase=phase):
                worker = self.start_server(setup)
                status, _, body = self.upload("", ("new.bin", b"sample payload"))
                self.assertEqual(status, 507, body)
                self.assertFalse((self.storage / "new.bin").exists())
                self.assertEqual(list(self.stage.iterdir()), [])
                self.stop_server(worker)
