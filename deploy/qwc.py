#!/usr/bin/env python3
"""Private, unprivileged QWCloud release manager (Python 3.11+, Linux/Termux)."""

import argparse
import contextlib
import fcntl
import http.client
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import threading
import time
import uuid


ROOT = Path(os.environ.get("QWC_DEPLOY_ROOT", Path.home() / ".local/share/qwcloud-deploy")).expanduser().resolve()
LIMIT = 128 * 1024**2
RELEASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ASSET = re.compile(
    r"frontend/dist/assets/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\."
    r"(?:js|mjs|css|svg|png|jpe?g|gif|webp|avif|ico|woff2?|ttf)"
)
REQUIRED = {"backend/__init__.py", "backend/main.py", "requirements.txt", "frontend/dist/index.html"}
OPTIONAL = {"deploy/sample_resources.py"}


class Failure(Exception):
    pass


def allowed(name):
    path = PurePosixPath(name)
    return (
        str(path) == name and not any(part.startswith(".") for part in path.parts)
        and (name in REQUIRED | OPTIONAL or re.fullmatch(r"backend/[A-Za-z_][A-Za-z0-9_]*\.py", name)
             or ASSET.fullmatch(name))
    )


def check_bundle(names):
    if not REQUIRED.issubset(names) or not any(name.startswith("frontend/dist/assets/") for name in names):
        raise Failure("Bundle lacks backend, requirements or built frontend; build frontend first")


def pack(repo, output):
    files = []
    for dirname in ("backend", "frontend", "frontend/dist", "frontend/dist/assets"):
        if (repo / dirname).is_symlink() or not (repo / dirname).is_dir():
            raise Failure(f"Missing directory or symlink: {dirname}")
    paths = [repo / "requirements.txt", repo / "frontend/dist/index.html"]
    paths.extend(sorted((repo / "backend").glob("*.py")))
    for name in sorted(OPTIONAL):
        helper = repo / name
        if helper.exists() or helper.is_symlink():
            if helper.parent.is_symlink():
                raise Failure("Symlink in helper directory")
            paths.append(helper)
    for directory, subdirs, names in os.walk(repo / "frontend/dist/assets"):
        subdirs.sort()
        for dirname in subdirs:
            if (Path(directory) / dirname).is_symlink():
                raise Failure("Symlink in frontend assets")
        paths.extend(Path(directory) / name for name in sorted(names))
    for path in paths:
        name = path.relative_to(repo).as_posix()
        info = path.lstat()
        if not allowed(name) or not stat.S_ISREG(info.st_mode):
            raise Failure(f"Unexpected bundle file: {name}")
        files.append((path, name, info.st_size))
    check_bundle({name for _, name, _ in files})
    if len(files) > 4096 or sum(size for _, _, size in files) > LIMIT:
        raise Failure("Bundle exceeds size or file count limit")
    with output.open("xb") as target, tarfile.open(fileobj=target, mode="w:gz") as archive:
        for path, name, size in files:
            info = tarfile.TarInfo(name)
            info.size, info.mode = size, 0o600
            with path.open("rb") as source:
                archive.addfile(info, source)


def unpack(source, dest):
    seen = set()
    size = 0
    with tarfile.open(fileobj=source, mode="r|gz") as archive:
        for member in archive:
            name = member.name
            size += member.size
            if (not member.isreg() or member.sparse is not None or not allowed(name)
                    or name in seen or member.size < 0 or size > LIMIT or len(seen) >= 4096):
                raise Failure("Archive contains unsupported paths, types, duplicates or exceeds limits")
            seen.add(name)
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as content, target.open("xb") as output:
                shutil.copyfileobj(content, output)
    check_bundle(seen)


def private_dir(path, parents=False):
    path.mkdir(parents=parents, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Failure(f"Directory must be private and owned by this user: {path}")


def read_json(path, default=None):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return default
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Failure(f"Not a private regular file owned by this user: {path}")
    return json.loads(path.read_text())


def write_json(path, value):
    temporary = path.with_name(f".{path.name}-{uuid.uuid4().hex}")
    try:
        with temporary.open("x") as output:
            json.dump(value, output)
            output.write("\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def release_path(name):
    if not isinstance(name, str) or not RELEASE.fullmatch(name):
        raise Failure("Invalid release ID (use letters, digits, ., _, -; start with alphanumeric)")
    return ROOT / "releases" / name


def installed(name):
    release = release_path(name)
    if not (release / ".ready").is_file() or not (release / ".venv/bin/python").is_file():
        raise Failure(f"Release not ready: {name}")
    return release


def install(name, bundle):
    release = release_path(name)
    release.mkdir()
    try:
        with (contextlib.nullcontext(sys.stdin.buffer) if bundle == "-" else open(bundle, "rb")) as source:
            unpack(source, release)
        subprocess.run([sys.executable, "-m", "venv", str(release / ".venv")], check=True)
        python = release / ".venv/bin/python"
        subprocess.run([python, "-m", "pip", "--disable-pip-version-check", "install", "--no-cache-dir",
                        "-r", "requirements.txt"], cwd=release, check=True)
        subprocess.run([python, "-c", "import backend.main"], cwd=release, check=True)
        (release / ".ready").touch()
    except BaseException:
        shutil.rmtree(release)
        raise
    print(f"Installed {name}; running release and data untouched.")


def settings():
    config = read_json(ROOT / "config.json", {})
    if not isinstance(config, dict) or set(config) - {"port", "max_upload_bytes"}:
        raise Failure("config.json supports only port and max_upload_bytes")
    port = config.get("port", 8000)
    size = config.get("max_upload_bytes", 1024**3)
    if type(port) is not int or not 1024 <= port <= 65535 or type(size) is not int or size < 1:
        raise Failure("Invalid port (1024–65535) or max_upload_bytes (positive integer)")
    return port, size


def service_env():
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("QWC_", "PYTHON", "UVICORN_"))}
    env.update(QWC_DB_PATH=str(ROOT / "data/metadata.sqlite3"), QWC_STORAGE_DIR=str(ROOT / "data/storage"),
               QWC_MAX_UPLOAD_BYTES=str(settings()[1]))
    return env


def bootstrap(name):
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        raise Failure("Bootstrap requires a private interactive terminal (SSH with -t)")
    if running():
        raise Failure("Stop QWCloud before bootstrap")
    release = installed(name)
    code = """
import getpass, os, sys, warnings
from backend.store import ConfigurationError, Store
warnings.simplefilter("error", getpass.GetPassWarning)
try:
    username = getpass.getpass("Owner login: ")
    password = getpass.getpass("Owner password: ")
    repeated = getpass.getpass("Repeat password: ")
except (getpass.GetPassWarning, EOFError):
    sys.exit("A private terminal with echo control is required")
if not username.strip() or not password.strip() or password != repeated:
    sys.exit("Empty or mismatched credentials")
os.environ.update(QWC_OWNER_USERNAME=username, QWC_OWNER_PASSWORD=password)
try:
    Store.from_env().initialize()
except ConfigurationError as exc:
    sys.exit(str(exc))
"""
    # Do not place credentials in argv, the inherited environment, or any file.
    subprocess.run([release / ".venv/bin/python", "-c", code], cwd=release, env=service_env(), check=True)
    print("Owner initialized if absent; an existing password was not changed.")


def process(pid):
    proc = Path("/proc") / str(pid)
    try:
        state = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        if state[0] in {"Z", "X"} or proc.stat().st_uid != os.getuid():
            return None
        args = (proc / "cmdline").read_bytes().split(b"\0")[:-1]
    except (FileNotFoundError, ProcessLookupError):
        return None
    return state[19], args


def running():
    record = read_json(ROOT / "run/process.json")
    if record:
        current = process(record["pid"])
        if current and current[0] == record["ticks"] and current[1][1:4] == [
            os.fsencode(record["manager"]), b"_serve", record["token"].encode("ascii")
        ]:
            return record
    return None


def request_stop(record):
    # Unique to this launch. Never signal an arbitrary/reused PID.
    (ROOT / "run" / f"stop-{record['token']}").touch()


def stop():
    record = running()
    if record:
        request_stop(record)
        deadline = time.monotonic() + 35
        while running():
            if time.monotonic() >= deadline:
                raise Failure("Verified worker did not stop; no signal sent; inspect private log")
            time.sleep(0.1)
        (ROOT / "run" / f"stop-{record['token']}").unlink(missing_ok=True)
    stale = read_json(ROOT / "run/process.json")
    if stale:
        (ROOT / "run" / f"stop-{stale['token']}").unlink(missing_ok=True)
    (ROOT / "run/process.json").unlink(missing_ok=True)


def healthy(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        return response.status == 200 and json.loads(response.read(256)) == {"status": "ok"}
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def start(name):
    release = installed(name)
    port, _ = settings()
    manager = str(Path(__file__).resolve())
    if record := running():
        if record["release"] == name and record["port"] == port and healthy(port):
            return
        raise Failure("A verified worker already exists; stop it first")
    stop()  # Remove only stale QWCloud runtime metadata.
    token = uuid.uuid4().hex
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("127.0.0.1", port))
            listener.listen(128)
        except OSError as exc:
            raise Failure(f"Cannot bind private port {port}; existing service untouched: {exc}") from exc
        worker = subprocess.Popen(
            [release / ".venv/bin/python", manager, "_serve", token, str(listener.fileno()), str(ROOT)],
            cwd=release, env=service_env(), start_new_session=True, pass_fds=(listener.fileno(),),
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            identity = process(worker.pid)
            if not identity:
                raise Failure("Worker exited before startup")
            write_json(ROOT / "run/process.json", {
                "pid": worker.pid, "ticks": identity[0], "manager": manager, "token": token,
                "release": name, "port": port,
            })
            worker.stdin.write(b"1")
        finally:
            worker.stdin.close()
    deadline = time.monotonic() + 30
    try:
        while worker.poll() is None and time.monotonic() < deadline:
            if running() and healthy(port) and running():
                return
            time.sleep(0.15)
        raise Failure("Worker startup failed; inspect private log: " + str(ROOT / "logs/service.log"))
    except BaseException:
        stop()
        worker.poll()
        raise


def serve(token, fd, root):
    import logging
    from logging.handlers import RotatingFileHandler

    # Parent must record our PID before allowing application startup. EOF => abort.
    if sys.stdin.buffer.read(1) != b"1":
        return
    logfile = root / "logs/service.log"
    class BoundedFormatter(logging.Formatter):
        def format(self, record):
            return super().format(record)[:8192]

    handler = RotatingFileHandler(logfile, maxBytes=256 * 1024, backupCount=2, encoding="utf-8")
    handler.setFormatter(BoundedFormatter("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    log = logging.getLogger("qwcloud.deploy")
    try:
        import uvicorn

        # Executing the manager by pathname puts the tools directory, not the release, on sys.path.
        sys.path.insert(0, os.getcwd())
        listener = socket.socket(fileno=fd)
        server = uvicorn.Server(uvicorn.Config(
            "backend.main:app", log_config=None, access_log=False, proxy_headers=False,
            timeout_graceful_shutdown=25, backlog=128,
        ))

        def watch():
            stopfile = root / "run" / f"stop-{token}"
            while not stopfile.exists():
                time.sleep(0.15)
            server.should_exit = True

        threading.Thread(target=watch, daemon=True).start()
        with listener:
            server.run(sockets=[listener])
    except Exception:
        log.exception("Worker stopped with an error")
        raise


def activate(name, selection):
    installed(name)
    port, _ = settings()
    old = running()
    if old and old["port"] != port:
        raise Failure("Configured port differs from the active worker; stop explicitly before changing ports")
    restore = old and old["release"]
    if restore and restore != name:
        stop()
    try:
        start(name)
    except (Failure, OSError):
        if restore and restore != name:
            try:
                start(restore)
            except (Failure, OSError) as exc:
                raise Failure(f"Switch failed; could not restart {restore}: {exc}") from exc
            print(f"Switch failed; restored {restore}.", file=sys.stderr)
        raise
    if selection.get("current") != name:
        write_json(ROOT / "selection.json", {"current": name, "previous": selection.get("current")})
    print(f"Active: {name}")


def main():
    if len(sys.argv) == 5 and sys.argv[1] == "_serve":
        serve(sys.argv[2], int(sys.argv[3]), Path(sys.argv[4]))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    bundle = subs.add_parser("pack")
    bundle.add_argument("archive", type=Path)
    bundle.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    unpacker = subs.add_parser("install")
    unpacker.add_argument("release")
    unpacker.add_argument("archive", help="Path or '-' for gzip tar over stdin")
    for action in ("bootstrap", "activate"):
        subs.add_parser(action).add_argument("release")
    for action in ("start", "stop", "restart", "status", "rollback"):
        subs.add_parser(action)
    args = parser.parse_args()
    if args.action == "pack":
        pack(args.repo.resolve(), args.archive)
        return 0
    private_dir(ROOT, parents=True)
    for directory in ("releases", "data", "data/storage", "run", "logs"):
        private_dir(ROOT / directory)
    with (ROOT / "run/lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        selection = read_json(ROOT / "selection.json", {})
        current = selection.get("current")
        if args.action == "install":
            install(args.release, args.archive)
        elif args.action == "bootstrap":
            bootstrap(args.release)
        elif args.action == "activate":
            activate(args.release, selection)
        elif args.action == "rollback":
            if not selection.get("previous"):
                raise Failure("No previous release")
            activate(selection["previous"], selection)
        elif args.action in {"restart", "start"}:
            if not current:
                raise Failure("No selected release; use activate RELEASE")
            installed(current)
            port, _ = settings()
            if args.action == "restart":
                if (record := running()) and record["port"] != port:
                    raise Failure("Configured port differs from the active worker; stop explicitly before changing ports")
                stop()
            start(current)
            print(f"Running: {current}")
        elif args.action == "stop":
            stop()
            print("Stopped")
        elif args.action == "status":
            print(f"Selected: {current or '-'}; previous: {selection.get('previous') or '-'}")
            if record := running():
                ok = healthy(record["port"])
                print(f"{'Healthy' if ok else 'Unhealthy'}: {record['release']}; "
                      f"PID {record['pid']}; 127.0.0.1:{record['port']}")
                return 0 if ok else 1
            print("Stopped")
            return 1
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main())
    except (Failure, OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as error:
        print(f"qwc: {error}", file=sys.stderr)
        sys.exit(1)
