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


def _route_inventory(path: Path) -> tuple[set[tuple[str, str]], list[int]]:
    """Collect static routes and line numbers needing a manual route audit.

    Parsing never imports the legacy module. Dynamic paths or methods cannot
    be certified by a static scanner and must not silently disappear.
    """
    if path.is_symlink() or not path.is_file():
        raise ValueError("Legacy API source is missing or a symlink")
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = set()
    unresolved = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        name = node.func.attr
        if name in ROUTE_SUFFIXES:
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                path_arg = node.args[0].value
                if path_arg.startswith("/api/"):
                    found.add((ROUTE_SUFFIXES[name], path_arg))
            elif name.startswith("add_") or (
                isinstance(node.func.value, ast.Name) and
                node.func.value.id in ("app", "router", "routes", "web")
            ):
                unresolved.add(node.lineno)
        elif name in ("add_route", "route"):
            if (len(node.args) >= 2 and
                    all(isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                        for arg in node.args[:2])):
                method, path_arg = node.args[0].value.upper(), node.args[1].value
                if path_arg.startswith("/api/"):
                    if method in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
                        found.add((method, path_arg))
                    else:
                        unresolved.add(node.lineno)
            else:
                unresolved.add(node.lineno)
        elif name == "add_view":
            # Class-based views may implement multiple methods.
            unresolved.add(node.lineno)
    return found, sorted(unresolved)


def discover_literal_routes(path: Path) -> set[tuple[str, str]]:
    """Return only explicit HTTP method/path pairs; use audit for warnings."""
    return _route_inventory(path)[0]

def audit_legacy_api(legacy_app: Path, new_auth_api: Path, sqlite_backup: Path) -> dict:
    old_routes, unresolved = _route_inventory(legacy_app)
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
        "legacy_unresolved_route_lines": unresolved,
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
    print("Unresolved legacy route registrations (source lines):",
          result["legacy_unresolved_route_lines"])
    print("Archived legacy action receipts:", result["legacy_receipt_rows"])
    print("Legacy receipts SHA256:", result["legacy_receipt_sha256"] or "absent")
    print("NOT A CUTOVER CERTIFICATE. Verify semantics, auth and idempotency separately.")
    if result["missing_legacy_routes"] or result["legacy_receipt_rows"]:
        raise SystemExit("BLOCKED: real legacy API reconciliation required before cutover")


if __name__ == "__main__":
    main()
