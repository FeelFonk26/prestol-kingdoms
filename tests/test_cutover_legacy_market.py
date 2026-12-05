"""Cutover must never hide active SQLite sales lacking verifiable escrow."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts.prepare_verified_cutover import require_no_unverified_active_listings


class CutoverLegacyMarketTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "snapshot.sqlite"
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE users (telegram_id INTEGER PRIMARY KEY)")

    def tearDown(self):
        self.temp.cleanup()

    def test_missing_market_is_not_a_blocker(self):
        self.assertEqual(require_no_unverified_active_listings(self.path), 0)

    def test_only_closed_legacy_listings_are_allowed(self):
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE market_items (id INTEGER PRIMARY KEY, is_active BOOLEAN)")
            db.execute("INSERT INTO market_items VALUES (1, 0)")
        self.assertEqual(require_no_unverified_active_listings(self.path), 0)

    def test_active_legacy_listing_blocks_cutover_without_changing_sqlite(self):
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE market_items (id INTEGER PRIMARY KEY, is_active BOOLEAN)")
            db.execute("INSERT INTO market_items VALUES (1, 1)")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "active legacy market listings"):
            require_no_unverified_active_listings(self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_unknown_or_nonstandard_active_values_block_cutover(self):
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE market_items (id INTEGER PRIMARY KEY, is_active INTEGER)")
            db.execute("INSERT INTO market_items VALUES (1, NULL)")
            db.execute("INSERT INTO market_items VALUES (2, -1)")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "active legacy market listings"):
            require_no_unverified_active_listings(self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_unknown_active_column_blocks_cutover(self):
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE market_items (id INTEGER PRIMARY KEY, status TEXT)")
        with self.assertRaisesRegex(RuntimeError, "lacks is_active"):
            require_no_unverified_active_listings(self.path)
