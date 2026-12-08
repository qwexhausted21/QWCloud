"""Проверки жизненного цикла приложения, без сети и реальных данных."""

import os
from contextlib import closing
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
START = """
import asyncio
from backend.main import app

async def start():
    async with app.router.lifespan_context(app):
        pass

asyncio.run(start())
"""


class BootstrapTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "db" / "test.sqlite3"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("QWC_")}
        self.env.update(QWC_DB_PATH=str(self.db), QWC_STORAGE_DIR=tmp.name + "/files")
        self.owner = dict(QWC_OWNER_USERNAME="local-test", QWC_OWNER_PASSWORD=secrets.token_urlsafe(32))

    def start(self, **settings):
        return subprocess.run(
            [sys.executable, "-c", START], cwd=ROOT, env=self.env | settings,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15,
        )

    def test_owner_required_only_for_first_start(self):
        self.assertNotEqual(self.start().returncode, 0)
        first = self.start(**self.owner)
        self.assertNotIn(self.owner["QWC_OWNER_PASSWORD"], first.stdout)
        self.assertEqual(first.returncode, 0)
        self.assertEqual(self.start().returncode, 0)
        with closing(sqlite3.connect(f"{self.db.as_uri()}?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))

    def test_rejects_storage_in_source_tree(self):
        attempt = self.start(**self.owner, QWC_STORAGE_DIR=str(ROOT))
        self.assertNotEqual(attempt.returncode, 0)
        self.assertNotIn(self.owner["QWC_OWNER_PASSWORD"], attempt.stdout)
