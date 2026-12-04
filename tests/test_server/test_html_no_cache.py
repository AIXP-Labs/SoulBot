"""Cache policy for the Dev UI, API JSON, and hashed assets."""
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient

from soulbot.server.middleware import SecurityHeadersMiddleware


def _page(_request):
    return HTMLResponse("<!doctype html><html><head><script src=\"/dev-ui/assets/index-abc.js\"></script></head></html>")


def _api(_request):
    return JSONResponse({"ok": True})


def _problem(_request):
    return Response(
        '{"detail":"not found"}',
        status_code=404,
        media_type="application/problem+json",
        headers={"Cache-Control": "public, max-age=60"},
    )


def _asset(_request):
    return PlainTextResponse(
        "console.log(1)",
        media_type="text/javascript",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


def _explicit(_request):
    return HTMLResponse("<html></html>", headers={"Cache-Control": "max-age=60"})


def test_cache_policy_for_index_json_and_hashed_assets():
    app = Starlette(routes=[
        Route("/", _page),
        Route("/api", _api),
        Route("/api/problem", _problem),
        Route("/asset.js", _asset),
        Route("/explicit", _explicit),
    ])
    app.add_middleware(SecurityHeadersMiddleware)
    client = TestClient(app)
    page = client.get("/")
    assert page.headers["cache-control"] == "no-cache"
    assert page.headers["x-content-type-options"] == "nosniff"   # the hardening headers still apply
    assert client.get("/api").headers.get_list("cache-control") == ["no-store"]
    assert client.get("/api/problem").headers.get_list("cache-control") == ["no-store"]
    assert client.get("/asset.js").headers["cache-control"] == "public, max-age=31536000, immutable"
    assert client.get("/explicit").headers["cache-control"] == "max-age=60"   # an explicit policy is kept
