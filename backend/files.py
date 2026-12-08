"""Descriptor-relative storage on the service user's private Linux/Termux filesystem."""

import ctypes
import errno
import fcntl
import logging
import os
import platform
import re
import secrets
import shutil
import stat
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path

from .store import ConfigurationError

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
INTERNAL = ".qwc-internal"
BLOCK = 128 * 1024
MAX_DEPTH = 128
MAX_UPLOAD_FILES = 128
WORKSPACE = re.compile(r"qwc-w1-(upload|copy|delete)-[0-9a-f]{32}")
WORKSPACE_MARKER = ".qwc-owner"
log = logging.getLogger("uvicorn.error")


class FileError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def filename(value: str) -> str:
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError:
        size = 0
    if (not 0 < size <= 255 or value in {".", "..", INTERNAL}
            or "/" in value or "\\" in value or re.match(r"[A-Za-z]:", value)
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise FileError(400, "Invalid file name")
    return value


def path_parts(value: str, *, root: bool = True) -> tuple[str, ...]:
    if value == "":
        if root:
            return ()
        raise FileError(400, "Cannot modify the storage root")
    parts = tuple(map(filename, value.split("/")))
    if len(parts) > MAX_DEPTH or len(value.encode("utf-8")) > 4096:
        raise FileError(400, "Path too long")
    return parts


def upload_limit() -> int:
    value = os.environ.get("QWC_MAX_UPLOAD_BYTES", str(1024**3))
    if not re.fullmatch(r"[0-9]{1,19}", value) or not 1 <= int(value) < 2**63:
        raise ConfigurationError("QWC_MAX_UPLOAD_BYTES must be a positive byte count")
    return int(value)


@contextmanager
def file_errors():
    try:
        yield
    except OSError as exc:
        if exc.errno in {errno.ENOSPC, errno.EDQUOT, errno.EFBIG}:
            raise FileError(507, "Insufficient storage") from None
        if exc.errno in {errno.EEXIST, errno.ENOTEMPTY}:
            raise FileError(409, "Destination already exists") from None
        if exc.errno == errno.ENOENT:
            raise FileError(404, "File or directory not found") from None
        if exc.errno == errno.ENOTDIR:
            raise FileError(400, "Expected a directory") from None
        if exc.errno in {errno.ELOOP, errno.EXDEV}:
            raise FileError(400, "Unsupported path") from None
        if exc.errno == errno.ENAMETOOLONG:
            raise FileError(400, "Path too long") from None
        if exc.errno in {errno.EACCES, errno.EPERM}:
            raise FileError(403, "Storage access denied") from None
        raise


_libc = ctypes.CDLL(None, use_errno=True)
_renameat2 = getattr(_libc, "renameat2", None)
if _renameat2 is not None:
    _renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
_renameat2_syscall = {"aarch64": 276, "x86_64": 316}.get(platform.machine())


def rename_new(src_fd: int, src: str, dst_fd: int, dst: str) -> None:
    """Atomic no-replace publish; never downgrade to stat + rename."""
    args = (src_fd, os.fsencode(src), dst_fd, os.fsencode(dst), 1)  # RENAME_NOREPLACE
    if _renameat2 is not None:
        result = _renameat2(*args)
    elif _renameat2_syscall is not None:
        # Older Android libc does not expose renameat2, though the kernel can support it.
        result = _libc.syscall(ctypes.c_long(_renameat2_syscall), *args)
    else:
        result = -1
        ctypes.set_errno(errno.ENOSYS)
    if result != 0:
        code = ctypes.get_errno()
        if code in {errno.ENOSYS, errno.EOPNOTSUPP, errno.EINVAL}:
            raise FileError(501, "Filesystem does not support atomic no-replace rename")
        raise OSError(code, os.strerror(code))


def ensure_space(fd: int, required: int) -> None:
    usage = os.fstatvfs(fd)
    if usage.f_bavail < 1 or required > usage.f_bavail * usage.f_frsize:
        raise FileError(507, "Insufficient storage")


def write_chunk(fd: int, data: memoryview) -> None:
    if not data:
        return
    ensure_space(fd, len(data))
    while data:
        count = os.write(fd, data)
        if not count:
            raise OSError(errno.EIO, "Write made no progress")
        data = data[count:]


def metadata(parts: tuple[str, ...], info: os.stat_result) -> dict:
    directory = stat.S_ISDIR(info.st_mode)
    return {
        "name": parts[-1] if parts else "",
        "path": "/".join(parts),
        "size": 0 if directory else info.st_size,
        "type": "directory" if directory else "file",
        "modified": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
    }


class Files:
    def __init__(self, storage_dir: Path):
        self.limit = upload_limit()
        fd = os.open("/", DIR)
        try:
            for name in storage_dir.parts[1:]:
                child = os.open(name, DIR, dir_fd=fd)
                os.close(fd)
                fd = child
            info = os.fstat(fd)
            self.device = info.st_dev
            try:
                self.check_node(info)
            except FileError:
                raise ConfigurationError("File storage must be owned and writable only by the service user") from None
            try:
                os.mkdir(INTERNAL, mode=0o700, dir_fd=fd)
            except FileExistsError:
                pass
            stage = os.open(INTERNAL, DIR, dir_fd=fd)
            try:
                stage_info = os.fstat(stage)
                if (stage_info.st_dev != self.device or stage_info.st_mode & 0o077
                        or stage_info.st_uid != os.getuid()):
                    raise ConfigurationError("Internal staging directory must be private")
                self.stage = stage
                self.reap_workspaces()
            except BaseException:
                os.close(stage)
                raise
        except BaseException:
            os.close(fd)
            raise
        self.root = fd

    def close(self):
        os.close(self.stage)
        os.close(self.root)

    def check_node(self, info: os.stat_result) -> os.stat_result:
        if info.st_dev != self.device:
            raise FileError(400, "Unsupported path")
        if stat.S_ISDIR(info.st_mode):
            if info.st_uid == os.getuid() and not info.st_mode & 0o022:
                return info
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            return info
        raise FileError(400, "Unsupported file or directory")

    def info(self, parent: int, name: str) -> os.stat_result:
        return self.check_node(os.stat(name, dir_fd=parent, follow_symlinks=False))

    @contextmanager
    def lock(self, *, write: bool = False):
        # A separate open file description per operation makes flock work across
        # threads and workers. Upload transfers do not hold this lock.
        fd = os.open(".", DIR, dir_fd=self.root)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            yield
        finally:
            os.close(fd)

    @contextmanager
    def directory(self, parts: tuple[str, ...], *, root: int | None = None):
        fd = os.dup(self.root if root is None else root)
        try:
            for name in parts:
                child = os.open(name, DIR, dir_fd=fd)
                os.close(fd)
                fd = child
                self.check_node(os.fstat(fd))
            yield fd
        finally:
            os.close(fd)

    def disk_usage(self) -> tuple[int, int, int]:
        info = os.fstatvfs(self.root)
        return (info.f_blocks * info.f_frsize,
                (info.f_blocks - info.f_bfree) * info.f_frsize,
                info.f_bavail * info.f_frsize)

    def get(self, parts: tuple[str, ...]) -> dict:
        with file_errors(), self.lock():
            if not parts:
                return metadata(parts, os.fstat(self.root))
            with self.directory(parts[:-1]) as parent:
                return metadata(parts, self.info(parent, parts[-1]))

    def listing(self, parts: tuple[str, ...], query: str | None = None) -> list:
        result = []
        pending = [()]
        with file_errors(), self.lock(), self.directory(parts) as base:
            while pending:
                relative = pending.pop()
                with self.directory(relative, root=base) as fd, os.scandir(fd) as children:
                    for child in children:
                        try:
                            path = parts + relative + (filename(child.name),)
                            if len(path) > MAX_DEPTH or len("/".join(path).encode()) > 4096:
                                continue
                            info = self.info(fd, child.name)
                        except (FileError, FileNotFoundError):
                            continue
                        if query is None or query in child.name.casefold():
                            result.append(metadata(path, info))
                        if query is not None and stat.S_ISDIR(info.st_mode):
                            pending.append(relative + (child.name,))
        return sorted(result, key=lambda item: item["path"])

    def mkdir(self, parts: tuple[str, ...]) -> dict:
        with file_errors(), self.lock(write=True), self.directory(parts[:-1]) as fd:
            os.mkdir(parts[-1], mode=0o700, dir_fd=fd)
            return metadata(parts, self.info(fd, parts[-1]))

    def open_file(self, parent: int, name: str) -> tuple[int, os.stat_result]:
        before = self.info(parent, name)
        if not stat.S_ISREG(before.st_mode):
            raise FileError(400, "Expected a regular file")
        fd = os.open(name, READ, dir_fd=parent)
        try:
            after = self.check_node(os.fstat(fd))
            if not stat.S_ISREG(after.st_mode) or not os.path.samestat(before, after):
                raise FileError(409, "File changed during operation")
            return fd, after
        except BaseException:
            os.close(fd)
            raise

    def download(self, parts: tuple[str, ...]) -> tuple[int, int]:
        with file_errors(), self.lock(), self.directory(parts[:-1]) as fd:
            handle, info = self.open_file(fd, parts[-1])
            return handle, info.st_size

    def transfer(self, parts: tuple[str, ...], dest: tuple[str, ...], *, copy: bool = False) -> dict:
        with file_errors(), self.lock(write=True), self.directory(parts[:-1]) as src_fd:
            if dest[:len(parts)] == parts and dest != parts:
                if stat.S_ISDIR(self.info(src_fd, parts[-1]).st_mode):
                    raise FileError(409, "Cannot place a directory inside itself")
            with self.directory(dest[:-1]) as dst_fd:
                self.require_new(dst_fd, dest[-1])
                info = self.info(src_fd, parts[-1])
                if not copy:
                    rename_new(src_fd, parts[-1], dst_fd, dest[-1])
                else:
                    with self.workspace("copy") as stage:
                        child = self.copy_node(src_fd, parts[-1], stage, "item", dest)
                        rename_new(stage, "item", dst_fd, dest[-1])
                        info = child
            return metadata(dest, info)

    def copy_node(self, src: int, name: str, dst: int, new: str, parts: tuple[str, ...]) -> os.stat_result:
        path_parts("/".join(parts))
        info = self.info(src, name)
        if stat.S_ISDIR(info.st_mode):
            ensure_space(dst, 0)
            os.mkdir(new, mode=0o700, dir_fd=dst)
            with self.directory((name,), root=src) as src_fd, self.directory((new,), root=dst) as dst_fd:
                with os.scandir(src_fd) as children:
                    for child in children:
                        self.copy_node(src_fd, child.name, dst_fd, child.name, parts + (child.name,))
        else:
            src_fd, info = self.open_file(src, name)
            try:
                ensure_space(dst, info.st_size)
                dst_fd = os.open(new, CREATE, 0o600, dir_fd=dst)
                try:
                    while chunk := os.read(src_fd, BLOCK):
                        write_chunk(dst_fd, memoryview(chunk))
                    os.fsync(dst_fd)
                finally:
                    os.close(dst_fd)
            finally:
                os.close(src_fd)
        os.utime(new, ns=(info.st_atime_ns, info.st_mtime_ns), dir_fd=dst, follow_symlinks=False)
        return self.info(dst, new)

    def remove(self, parts: tuple[str, ...]) -> None:
        with file_errors(), self.lock(write=True), self.directory(parts[:-1]) as parent:
            info = self.info(parent, parts[-1])
            if stat.S_ISDIR(info.st_mode):
                with self.directory((parts[-1],), root=parent) as fd:
                    self.check_removable(fd, 0)
                with self.workspace("delete") as stage:
                    rename_new(parent, parts[-1], stage, "item")
            else:
                os.unlink(parts[-1], dir_fd=parent)

    def check_removable(self, fd: int, depth: int) -> None:
        # Do not let recursive cleanup traverse foreign mounts or unsafe directories.
        if depth >= MAX_DEPTH:
            raise FileError(400, "Directory is too deep")
        if os.fstat(fd).st_mode & 0o700 != 0o700:
            raise FileError(403, "Directory is not writable by the service user")
        with os.scandir(fd) as children:
            for child in children:
                if child.is_dir(follow_symlinks=False):
                    with self.directory((child.name,), root=fd) as nested:
                        self.check_removable(nested, depth + 1)

    @staticmethod
    def require_new(fd: int, name: str) -> None:
        try:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise FileError(409, "Destination already exists")

    @staticmethod
    def workspace_marker(fd: int, name: str) -> bytes:
        return f"QWCloud staging v1 {name} inode={os.fstat(fd).st_ino}\n".encode("ascii")

    def private(self, info: os.stat_result, mode: int) -> bool:
        return info.st_dev == self.device and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == mode

    def known_workspace(self, fd: int, name: str) -> bool:
        if not self.private(os.fstat(fd), 0o700):
            return False
        expected = self.workspace_marker(fd, name)
        with suppress(FileNotFoundError, NotADirectoryError):
            before = os.stat(WORKSPACE_MARKER, dir_fd=fd, follow_symlinks=False)
            if not (stat.S_ISREG(before.st_mode) and self.private(before, 0o600)
                    and before.st_nlink == 1 and before.st_size == len(expected)):
                return False
            with os.fdopen(os.open(WORKSPACE_MARKER, READ, dir_fd=fd), "rb") as marker:
                info = os.fstat(marker.fileno())
                return os.path.samestat(before, info) and marker.read(len(expected) + 1) == expected
        return False

    def workspace_entries(self, fd: int, kind: str) -> list[tuple[str, bool]] | None:
        """Decline cleanup if the workspace contains unexpected top-level entries."""
        entries = []
        with os.scandir(fd) as children:
            for entry in children:
                name = entry.name
                if name == WORKSPACE_MARKER:
                    continue
                info = entry.stat(follow_symlinks=False)
                if kind == "upload":
                    part = re.fullmatch(r"part-(0|[1-9][0-9]{0,2})", name)
                    if part is None or int(part[1]) >= MAX_UPLOAD_FILES:
                        return None
                elif name != "item":
                    return None
                if stat.S_ISREG(info.st_mode) and kind != "delete":
                    if info.st_nlink != 1 or not self.private(info, 0o600):
                        return None
                    entries.append((name, False))
                elif stat.S_ISDIR(info.st_mode) and kind != "upload":
                    with self.directory((name,), root=fd) as item:
                        self.check_removable(item, 0)
                    entries.append((name, True))
                else:
                    return None
        return entries

    def clear_workspace(self, fd: int, name: str, kind: str) -> None:
        if not os.path.samestat(os.fstat(fd), os.stat(name, dir_fd=self.stage, follow_symlinks=False)):
            return
        entries = self.workspace_entries(fd, kind)
        if entries is None:
            return
        for entry, directory in entries:
            if directory:
                shutil.rmtree(entry, dir_fd=fd)
            else:
                os.unlink(entry, dir_fd=fd)
        # Keep the marker until payload removal completes so a later restart can retry.
        with suppress(FileNotFoundError):
            os.unlink(WORKSPACE_MARKER, dir_fd=fd)
        os.rmdir(name, dir_fd=self.stage)

    def reap_workspaces(self) -> None:
        with os.scandir(self.stage) as children:
            workspaces = [(entry.name, match[1]) for entry in children if (match := WORKSPACE.fullmatch(entry.name))]
        for name, kind in workspaces:
            try:
                fd = os.open(name, DIR, dir_fd=self.stage)
                try:
                    # The creator locks before writing the marker; an unmarked
                    # directory is never interpreted as ours by a scavenger.
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if self.known_workspace(fd, name):
                        self.clear_workspace(fd, name, kind)
                finally:
                    os.close(fd)
            except (BlockingIOError, FileNotFoundError, NotADirectoryError, FileError):
                continue
            except OSError:
                log.warning("Unable to clean a QWCloud staging workspace")

    @contextmanager
    def workspace(self, kind: str):
        name = f"qwc-w1-{kind}-{secrets.token_hex(16)}"
        os.mkdir(name, mode=0o700, dir_fd=self.stage)
        try:
            fd = os.open(name, DIR, dir_fd=self.stage)
        except OSError:
            os.rmdir(name, dir_fd=self.stage)
            raise
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                with os.fdopen(os.open(WORKSPACE_MARKER, CREATE, 0o600, dir_fd=fd), "wb") as marker:
                    marker.write(self.workspace_marker(fd, name))
                yield fd
            finally:
                self.clear_workspace(fd, name, kind)
        finally:
            os.close(fd)
