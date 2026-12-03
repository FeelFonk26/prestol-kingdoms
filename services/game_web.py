"""Serve the authenticated Mini App and its assets from the API origin.
Do not expose the legacy client that writes directly to a public database.
"""
from pathlib import Path
from aiohttp import web

WEB_ROOT = Path(__file__).resolve().parent.parent / "webapp"


async def shared_game(request):
    response = web.FileResponse(WEB_ROOT / "shared-game.html")
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def register_game_routes(app):
    required = ("shared-game.html", "shared-game.js", "platform-auth.js", "style.css")
    missing = [name for name in required if not (WEB_ROOT / name).is_file()]
    if missing:
        raise RuntimeError("Mini App static files missing: " + ", ".join(missing))
    app.router.add_get("/game", shared_game)
    for name in required[1:]:
        app.router.add_get("/" + name, _file_handler(name))
    app.router.add_static("/assets/", WEB_ROOT / "assets", show_index=False, follow_symlinks=False)
    app.router.add_static("/components/", WEB_ROOT / "components", show_index=False, follow_symlinks=False)


def _file_handler(filename):
    async def serve(request):
        response = web.FileResponse(WEB_ROOT / filename)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response
    return serve
