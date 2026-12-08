"""Incremental multipart ingestion; only file bodies are written to disk."""

import os
import re
from contextlib import ExitStack

from python_multipart.multipart import MultipartParser, parse_options_header

from .files import (
    CREATE, MAX_UPLOAD_FILES, FileError, Files, ensure_space, filename, metadata, path_parts, rename_new, write_chunk,
)

MAX_FILES = MAX_UPLOAD_FILES
MAX_HEADERS = 8 * 1024
MAX_FRAMING = MAX_FILES * (MAX_HEADERS + 128) + 128
BOUNDARY = re.compile(rb"[0-9A-Za-z'()+_,./:=? -]{1,70}")
PARAMETER = re.compile(rb'''[ \t]*;[ \t]*([A-Za-z0-9_-]+)[ \t]*=[ \t]*(?:"((?:[^"\\]|\\.)*)"|([^ \t;"]+))[ \t]*''')


def bad_multipart() -> FileError:
    return FileError(400, "Invalid multipart upload; expected file parts named 'file'")


def boundary_for(content_type: str) -> bytes:
    if len(content_type) > MAX_HEADERS:
        raise bad_multipart()
    media_type, params = parse_options_header(content_type)
    if media_type != b"multipart/form-data":
        raise FileError(415, "Expected multipart/form-data")
    boundary = params.get(b"boundary", b"")
    if not BOUNDARY.fullmatch(boundary) or boundary.endswith(b" "):
        raise bad_multipart()
    return boundary


def part_name(disposition: bytes) -> str:
    # Do not silently strip a Windows path or interpret filename*= as a basename.
    prefix = b"form-data"
    if disposition[:len(prefix)].lower() != prefix:
        raise bad_multipart()
    pos = len(prefix)
    params = {}
    while pos < len(disposition):
        match = PARAMETER.match(disposition, pos)
        if match is None:
            raise bad_multipart()
        key, quoted, token = match.groups()
        key = key.lower()
        if key in params:
            raise bad_multipart()
        params[key] = re.sub(rb"\\([\\\"])", rb"\1", quoted) if quoted is not None else token
        pos = match.end()
    if params.get(b"name") != b"file" or b"filename" not in params:
        raise bad_multipart()
    try:
        return filename(params[b"filename"].decode("utf-8"))
    except UnicodeError:
        raise bad_multipart() from None


class Upload:
    def __init__(self, files: Files, path: tuple[str, ...], boundary: bytes):
        self.files = files
        self.path = path
        self.stack = ExitStack()
        self.entries: dict[str, str] = {}
        self.fd: int | None = None
        self.request_limit = MAX_FILES * files.limit + MAX_FRAMING
        self.bytes = 0
        self.received = 0
        self.complete = False
        self.parser = MultipartParser(boundary, {
            "on_part_begin": self.part_begin,
            "on_header_field": self.header_field,
            "on_header_value": self.header_value,
            "on_header_end": self.header_end,
            "on_headers_finished": self.headers_finished,
            "on_part_data": self.part_data,
            "on_part_end": self.part_end,
            "on_end": self.end,
        })

    def start(self, length: int) -> None:
        if length > self.request_limit:
            raise FileError(413, "Upload limit exceeded")
        minimum_payload = max(0, length - MAX_FRAMING)
        with self.files.lock():
            fd = self.stack.enter_context(self.files.directory(self.path))
            self.target = fd
            ensure_space(fd, minimum_payload)
        self.stage = self.stack.enter_context(self.files.workspace("upload"))

    def close(self) -> None:
        try:
            self.close_part()
        finally:
            self.stack.close()

    def feed(self, chunk: bytes) -> None:
        self.received += len(chunk)
        if self.received > self.request_limit:
            raise FileError(413, "Upload limit exceeded")
        self.parser.write(chunk)
        if self.received - self.bytes > MAX_FRAMING:
            raise FileError(413, "Multipart framing is too large")

    def part_begin(self):
        if len(self.entries) >= MAX_FILES:
            raise FileError(413, "Too many files in one upload")
        self.part_bytes = 0
        self.header_size = 0
        self.field = bytearray()
        self.value = bytearray()
        self.headers: dict[bytes, bytes] = {}

    def header_chunk(self, buffer: bytearray, data: bytes, start: int, end: int):
        self.header_size += end - start
        if self.header_size > MAX_HEADERS:
            raise FileError(413, "Multipart headers are too large")
        buffer.extend(data[start:end])

    def header_field(self, data: bytes, start: int, end: int):
        self.header_chunk(self.field, data, start, end)

    def header_value(self, data: bytes, start: int, end: int):
        self.header_chunk(self.value, data, start, end)

    def header_end(self):
        self.header_size += 4  # colon, optional space and CRLF
        if self.header_size > MAX_HEADERS:
            raise FileError(413, "Multipart headers are too large")
        key = bytes(self.field).lower()
        if key in self.headers:
            raise bad_multipart()
        self.headers[key] = bytes(self.value).strip(b" \t")
        self.field.clear()
        self.value.clear()

    def headers_finished(self):
        name = part_name(self.headers.get(b"content-disposition", b""))
        path_parts("/".join(self.path + (name,)))
        if name in self.entries:
            raise FileError(409, "Duplicate file name in upload")
        with self.files.lock():
            self.files.require_new(self.target, name)
        temporary = f"part-{len(self.entries)}"
        ensure_space(self.stage, 0)
        self.fd = os.open(temporary, CREATE, 0o600, dir_fd=self.stage)
        self.entries[name] = temporary

    def part_data(self, data: bytes, start: int, end: int):
        size = end - start
        self.part_bytes += size
        if self.part_bytes > self.files.limit:
            raise FileError(413, "File upload limit exceeded")
        self.bytes += size
        write_chunk(self.fd, memoryview(data)[start:end])

    def close_part(self):
        if self.fd is not None:
            fd, self.fd = self.fd, None
            os.close(fd)

    def part_end(self):
        os.fsync(self.fd)
        self.close_part()

    def end(self):
        self.complete = True

    def publish(self) -> list:
        self.parser.finalize()
        if not self.complete or not self.entries or self.fd is not None:
            raise bad_multipart()
        with self.files.lock(write=True):
            try:
                # The destination may have been moved or deleted during streaming.
                with self.files.directory(self.path) as target:
                    if not os.path.samestat(os.fstat(target), os.fstat(self.target)):
                        raise FileError(409, "Destination directory changed during upload")
                    return self.publish_into(target)
            except (FileNotFoundError, NotADirectoryError):
                raise FileError(409, "Destination directory changed during upload") from None

    def publish_into(self, target: int) -> list:
        result = []
        for name, temporary in self.entries.items():
            self.files.require_new(target, name)
            result.append(metadata(self.path + (name,), self.files.info(self.stage, temporary)))
        published = []
        try:
            for name, temporary in self.entries.items():
                rename_new(self.stage, temporary, target, name)
                published.append((name, temporary))
        except BaseException:
            for name, temporary in reversed(published):
                rename_new(target, name, self.stage, temporary)
            raise
        return result
