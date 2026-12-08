#!/usr/bin/env python3
"""Проверка среды QWCloud: python3 phone_probe.py [--storage ПУТЬ]."""

import argparse
from contextlib import closing, contextmanager
import errno
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile


class Incompatible(Exception):
    pass


def unknown(exc):
    code = getattr(exc, "errno", None)
    return f"неизвестно ({errno.errorcode.get(code, type(exc).__name__)})"


def check(label, probe, *args):
    try:
        result = probe(*args) or "OK"
    except Incompatible as exc:
        result = f"несовместимо ({exc})"
    except Exception as exc:
        result = unknown(exc)
    print(f"{label}: {result}")


def ensurepip_info():
    import ensurepip

    return f"pip {ensurepip.version()} (только версия, без установки)"


def ssl_info():
    import ssl

    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    return ssl.OPENSSL_VERSION


def sqlite_info():
    import sqlite3

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("SELECT 1").fetchone()
    return sqlite3.sqlite_version


def memory():
    values = {}
    with open("/proc/meminfo", encoding="ascii") as info:
        for line in info:
            match = re.fullmatch(r"(MemAvailable|MemTotal):\s+(\d+) kB\s*", line)
            if match:
                values[match[1]] = f"{int(match[2]) / 1024:.0f} МиБ"
    return " / ".join(values.get(key, "неизвестно") for key in ("MemAvailable", "MemTotal"))


def home_space():
    fs = os.statvfs(Path.home())
    return f"{fs.f_bavail * fs.f_frsize} / {fs.f_blocks * fs.f_frsize} Б"


def storage_parent(path):
    path = path.expanduser().absolute()
    candidate = path
    while True:
        try:
            candidate.lstat()
        except FileNotFoundError:
            candidate = candidate.parent
        else:
            # Не отступаем к другой ФС, если обнаружена битая ссылка.
            return candidate.resolve(strict=True), candidate == path


@contextmanager
def opened(path, flags, *, dir_fd=None):
    fd = os.open(path, flags, 0o600, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def write_file(dfd, name, data):
    with opened(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, dir_fd=dfd) as fd:
        if os.write(fd, data) != len(data):
            raise Incompatible("неполная запись")


def read_file(dfd, name):
    with opened(name, os.O_RDONLY, dir_fd=dfd) as fd:
        return os.read(fd, 16)


def write_access(tmp):
    path = Path(tmp) / "write"
    path.write_bytes(b"test")
    if path.read_bytes() != b"test":
        raise Incompatible("прочитаны другие данные")


def nofollow(tmp):
    flags = os.O_RDONLY | os.O_NOFOLLOW
    with opened(tmp, os.O_RDONLY | os.O_DIRECTORY) as dfd:
        write_file(dfd, "real", b"test")
        os.mkdir("dir", dir_fd=dfd)
        for target, mode, errors in (
            ("real", flags, {errno.ELOOP}),
            ("dir", flags | os.O_DIRECTORY, {errno.ELOOP, errno.ENOTDIR}),
        ):
            with opened(target, mode, dir_fd=dfd):
                pass
            link = target + "-link"
            os.symlink(target, link, dir_fd=dfd)
            try:
                with opened(link, mode, dir_fd=dfd):
                    raise Incompatible("O_NOFOLLOW пропустил ссылку")
            except OSError as exc:
                if exc.errno not in errors:
                    raise


def flock_probe(tmp):
    import fcntl

    path = Path(tmp) / "lock"
    lock = fcntl.LOCK_EX | fcntl.LOCK_NB
    with opened(path, os.O_CREAT | os.O_EXCL | os.O_RDWR) as first, opened(path, os.O_RDWR) as second:
        fcntl.flock(first, lock)
        try:
            fcntl.flock(second, lock)
        except BlockingIOError:
            pass
        else:
            raise Incompatible("вторая блокировка не была отклонена")
        fcntl.flock(first, fcntl.LOCK_UN)
        fcntl.flock(second, lock)


def rename_probe(tmp):
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is not None:
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        prefix = ()
    else:
        # Как в backend: старый Android libc может не экспортировать renameat2.
        number = {"aarch64": 276, "x86_64": 316}.get(platform.machine())
        if number is None:
            raise Incompatible("нет обёртки libc и известного номера syscall")
        rename = libc.syscall
        rename.restype = ctypes.c_long
        prefix = (ctypes.c_long(number),)

    def move(dfd, dest):
        if rename(*prefix, dfd, b"src", dfd, dest, 1) == 0:  # RENAME_NOREPLACE
            return 0
        code = ctypes.get_errno()
        if code in {errno.ENOSYS, errno.EOPNOTSUPP, errno.EINVAL}:
            raise Incompatible(errno.errorcode[code])
        return code

    with opened(tmp, os.O_RDONLY | os.O_DIRECTORY) as dfd:
        write_file(dfd, "src", b"source")
        write_file(dfd, "dst", b"existing")
        code = move(dfd, b"dst")
        if code not in (0, errno.EEXIST):
            raise OSError(code, os.strerror(code))
        if code != errno.EEXIST or read_file(dfd, "src") != b"source" or read_file(dfd, "dst") != b"existing":
            raise Incompatible("коллизия не сохранила оба файла")
        code = move(dfd, b"new")
        if code:
            raise OSError(code, os.strerror(code))
        if read_file(dfd, "new") != b"source" or os.path.lexists(Path(tmp) / "src"):
            raise Incompatible("неверный результат переименования")


def venv_probe(tmp):
    import venv

    venv.EnvBuilder(with_pip=False).create(str(Path(tmp) / "venv"))
    return "OK (создан без pip)"


def storage_checks(path):
    if path is None:
        root = os.environ.get("QWC_DEPLOY_ROOT")
        base = Path(root) if root is not None else Path.home() / ".local/share/qwcloud-deploy"
        path = base / "data/storage"
    parent, exact = storage_parent(path)
    with tempfile.TemporaryDirectory(prefix=".qwc-probe-", dir=parent) as tmp:
        print("ФС хранилища: " + ("целевой каталог" if exact else "ближайший существующий родитель"))
        check("Запись", write_access, tmp)
        check("dir_fd/O_NOFOLLOW", nofollow, tmp)
        check("flock", flock_probe, tmp)
        check("renameat2(RENAME_NOREPLACE)", rename_probe, tmp)
        check("venv", venv_probe, tmp)
    return "OK"


def ssh_listener():
    ss = shutil.which("ss")
    if ss is None:
        return "неизвестно (ss не найден)"
    result = subprocess.run(
        [ss, "-H", "-ltnp"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=5, check=False,
    )
    if result.returncode == 0 and not result.stderr:
        for line in result.stdout.splitlines():
            fields = line.split(None, 5)
            if len(fields) == 6 and fields[0] == b"LISTEN" and re.match(
                rb'users:\((?:\("[^"]*",pid=\d+,fd=\d+\),)*\("sshd",pid=\d+,fd=\d+\)(?:,|\))',
                fields[5],
            ):
                return "виден (TCP, имя процесса sshd)"
    return "неизвестно (ss не подтвердил процесс sshd; видимость может быть ограничена)"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--storage", type=Path, help="целевой каталог хранения (не создаётся)")
    args = parser.parse_args()
    print(f"Архитектура: {platform.machine() or 'неизвестно'}; Python: {platform.python_version()}")
    if sys.version_info < (3, 11):
        print("Python: несовместимо (для QWCloud требуется 3.11+)")
    check("ensurepip", ensurepip_info)
    check("ssl", ssl_info)
    check("sqlite3", sqlite_info)
    check("RAM MemAvailable / MemTotal", memory)
    check("ФС $HOME доступно / всего", home_space)
    check("Временный каталог ФС хранилища (создание и очистка)", storage_checks, args.storage)
    check("sshd", lambda: shutil.which("sshd") or "не найден")
    check("SSH listener", ssh_listener)
    print("Готовность развёртывания не подтверждена: HTTPS, установка и фон не проверялись.")


if __name__ == "__main__":
    main()
