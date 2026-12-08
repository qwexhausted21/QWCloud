"""Run an optional browser check against a throwaway production-mode QWCloud."""

import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]


def main(command):
    if not command:
        sys.exit("Usage: python tests/browser/run.py <browser-test-command> [arguments...]")
    if not (ROOT / "frontend/dist/index.html").is_file():
        sys.exit("Build frontend/dist before running browser checks.")
    with tempfile.TemporaryDirectory(prefix="qwc-browser-") as tmp:
        env = {k: v for k, v in os.environ.items() if not k.startswith("QWC_")}
        env.update(QWC_OWNER_USERNAME="local-browser-test", QWC_OWNER_PASSWORD=secrets.token_urlsafe(24),
                   QWC_DB_PATH=f"{tmp}/metadata.sqlite3", QWC_STORAGE_DIR=f"{tmp}/storage")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{sock.getsockname()[1]}"
            server = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app",
                                       "--fd", str(sock.fileno()), "--no-access-log"], cwd=ROOT,
                                      env=env, pass_fds=(sock.fileno(),))
        try:
            deadline = time.monotonic() + 15
            while server.poll() is None and time.monotonic() < deadline:
                try:
                    with urlopen(url + "/api/health", timeout=1) as r:
                        if json.load(r) == {"status": "ok"}:
                            break
                except OSError:
                    time.sleep(.05)
            else:
                sys.exit("Local test server failed to start.")
            return subprocess.run(command, cwd=ROOT, env=env | {"TEST_URL": url, "TEST_TMP": tmp}).returncode
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
