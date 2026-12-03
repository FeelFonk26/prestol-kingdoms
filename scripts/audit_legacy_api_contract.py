#!/usr/bin/env python3
"""Read-only audit of the legacy VPS prestol_api.app before disabling port 8098.

The old module is NOT in the GitHub feature branch. Never invent its routes or
SQLite receipt semantics. Parse source statically; DO NOT import/execute code,
load environment secrets, call endpoints, or mutate player data.

An audit is deliberately NOT a compatibility certification. It identifies
missing routes / old sidecar rows that must be handled by the new API.
"""
import argparse
import ast
import hashlib
import os
from pathlib import Path

os.environ.setdefault("BOT_TOKEN", "offline-contract-audit")
from scripts.sqlite_to_postgres_pilot import connect_readonly, _legacy_archive

LEGACY_MODULE = Path("/opt/prestol-kingdoms/prestol_api/app.py")
ROUTE_SUFFIXES = {"add_get": "GET", "add_post": "POST", "add_put": "PUT",
                  "add_delete": "DELETE", "add_patch": "PATCH",
                  "get": "GET", "post": "POST", "put": "PUT",
                  "delete": "DELETE", "patch": "PATCH"}


def discover_literal_routes(path: Path) -> set[tuple[str, str]]:
    """Find literal /api paths without ever running untrusted legacy code."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("Legacy API source is missing or a symlink")
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        method = ROUTE_SUFFIXES.get(node.func.attr)
        if not method:
            continue
        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            route = node.args[0].value
            if route.startswith("/api/"):
                found.add((method, route))
    return found


def audit_legacy_api(legacy_app: Path, new_auth_api: Path, sqlite_backup: Path) -> dict:
    old_routes = discover_literal_routes(legacy_app)
    new_routes = discover_literal_routes(new_auth_api)
    # The generic health route is served in main.py, not auth_api.py.
    new_routes.add(("GET", "/api/health"))
    if not old_routes:
        raise ValueError("No static API routes found; dynamic routing needs manual review")
    with connect_readonly(sqlite_backup) as sqlite:
        existing = sqlite.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='prestol_api_actions'"
        ).fetchone()
        sidecar = _legacy_archive(sqlite, "prestol_api_actions") if existing else None
    missing = old_routes - new_routes
    return {
        "legacy_api_sha256": hashlib.sha256(legacy_app.read_bytes()).hexdigest(),
        "legacy_routes": sorted(old_routes),
        "new_routes": sorted(new_routes),
        "missing_legacy_routes": sorted(missing),
        "legacy_receipt_rows": sidecar["row_count"] if sidecar else 0,
        "legacy_receipt_sha256": sidecar["sha256"] if sidecar else None,
        # A matching route path alone does NOT imply a matching game contract.
        "safe_to_cutover": False,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--legacy-app", type=Path, default=LEGACY_MODULE)
    cli.add_argument("--new-auth", type=Path, default=Path("services/auth_api.py"))
    cli.add_argument("--snapshot", required=True, type=Path)
    args = cli.parse_args()
    result = audit_legacy_api(args.legacy_app, args.new_auth, args.snapshot)
    print("LEGACY ROUTE INVENTORY (READ ONLY)")
    print("Old source SHA256:", result["legacy_api_sha256"])
    print("Old routes:")
    for method, route in result["legacy_routes"]:
        print(" ", method, route)
    print("Routes missing in the new API:")
    for method, route in result["missing_legacy_routes"]:
        print(" ", method, route)
    print("Archived legacy action receipts:", result["legacy_receipt_rows"])
    print("Legacy receipts SHA256:", result["legacy_receipt_sha256"] or "absent")
    print("NOT A CUTOVER CERTIFICATE. Verify semantics, auth and idempotency separately.")
    if result["missing_legacy_routes"] or result["legacy_receipt_rows"]:
        raise SystemExit("BLOCKED: real legacy API reconciliation required before cutover")


if __name__ == "__main__":
    main()
