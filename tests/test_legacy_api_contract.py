"""The real legacy prestol_api.app is VPS-only; detect missing contracts."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts.audit_legacy_api_contract import audit_legacy_api, discover_literal_routes


class LegacyContractAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.legacy = root / "app.py"
        self.new = root / "auth_api.py"
        self.db = root / "snapshot.sqlite"
        self.legacy.write_text(
            'def mount(app):\n'
            '    app.router.add_get("/api/health", health)\n'
            '    app.router.add_post("/api/legacy/action", action)\n',
            encoding="utf-8")
        self.new.write_text('def mount(app):\n    app.router.add_post("/api/auth/status", status)\n')
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE prestol_api_actions (request_key TEXT PRIMARY KEY, payload BLOB)")
            db.execute("INSERT INTO prestol_api_actions VALUES (?, ?)",
                       ("legacy-1", b"\x00\xffrecord"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_inventory_detects_old_routes_and_receipts_without_mutating_source(self):
        before = self.db.read_bytes()
        report = audit_legacy_api(self.legacy, self.new, self.db)
        self.assertIn(("POST", "/api/legacy/action"), report["missing_legacy_routes"])
        self.assertNotIn(("GET", "/api/health"), report["missing_legacy_routes"])
        self.assertEqual(report["legacy_receipt_rows"], 1)
        self.assertEqual(len(report["legacy_receipt_sha256"]), 64)
        self.assertFalse(report["safe_to_cutover"])
        self.assertEqual(self.db.read_bytes(), before)

    def test_missing_or_dynamic_source_fail_closed(self):
        self.legacy.write_text('def mount(app):\n    app.router.add_post(get_path(), handler)\n')
        with self.assertRaisesRegex(ValueError, "No static API routes"):
            audit_legacy_api(self.legacy, self.new, self.db)
        with self.assertRaisesRegex(ValueError, "missing"):
            discover_literal_routes(self.legacy.parent / "does-not-exist.py")

    def test_generic_route_and_unresolved_dynamic_registration_reported(self):
        self.legacy.write_text(
            'def mount(app):\\n'
            '    app.router.add_route("PATCH", "/api/player/custom", patch_handler)\\n'
            '    app.router.add_get(dynamic_path(), get_handler)\\n'
            '    app.router.add_view("/api/admin", AdminView)\\n',
            encoding="utf-8")
        report = audit_legacy_api(self.legacy, self.new, self.db)
        self.assertIn(("PATCH", "/api/player/custom"), report["legacy_routes"])
        self.assertIn(("PATCH", "/api/player/custom"), report["missing_legacy_routes"])
        self.assertEqual(len(report["legacy_unresolved_route_lines"]), 2)
        self.assertFalse(report["safe_to_cutover"])

    def test_plain_source_is_only_parsed_not_imported(self):
        marker = self.legacy.parent / "must-not-exist"
        self.legacy.write_text(
            f'open({str(marker)!r}, "w").write("unsafe")\n'
            'app.router.add_get("/api/health", health)\n',
            encoding="utf-8")
        report = audit_legacy_api(self.legacy, self.new, self.db)
        self.assertIn(("GET", "/api/health"), report["legacy_routes"])
        self.assertFalse(marker.exists())
