"""Migration safety: preserve known legacy data and refuse unknown schemas."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import sqlite3
import tempfile
import base64
import json
import hashlib
import unittest
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, insert, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from core.database import Base
from database.models import army, base, battle, group, market, platform_identity, user
from scripts.sqlite_to_postgres_pilot import inspect_source, connect_readonly, copy_snapshot, archive_table
from scripts.verify_postgres_copy import verify_copy
from scripts.stamp_verified_world import stamp_verified_world, file_sha256
from scripts.make_quiescent_snapshot import create_quiescent_snapshot, require_quiescent_services
from scripts.audit_shared_world import verify_both_connections
from scripts.prepare_verified_cutover import prepare_verified_cutover
def world_env(db_url, *, world, role):
    return {
        "DATABASE_URL": db_url,
        "ENABLE_PLATFORM_AUTH": "true",
        "ENVIRONMENT": "production",
        "EXPECTED_WORLD_ID": world,
        "BOT_ONLY": "true" if role == "bot" else "false",
        "API_ONLY": "false" if role == "bot" else "true",
        "PORT": "0" if role == "bot" else "8099",
        "API_BIND_HOST": "127.0.0.1",
    }

from services.deployment_checks import validate_world_connection, validate_world_schema
from database.models.platform_identity import SharedWorldBinding
from sqlalchemy.ext.asyncio import async_sessionmaker


class SQLitePilotFixture:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "legacy_snapshot.db"
        engine = create_engine("sqlite:///" + str(self.path))
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(insert(user.User).values(telegram_id=40123, full_name="Тестовый король",
                gold_coins=9999, diamonds=17, membership_tier="FREE"))
            conn.execute(insert(army.UserArmy).values(user_id=40123, infantry_count=13,
                archer_count=4, siege_count=2, barracks_level=3))
            conn.execute(insert(base.UserBase).values(user_id=40123, hq_level=5,
                wall_level=2, wall_hp=430, max_wall_hp=500,
                last_collected_at=datetime(2026, 12, 3, 10, 0, 0)))
            conn.execute(insert(market.MarketItem).values(id=12, seller_id=40123,
                item_name="Щит", item_type="SHIELD", quantity=2, price=500))
            conn.execute(insert(battle.BattleLog).values(id=19, attacker_id=40123,
                defender_id=40123, winner_id=40123, summary="История боёв",
                created_at=datetime(2026, 12, 3, 10, 0, 0)))
            conn.execute(insert(group.GroupSettings).values(chat_id=-100500,
                title="Тестовый союз"))
        engine.dispose()
        # The live VPS contains a sidecar table from the old prestol-api.
        # Preserve its schema, index, data and BLOB exactly; do not execute it.
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                "CREATE TABLE prestol_api_actions ("
                "request_key TEXT PRIMARY KEY, payload BLOB, result REAL, updated_at TEXT)"
            )
            conn.execute(
                "CREATE INDEX old_api_idx ON prestol_api_actions (updated_at)"
            )
            conn.execute(
                "INSERT INTO prestol_api_actions VALUES (?, ?, ?, ?)",
                ("test-receipt", b"\x00\xff\x11record", 1.25, "2026-12-03T10:00:00"),
            )

    def tearDown(self):
        self.temp.cleanup()


class MigrationSafetyTests(SQLitePilotFixture, unittest.TestCase):
    def test_existing_records_and_balances_reported_without_changes(self):
        before = self.path.read_bytes()
        count = inspect_source(self.path)
        self.assertEqual(count["users"], 1)
        self.assertEqual(count["user_armies"], 1)
        self.assertEqual(count["user_bases"], 1)
        self.assertEqual(count["market_items"], 1)
        self.assertEqual(count["battle_logs"], 1)
        self.assertEqual(count["group_settings"], 1)
        self.assertEqual(count["prestol_api_actions"], 1)
        self.assertEqual(before, self.path.read_bytes())


    def test_quiescent_backup_copies_every_game_row_and_legacy_api_archive(self):
        import os
        protected = Path(self.temp.name) / "protected-backups"
        original = self.path.read_bytes()
        snapshot = create_quiescent_snapshot(self.path, protected)
        self.assertNotEqual(snapshot, self.path)
        self.assertEqual(inspect_source(snapshot), inspect_source(self.path))
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(snapshot.stat().st_mode & 0o077, 0)
        self.assertEqual(protected.stat().st_mode & 0o077, 0)

    def test_quiescent_backup_rejects_group_readable_directory(self):
        out = Path(self.temp.name) / "unsafe"
        out.mkdir(mode=0o755)
        out.chmod(0o755)
        with self.assertRaisesRegex(PermissionError, "owner-only"):
            create_quiescent_snapshot(self.path, out)

    def test_quiescent_services_gate_requires_both_stopped(self):
        from unittest.mock import patch, MagicMock
        def result(text):
            return MagicMock(stdout=text)
        with patch("scripts.make_quiescent_snapshot.os.geteuid", return_value=0), \
             patch("scripts.make_quiescent_snapshot.subprocess.run") as command:
            command.side_effect = [
                result("loaded"), result("inactive"),
                result("loaded"), result("active"),
            ]
            with self.assertRaisesRegex(RuntimeError, "prestol-api.service"):
                require_quiescent_services()
            self.assertEqual(command.call_count, 4)
        with patch("scripts.make_quiescent_snapshot.os.geteuid", return_value=99):
            with self.assertRaisesRegex(RuntimeError, "root"):
                require_quiescent_services()

    def test_unrecognized_tables_stop_copy_before_any_writes(self):
        with sqlite3.connect(self.path) as conn:
            conn.execute('CREATE TABLE private_game_progress (key TEXT)')
        with self.assertRaisesRegex(ValueError, "Unknown source tables"):
            inspect_source(self.path)

    def test_extra_columns_stop_copy_instead_of_silently_discarding(self):
        with sqlite3.connect(self.path) as conn:
            conn.execute('ALTER TABLE users ADD COLUMN future_xp INTEGER')
        with self.assertRaisesRegex(ValueError, "Unknown columns"):
            inspect_source(self.path)

    def test_broken_army_reference_detected(self):
        with sqlite3.connect(self.path) as conn:
            conn.execute('INSERT INTO user_armies (user_id, infantry_count, archer_count, siege_count, barracks_level) VALUES (4321, 10, 5, 0, 1)')
        with self.assertRaisesRegex(ValueError, "Broken foreign keys"):
            inspect_source(self.path)


@unittest.skipUnless(os.getenv("TEST_POSTGRES_URL"), "PostgreSQL CI service needed")
class MigrationPostgresTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        SQLitePilotFixture.setUp(self)
        self.admin_url = make_url(os.environ["TEST_POSTGRES_URL"])
        self.dbname = "prestol_copy_" + uuid4().hex[:12]
        self.target_url = self.admin_url.set(database=self.dbname).render_as_string(hide_password=False)
        self.admin = create_async_engine(self.admin_url, isolation_level="AUTOCOMMIT")
        async with self.admin.connect() as conn:
            await conn.execute(text('CREATE DATABASE "' + self.dbname + '"'))

    async def asyncTearDown(self):
        async with self.admin.connect() as conn:
            await conn.execute(text('DROP DATABASE "' + self.dbname + '" WITH (FORCE)'))
        await self.admin.dispose()
        SQLitePilotFixture.tearDown(self)



    async def test_one_step_offline_cutover_preserves_source_and_stamps_target(self):
        # The new market does not honor unbacked legacy sales. A successful
        # cutover is only safe after all such old listings have been closed.
        with sqlite3.connect(self.path) as legacy:
            legacy.execute("UPDATE market_items SET is_active = 0")
        original = self.path.read_bytes()
        backups = Path(self.temp.name) / "private-copies"
        count = 0
        def stopped():
            nonlocal count
            count += 1
        snapshot, world, reports = await prepare_verified_cutover(
            self.path, self.target_url, backups, check_services=stopped
        )
        self.assertEqual(count, 3)
        self.assertEqual(inspect_source(snapshot), reports)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(snapshot.stat().st_mode & 0o077, 0)
        self.assertEqual(await verify_copy(snapshot, self.target_url), reports)
        engine = create_async_engine(self.target_url)
        try:
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            self.assertEqual(await validate_world_connection(sessions, world), world)
            await validate_world_schema(sessions)
        finally:
            await engine.dispose()

    async def test_one_step_offline_cutover_refuses_running_old_writer(self):
        backups = Path(self.temp.name) / "no-writing"
        def running():
            raise RuntimeError("legacy writer is still active")
        with self.assertRaisesRegex(RuntimeError, "still active"):
            await prepare_verified_cutover(
                self.path, self.target_url, backups, check_services=running
            )
        self.assertFalse(backups.exists())

    async def test_cutover_verifier_detects_balance_corruption_with_identical_counts(self):
        counts = inspect_source(self.path)
        await copy_snapshot(self.path, self.target_url, counts)
        exact = await verify_copy(self.path, self.target_url)
        self.assertEqual(exact, counts)
        pg = create_async_engine(self.target_url)
        try:
            async with pg.begin() as con:
                await con.execute(text("UPDATE users SET gold_coins=1 WHERE telegram_id=40123"))
        finally:
            await pg.dispose()
        with self.assertRaisesRegex(ValueError, "Data mismatch in users"):
            await verify_copy(self.path, self.target_url)

    async def test_cutover_verifier_detects_lost_api_receipts(self):
        counts = inspect_source(self.path)
        await copy_snapshot(self.path, self.target_url, counts)
        pg = create_async_engine(self.target_url)
        try:
            async with pg.begin() as con:
                await con.execute(text("DELETE FROM pilot_legacy_sqlite_archive"))
        finally:
            await pg.dispose()
        with self.assertRaisesRegex(ValueError, "Archived legacy API data differs"):
            await verify_copy(self.path, self.target_url)

    async def test_cutover_verifier_refuses_extra_legacy_rows(self):
        counts = inspect_source(self.path)
        await copy_snapshot(self.path, self.target_url, counts)
        pg = create_async_engine(self.target_url)
        try:
            async with pg.begin() as con:
                await con.execute(text("INSERT INTO group_settings (chat_id, title, is_active, drops_enabled, total_messages, created_at) VALUES (-888, 'unverified', true, true, 1, '2026-12-03 10:00:00')"))
        finally:
            await pg.dispose()
        with self.assertRaisesRegex(ValueError, "Record count mismatch in group_settings"):
            await verify_copy(self.path, self.target_url)


    async def test_world_stamp_only_after_full_verification_and_guards_both_services(self):
        counts = inspect_source(self.path)
        await copy_snapshot(self.path, self.target_url, counts)
        world_id = await stamp_verified_world(self.path, self.target_url)
        from uuid import UUID
        self.assertEqual(str(UUID(world_id)), world_id)
        engine = create_async_engine(self.target_url)
        try:
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            self.assertEqual(await validate_world_connection(sessions, world_id), world_id)
            await validate_world_schema(sessions)
            bot = world_env(self.target_url, world=world_id, role="bot")
            api = world_env(self.target_url, world=world_id, role="api")
            self.assertEqual(await verify_both_connections(bot, api), world_id)

            with self.assertRaisesRegex(RuntimeError, "does NOT match"):
                await validate_world_connection(sessions, str(uuid4()))
            async with engine.connect() as con:
                stamp = (await con.execute(select(SharedWorldBinding.__table__))).mappings().one()
                self.assertEqual(stamp["source_snapshot_sha256"], file_sha256(self.path))
        finally:
            await engine.dispose()
        with self.assertRaisesRegex(ValueError, "World already stamped"):
            await stamp_verified_world(self.path, self.target_url)

    async def test_incomplete_migrated_schema_blocks_world_start(self):
        counts = inspect_source(self.path)
        await copy_snapshot(self.path, self.target_url, counts)
        world_id = await stamp_verified_world(self.path, self.target_url)
        engine = create_async_engine(self.target_url)
        try:
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            self.assertEqual(await validate_world_connection(sessions, world_id), world_id)
            async with engine.begin() as connection:
                await connection.execute(text("DROP TABLE platform_registration_drafts"))
            with self.assertRaisesRegex(RuntimeError, "missing migrated tables"):
                await validate_world_schema(sessions)
        finally:
            await engine.dispose()

    async def test_reverifying_stamped_world_rejects_tampered_backup_fingerprint(self):
        counts = inspect_source(self.path)
        await copy_snapshot(self.path, self.target_url, counts)
        await stamp_verified_world(self.path, self.target_url)
        self.assertEqual(await verify_copy(self.path, self.target_url), counts)
        engine = create_async_engine(self.target_url)
        try:
            async with engine.begin() as con:
                await con.execute(text(
                    "UPDATE platform_world_binding SET source_snapshot_sha256='tampered'"))
        finally:
            await engine.dispose()
        with self.assertRaisesRegex(ValueError, "World binding does not match"):
            await verify_copy(self.path, self.target_url)

    async def test_world_stamp_never_stamps_tampered_copy(self):
        counts = inspect_source(self.path)
        await copy_snapshot(self.path, self.target_url, counts)
        engine = create_async_engine(self.target_url)
        try:
            async with engine.begin() as con:
                await con.execute(text("UPDATE users SET gold_coins=200 WHERE telegram_id=40123"))
            with self.assertRaisesRegex(ValueError, "Data mismatch"):
                await stamp_verified_world(self.path, self.target_url)
            async with engine.connect() as con:
                count = (await con.execute(
                    text("SELECT COUNT(*) FROM platform_world_binding")
                )).scalar_one()
                self.assertEqual(count, 0)
        finally:
            await engine.dispose()

    async def test_real_postgres_copy_and_refuse_overwrite(self):
        counts = inspect_source(self.path)
        result = await copy_snapshot(self.path, self.target_url, counts)
        self.assertEqual(result, counts)
        engine = create_async_engine(self.target_url)
        try:
            async with engine.connect() as db:
                rows = (await db.execute(select(user.User.telegram_id,
                    user.User.full_name, user.User.gold_coins,
                    user.User.diamonds))).all()
                self.assertEqual(rows, [(40123, "Тестовый король", 9999, 17)])
                troops = (await db.execute(select(
                    army.UserArmy.infantry_count,
                    army.UserArmy.archer_count,
                    army.UserArmy.siege_count))).one()
                self.assertEqual(tuple(troops), (13, 4, 2))
                self.assertEqual((await db.execute(select(base.UserBase.hq_level))).scalar_one(), 5)
                self.assertEqual((await db.execute(select(market.MarketItem.id))).scalar_one(), 12)
                self.assertEqual((await db.execute(select(battle.BattleLog.id))).scalar_one(), 19)
                self.assertEqual((await db.execute(select(group.GroupSettings.chat_id))).scalar_one(), -100500)
                schema_s, rows_s, n, digest = (await db.execute(
                    select(archive_table.c.schema_json, archive_table.c.rows_json,
                           archive_table.c.row_count, archive_table.c.sha256)
                    .where(archive_table.c.table_name == "prestol_api_actions")
                )).one()
                self.assertEqual(n, 1)
                self.assertEqual(hashlib.sha256(rows_s.encode("utf-8")).hexdigest(), digest)
                rows = json.loads(rows_s)
                self.assertEqual(rows[0][0], ["text", "test-receipt"])
                self.assertEqual(
                    base64.b64decode(rows[0][1][1]), b"\x00\xff\x11record"
                )
                self.assertEqual(rows[0][2], ["real", "1.25"])
                ddl = json.loads(schema_s)
                self.assertTrue(any(o["name"] == "old_api_idx" for o in ddl["objects"]))

                self.assertEqual((await db.execute(text("SELECT nextval(pg_get_serial_sequence('market_items', 'id'))"))).scalar_one(), 13)
        finally:
            await engine.dispose()
        with self.assertRaisesRegex(ValueError, "Destination has existing rows"):
            await copy_snapshot(self.path, self.target_url, counts)
