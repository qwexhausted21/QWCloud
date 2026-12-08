import hashlib
import os
import secrets
import sqlite3
import stat
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

MAX_USERNAME = 128
MAX_PASSWORD = 1024
KDF_ITERATIONS = 600_000
SESSION_SECONDS = 12 * 60 * 60
PROJECT_ROOT = Path(__file__).resolve().parents[1]


class ConfigurationError(RuntimeError):
    """A startup error whose message is safe to log."""


def _private_mkdir(path: Path) -> None:
    if not path.parent.exists():
        _private_mkdir(path.parent)
    path.mkdir(mode=0o700, exist_ok=True)


def _derive(password: bytes, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password, salt, iterations)


def _credentials() -> tuple[str, bytes]:
    username = os.environ.get("QWC_OWNER_USERNAME", "")
    password = os.environ.get("QWC_OWNER_PASSWORD", "")
    if not username.strip() or not password.strip():
        raise ConfigurationError("Set QWC_OWNER_USERNAME and QWC_OWNER_PASSWORD to initialize the owner")
    if len(username) > MAX_USERNAME or len(password) > MAX_PASSWORD:
        raise ConfigurationError("Owner credentials exceed the allowed length")
    try:
        username.encode()
        return username, password.encode()
    except UnicodeError:
        raise ConfigurationError("Owner credentials must be valid UTF-8") from None


@dataclass(frozen=True)
class Store:
    db_path: Path
    storage_dir: Path

    @classmethod
    def from_env(cls) -> "Store":
        home = Path.home() / ".local" / "share" / "qwcloud"
        db = Path(os.environ.get("QWC_DB_PATH") or home / "metadata.sqlite3").expanduser().resolve()
        storage = Path(os.environ.get("QWC_STORAGE_DIR") or home / "storage").expanduser().resolve()
        if (db.is_relative_to(PROJECT_ROOT) or storage.is_relative_to(PROJECT_ROOT)
                or PROJECT_ROOT.is_relative_to(storage)):
            raise ConfigurationError("Runtime paths must be outside the project checkout; storage must not contain it")
        if db.is_relative_to(storage):
            raise ConfigurationError("The database must be outside the file storage directory")
        return cls(db, storage)

    @contextmanager
    def _connect(self):
        # Do not silently recreate the database if it disappears after startup.
        with closing(sqlite3.connect(f"{self.db_path.as_uri()}?mode=rw", uri=True)) as db, db:
            yield db

    def initialize(self) -> None:
        _private_mkdir(self.db_path.parent)
        _private_mkdir(self.storage_dir)
        try:
            fd = os.open(self.db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            info = self.db_path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ConfigurationError("The database must be a private regular file owned by the service user")
        else:
            os.close(fd)

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS owner (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    username TEXT NOT NULL,
                    salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    iterations INTEGER NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash BLOB PRIMARY KEY NOT NULL,
                    expires_at INTEGER NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at)")
            if db.execute("SELECT id FROM owner WHERE id = 1").fetchone() is None:
                username, password = _credentials()
                salt = secrets.token_bytes(32)
                db.execute(
                    "INSERT INTO owner (id, username, salt, password_hash, iterations) VALUES (1, ?, ?, ?, ?)",
                    (username, salt, _derive(password, salt, KDF_ITERATIONS), KDF_ITERATIONS),
                )

    def authenticate(self, username: bytes, password: bytes) -> bool:
        with self._connect() as db:
            owner = db.execute(
                "SELECT username, salt, password_hash, iterations FROM owner WHERE id = 1"
            ).fetchone()
        if owner is None:
            raise sqlite3.DatabaseError("Owner missing")
        stored_name, salt, stored_hash, iterations = owner
        # Perform the same KDF even for an incorrect username.
        password_ok = secrets.compare_digest(_derive(password, salt, iterations), stored_hash)
        return secrets.compare_digest(username, stored_name.encode()) and password_ok

    def create_session(self, now: int) -> str:
        token = secrets.token_urlsafe(32)
        with self._connect() as db:
            db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            db.execute(
                "INSERT INTO sessions (token_hash, expires_at) VALUES (?, ?)",
                (_token_hash(token), now + SESSION_SECONDS),
            )
        return token

    def has_session(self, token: str, now: int) -> bool:
        with self._connect() as db:
            return db.execute(
                "SELECT 1 FROM sessions WHERE token_hash = ? AND expires_at > ?",
                (_token_hash(token), now),
            ).fetchone() is not None

    def revoke_session(self, token: str, now: int) -> bool:
        with self._connect() as db:
            return db.execute(
                "DELETE FROM sessions WHERE token_hash = ? AND expires_at > ?",
                (_token_hash(token), now),
            ).rowcount == 1


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()
