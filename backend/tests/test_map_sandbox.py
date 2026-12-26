"""Web map pages come from plugins and imported packs: they must not share the panel's origin."""
import asyncio
import http.server
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import api, config, squaremap
from app.models import WebMapSettings


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "ensure_dirs", lambda: None)
    from app import main
    return TestClient(main.app)


def _serve(monkeypatch, tmp_path, provider, running=False, port=None):
    inst = SimpleNamespace(dir=tmp_path, running=running, cfg=SimpleNamespace(
        id="s1", type="paper", webmap=WebMapSettings(enabled=True, provider=provider, port=port)))
    monkeypatch.setattr(api, "manager", SimpleNamespace(instances={"s1": inst}), raising=False)
    return inst


def _assert_isolated(response):
    policy = response.headers["content-security-policy"].split()
    assert policy[0] == "sandbox" and "allow-scripts" in policy
    # Either of these would give the page the panel's session or let it replace the panel.
    assert not {"allow-same-origin", "allow-top-navigation", "allow-top-navigation-by-user-activation"} & set(policy)
    assert response.headers["access-control-allow-origin"] == "*"
    assert "access-control-allow-credentials" not in response.headers


def test_squaremap_files_are_isolated(client, tmp_path, monkeypatch):
    inst = _serve(monkeypatch, tmp_path, "squaremap")
    web = squaremap.web_dir(inst)
    (web / "js").mkdir(parents=True)
    (web / "index.html").write_text("<!DOCTYPE html>\n<html><head><title>Mapa ż</title></head></html>", encoding="utf-8")
    (web / "js" / "app.js").write_text("localStorage.x", encoding="utf-8")
    (web / "evil.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>", encoding="utf-8")
    for path in ("", "index.html"):
        page = client.get(f"/map/s1/{path}")
        assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
        assert page.text.index("<head>") < page.text.index("localStorage") < page.text.index("<title>Mapa ż")
        _assert_isolated(page)
    script = client.get("/map/s1/js/app.js")
    assert script.text == "localStorage.x"  # only pages are changed
    for response in (script, client.get("/map/s1/evil.svg"), client.get("/map/s1/missing.js"), client.get("/map/nope/")):
        _assert_isolated(response)


def test_preflight_of_map_scripts(client, tmp_path, monkeypatch):
    _serve(monkeypatch, tmp_path, "squaremap")
    r = client.options("/map/s1/tiles/players.json", headers={
        "Origin": "null", "Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "cache-control"})
    assert r.status_code == 204 and r.headers["access-control-allow-headers"] == "*"
    _assert_isolated(r)


def test_the_panel_itself_is_not_opened_to_other_origins(client):
    r = client.get("/api/auth/state", headers={"Origin": "null"})
    assert "access-control-allow-origin" not in r.headers


@pytest.mark.parametrize("html,expected", [
    ("<html><HEAD lang=pl><title>x</title>", "<html><HEAD lang=pl>@<title>x</title>"),
    ("<!DOCTYPE html><header>x</header>", "<!DOCTYPE html>@<header>x</header>"),
    ("<p>x</p>", "@<p>x</p>"),
])
def test_shim_runs_before_anything_else_on_the_page(html, expected):
    body = api._map_page(html, {}, "").body.decode()
    assert body == expected.replace("@", api._MAP_SHIM)


def test_cached_assets_get_a_new_address():
    page = api._map_page('<script type="module" crossorigin src="./assets/index-1.js"></script>'
                         '<link href="assets/a.css"><img src="images/b.png"><script src="https://x.y/assets/c.js">', {}, "")
    text = page.body.decode()
    assert 'src="./assets/index-1.js?sandbox"' in text and 'href="assets/a.css?sandbox"' in text
    assert 'src="images/b.png"' in text and 'src="https://x.y/assets/c.js"' in text


def test_page_of_a_running_map_is_prepared_too(client, tmp_path, monkeypatch):
    asked = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(dict(self.headers))
            body = "<html><head></head><body>żywa mapa</body></html>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        _serve(monkeypatch, tmp_path, "bluemap", running=True, port=server.server_address[1])
        page = client.get("/map/s1/custom.html", headers={"If-None-Match": '"old"', "Accept-Encoding": "gzip"})
        assert page.status_code == 200 and "żywa mapa" in page.text and api._MAP_SHIM in page.text
        _assert_isolated(page)
        assert "If-None-Match" not in asked[0]  # a 304 would keep a page without the shim
    finally:
        server.shutdown()
        asyncio.run(_forget_client())


async def _forget_client():
    api._map_http_client = None
