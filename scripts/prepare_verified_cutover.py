#!/usr/bin/env python3
"""ONE safe cutover-preparation command: freeze-gated backup + empty-PG import.

Never stops a service, changes Nginx, switches bots, deletes the old database,
or enables gameplay. ALL legacy writers must already be stopped and verified
by systemd. Creates a new private snapshot and imports into a NEW EMPTY
PostgreSQL database, compares every record, then stamps an isolated world.

This command does NOT establish backward compatibility with prestol_api.app.
The final service cutover remains blocked until old API contracts and existing
request receipts have a proven functional migration.
"""
import argparse
import asyncio
import os
from pathlib import Path

os.environ.setdefault("BOT_TOKEN", "offline-migrate-only")
from scripts.make_quiescent_snapshot import (
    create_quiescent_snapshot, require_quiescent_services, _file_state
)
from scripts.sqlite_to_postgres_pilot import inspect_source, copy_snapshot, connect_readonly
from scripts.verify_postgres_copy import verify_copy
from scripts.stamp_verified_world import stamp_verified_world


def require_no_unverified_active_listings(snapshot: Path) -> int:
    """Refuse a cutover that would silently hide older, unescrowed sales.

    Legacy market rows can be archived byte-for-byte, but this release only
    exposes listings backed by real owned_items + market_escrow records.
    No automatic minting or escrow inference is possible from a listing alone.
    """
    with connect_readonly(snapshot) as db:
        present = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_items'"
        ).fetchone()
        if not present:
            return 0
        columns = {row["name"] for row in db.execute('PRAGMA table_info("market_items")')}
        if "is_active" not in columns:
            raise RuntimeError("Legacy market lacks is_active; reconcile market schema before cutover")
        active = db.execute(
            'SELECT COUNT(*) FROM "market_items" WHERE is_active IS NULL OR is_active != 0'
        ).fetchone()[0]
        if active:
            raise RuntimeError(
                f"BLOCKED: {active} active legacy market listings have no verified "
                "ownership/escrow. Settle or reconcile them against the old live "
                "service BEFORE taking the final frozen snapshot; never mint items "
                "from listing text."
            )
        return 0


async def prepare_verified_cutover(source: Path, target_url: str, backup_dir: Path,
                                   *, check_services=require_quiescent_services):
    # Check before even creating the backup directory; source paths are never
    # overwritten and destination must be new/empty.
    check_services()
    source_state = _file_state(source)
    snapshot = create_quiescent_snapshot(source, backup_dir)
    expected = inspect_source(snapshot)
    require_no_unverified_active_listings(snapshot)
    # The source must remain frozen until all old clients are switched OFF.
    check_services()
    await copy_snapshot(snapshot, target_url, expected)
    copied = await verify_copy(snapshot, target_url)
    if _file_state(source) != source_state:
        raise RuntimeError("Live SQLite changed after snapshot: do not stamp a stale world")
    if copied != expected:
        raise RuntimeError("Cutover verification count changed")
    world_id = await stamp_verified_world(snapshot, target_url)
    check_services()
    if _file_state(source) != source_state:
        raise RuntimeError("Live SQLite changed after stamp: do not deploy the new world")
    return snapshot, world_id, expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True,
                        help="Live SQLite path on VPS; MUST be quiescent")
    parser.add_argument("--backup-dir", type=Path,
                        default=Path("/root/prestol-backups"))
    args = parser.parse_args()
    target = os.environ.get("CUTOVER_DATABASE_URL", "")
    if not target.startswith("postgresql+asyncpg://"):
        raise SystemExit("Protected CUTOVER_DATABASE_URL must point at a NEW EMPTY PostgreSQL database")
    snapshot, world_id, counts = asyncio.run(prepare_verified_cutover(
        args.source, target, args.backup_dir
    ))
    print("OFFLINE CUTOVER PREPARED; no service was switched.")
    print("Snapshot:", snapshot)
    print("Imported legacy tables:", len(counts))
    print("Approved world UUID:", world_id)
    print("STOP: old API route and receipt compatibility still needs verification.")
    print("Do NOT start old SQLite writers while players can mutate PostgreSQL.")


if __name__ == "__main__":
    main()
