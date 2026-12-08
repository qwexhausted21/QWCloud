#!/usr/bin/env python3
"""HTTPS acceptance client; --self-test uses an isolated loopback TLS server on Arch."""
import argparse
from contextlib import closing, contextmanager
import getpass
import hashlib
import http.client
from http.cookies import SimpleCookie
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode, urlsplit

SIZE = 48 * 1024**2
BLOCK = 128 * 1024
COOKIE = "__Host-qwc_session"
CSRF = {"X-QWC-CSRF": "1"}
TAILNET = [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")]


class Failure(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Failure(message)


class Client:
    def __init__(self, base, cafile=None):
        url = urlsplit(base)
        require(url.scheme == "https" and url.hostname and url.path in ("", "/")
                and not (url.username or url.password or url.query or url.fragment),
                "Нужен HTTPS-origin без учётных данных, пути и query.")
        self.host, self.port = url.hostname, url.port or 443
        self.tls = ssl.create_default_context(cafile=cafile)
        self.cookie = ""

    @contextmanager
    def response(self, status, method, url, *, body=None, headers=None):
        # No proxy, redirects or verify=False. Check the actual TLS peer before sending HTTP.
        with closing(http.client.HTTPSConnection(self.host, self.port, context=self.tls, timeout=120)) as conn:
            conn.connect()
            addr = ipaddress.ip_address(conn.sock.getpeername()[0])
            require(addr.is_loopback or any(addr in net for net in TAILNET),
                    "Адрес вне loopback/tailnet; запрос не отправлен.")
            h = dict(headers or {})
            if self.cookie:
                h["Cookie"] = self.cookie
            conn.request(method, url, body=body, headers=h)
            with closing(conn.getresponse()) as r:
                require(r.status == status, f"{method} {url.split('?')[0]}: {r.status} вместо {status}")
                yield r

    def call(self, status, method, url, *, data=None, csrf=False):
        headers = dict(CSRF) if csrf else {}
        body = None
        if data is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data).encode()
        with self.response(status, method, url, body=body, headers=headers) as r:
            content = r.read(64 * 1024 + 1)
            require(len(content) <= 64 * 1024, "Неожиданно большой JSON-ответ.")
            return (json.loads(content) if content else None), r.headers


def run(client, credentials, restart=None):
    body, _ = client.call(200, "GET", "/api/health")
    require(body == {"status": "ok"}, "Неожиданный /api/health. Проверка остановлена до входа.")
    client.call(401, "GET", "/api/system")
    client.call(401, "GET", "/api/files")
    _, headers = client.call(200, "POST", "/api/auth/login", data=credentials())
    jar = SimpleCookie()
    jar.load(headers.get("Set-Cookie", ""))
    c = jar.get(COOKIE)
    require(c and c.value and c["secure"] and c["httponly"] and c["samesite"].lower() == "strict"
            and c["path"] == "/" and not c["domain"], "Неверные атрибуты сессионной cookie.")
    client.cookie = f"{COOKIE}={c.coded_value}"
    folder = "qa-" + secrets.token_hex(16)
    url = lambda endpoint, path: "/api/files" + endpoint + "?" + urlencode({"path": path})
    created = False
    try:
        system, _ = client.call(200, "GET", "/api/system")
        require(system["storage"]["free_bytes"] >= SIZE + 8 * 1024**2, "Недостаточно места для проверки.")
        # Never adopt an existing directory (including on 409).
        client.call(201, "POST", "/api/files/mkdir", data={"path": folder}, csrf=True)
        created = True
        client.call(403, "POST", "/api/files/mkdir", data={"path": folder + "/denied"})
        print("OK: авторизация, cookie, CSRF, новый временный каталог.")
        boundary = secrets.token_hex(20)
        begin = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="probe.bin"'
                 '\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
        end = f"\r\n--{boundary}--\r\n".encode()
        sent = hashlib.sha256()

        def chunks():
            yield begin
            for _ in range(SIZE // BLOCK):
                block = os.urandom(BLOCK)
                sent.update(block)
                yield block
            yield end

        with client.response(201, "POST", url("/upload", folder), body=chunks(), headers={
            **CSRF, "Content-Type": "multipart/form-data; boundary=" + boundary,
            "Content-Length": str(len(begin) + SIZE + len(end)),
        }):
            pass
        print("OK: отправлено 48 МиБ.", flush=True)
        if restart:
            restart()
        dest = folder + "/probe.bin"
        received, size = hashlib.sha256(), 0
        with client.response(200, "GET", url("/download", dest)) as r:
            require(r.getheader("Content-Length") == str(SIZE), "Неверный размер ответа.")
            while chunk := r.read(BLOCK):
                size += len(chunk)
                received.update(chunk)
        require(size == SIZE and sent.digest() == received.digest(), "Скачанные байты не совпадают.")
        client.call(200, "POST", "/api/files/rename", data={"path": dest, "name": "renamed.bin"}, csrf=True)
        new = folder + "/renamed.bin"
        client.call(204, "DELETE", url("", new), csrf=True)
        client.call(404, "GET", url("/meta", new))
        listing, _ = client.call(200, "GET", url("", folder))
        require(listing == {"items": []}, "Неожиданное содержимое QA-каталога; не удаляем.")
        client.call(204, "DELETE", url("", folder), csrf=True)
        created = False
        print("OK: размер и SHA-256 совпали; переименование и удаление проверены.")
    finally:
        if created:
            print(f"Проверка прервана; проверьте только наш каталог {folder}.", file=sys.stderr)
        _, headers = client.call(204, "POST", "/api/auth/logout", data={})
    require("max-age=0" in headers.get("Set-Cookie", "").lower(), "Выход не сбросил cookie.")
    client.call(401, "GET", "/api/system")  # intentionally replay the ORIGINAL cookie
    print("OK: выход, отказ со старой cookie.")


def self_test():
    # Test-only identity, cert, disk and database; neither read nor modify owner settings.
    with tempfile.TemporaryDirectory(prefix="qwc-https-") as tmp, socket.socket() as sock:
        base = Path(tmp)
        cert, key = base / "cert.pem", base / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", str(key), "-out", str(cert)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        creds = {"username": "qa", "password": secrets.token_urlsafe(32)}
        env = {k: v for k, v in os.environ.items() if not k.startswith("QWC_")}
        env.update(QWC_DB_PATH=str(base / "db"), QWC_STORAGE_DIR=str(base / "files"))
        client = Client(f"https://127.0.0.1:{sock.getsockname()[1]}", str(cert))
        processes = []

        def start(bootstrap=False):
            extra = dict(QWC_OWNER_USERNAME=creds["username"], QWC_OWNER_PASSWORD=creds["password"]) if bootstrap else {}
            process = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--fd", str(sock.fileno()),
                                        "--ssl-keyfile", str(key), "--ssl-certfile", str(cert), "--no-access-log"],
                                       cwd=Path(__file__).resolve().parents[1], env=env | extra,
                                       pass_fds=(sock.fileno(),), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            processes.append(process)
            for _ in range(150):
                require(process.poll() is None, "Uvicorn не запустился.")
                try:
                    with socket.create_connection(sock.getsockname(), timeout=.15) as s:
                        with client.tls.wrap_socket(s, server_hostname="127.0.0.1"):
                            return
                except OSError:
                    time.sleep(.05)
            raise Failure("Uvicorn не готов.")

        def stop(process):
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

        def restart():
            stop(processes[-1])
            start()  # same DB, disk and certificate; no bootstrap credentials

        try:
            start(True)
            run(client, lambda: creds, restart)
            print("Проверено локально: рестарт между отправкой и скачиванием; не проверка рабочего сервера.")
        finally:
            for process in processes:
                if process.poll() is None:
                    stop(process)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--self-test", action="store_true")
    group.add_argument("--url", help="проверенный HTTPS-origin действующего QWCloud в tailnet")
    p.add_argument("--pause-for-restart", action="store_true")
    args = p.parse_args()
    if args.self_test:
        self_test()
        return
    require(sys.stdin.isatty() and sys.stderr.isatty(), "Для реального входа нужен приватный терминал.")
    import warnings
    warnings.simplefilter("error", getpass.GetPassWarning)
    run(Client(args.url), lambda: {"username": getpass.getpass("Логин: "), "password": getpass.getpass("Пароль: ")},
        (lambda: input("Перезапустите проверяемый QWCloud, закройте SSH и нажмите Enter: ")) if args.pause_for_restart else None)


if __name__ == "__main__":
    try:
        main()
    except (Failure, OSError, ValueError, KeyError, http.client.HTTPException, EOFError, getpass.GetPassWarning,
            subprocess.SubprocessError) as error:
        sys.exit(f"Проверка не завершена: {error}")
