#!/usr/bin/env python3
"""Create a fresh, protected SQLite backup while BOTH legacy writers are STOPPED.

Never deploy from the 03.12 pilot snapshot: it omits subsequent game progress.
This is a preparation stage, not a one-click production cutover. An operator
must pause all legacy SQLite writers, confirm no other processes use the DB,
and only then run the CLI. Snapshot is atomic, verified and never overwritten.
"""
import argparse
import hashlib
import os
import secrets
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("BOT_TOKEN", "offline-snapshot-only")
from scripts.sqlite_to_postgres_pilot import inspect_source, connect_readonly


LEGACY_WRITERS = ("prestol.service", "prestol-api.service")


def require_quiescent_services():
    """Fail closed on unknown, running, or transitional systemd units."""
    if os.geteuid() != 0:
        raise RuntimeError("Only root can approve an offline production snapshot")
    for service in LEGACY_WRITERS:
        known = subprocess.run(
            ["systemctl", "show", service, "--property=LoadState", "--value"],
            capture_output=True, text=True, check=True
        ).stdout.strip()
        if known != "loaded":
            raise RuntimeError("Cannot validate legacy service state: " + service)
        status = subprocess.run(
            ["systemctl", "is-active", service],
            capture_output=True, text=True, check=False
        ).stdout.strip()
        if status != "inactive":
            raise RuntimeError("Legacy writer must be stopped: " + service)


def _file_state(path: Path):
    """Detect source or WAL writes during the backup, excluding -shm reader changes."""
    result = []
    for name in (path, Path(str(path) + "-wal")):
        if name.exists():
            info = name.stat()
            result.append((str(name), info.st_size, info.st_mtime_ns, info.st_ino))
        else:
            result.append((str(name), None, None, None))
    return tuple(result)


def create_quiescent_snapshot(source: Path, outdir: Path) -> Path:
    """Snapshot only: does NOT stop services, touch live source or deploy code.

    Caller MUST first run require_quiescent_services() in the live CLI.
    The source data_version and live file/WAL metadata are checked pre/post.
    """
    source = source.absolute()
    outdir = outdir.absolute()
    if source.is_symlink() or not source.is_file() or outdir.is_symlink():
        raise ValueError("Source or destination is missing or unsafe")
    if source.resolve().parent == outdir.resolve():
        raise ValueError("Backups must live outside the live SQLite directory")
    outdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if outdir.stat().st_mode & 0o077:
        raise PermissionError("Backup directory must be owner-only (0700)")
    original_counts = inspect_source(source)
    before = _file_state(source)
    label = datetime.now(timezone.utc).strftime("prestol-cutover-%Y%m%dT%H%M%SZ-")
    final_path = outdir / (label + secrets.token_hex(4) + ".sqlite")
    fd, tmp_name = tempfile.mkstemp(prefix=".cutover-pending-", dir=str(outdir))
    os.fchmod(fd, 0o600)
    os.close(fd)
    temp = Path(tmp_name)
    try:
        with connect_readonly(source) as origin:
            version_before = origin.execute("PRAGMA data_version").fetchone()[0]
            with sqlite3.connect(temp) as destination:
                origin.backup(destination)
            version_after = origin.execute("PRAGMA data_version").fetchone()[0]
            if version_after != version_before:
                raise RuntimeError("Source changed during backup: discard snapshot")
        if _file_state(source) != before:
            raise RuntimeError("Live SQLite changed while copying: discard snapshot")
        copied_counts = inspect_source(temp)
        if copied_counts != original_counts:
            raise RuntimeError("Snapshot differs from source: discard snapshot")
        with open(temp, "rb") as file:
            os.fsync(file.fileno())
        if final_path.exists():
            raise FileExistsError("Backup filename collision: refusing overwrite")
        temp.rename(final_path)
        os.chmod(final_path, 0o600)
        return final_path
    finally:
        if temp.exists():
            temp.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path,
                        help="Current LIVE SQLite database path; its writers must be stopped")
    parser.add_argument("--outdir", type=Path, default=Path("/root/prestol-backups"))
    args = parser.parse_args()
    require_quiescent_services()
    snapshot = create_quiescent_snapshot(args.source, args.outdir)
    digest = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    print("New protected snapshot:", snapshot)
    print("SHA256:", digest)
    print("All known records and archived API rows validated; services remain stopped.")
    print("Do not restart the legacy writers before finishing or aborting cutover.")


if __name__ == "__main__":
    main()
