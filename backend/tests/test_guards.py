"""Requests that must be refused early, and failures that must end in a message instead of an HTTP 500."""
import asyncio
import io
import zipfile
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app import api, auth, config, files, net, storage
from app.models import BackupDestination

HEADERS = {"X-Requested-With": "varden"}


@pytest.fixture
def main(monkeypatch):
    monkeypatch.setattr(config, "ensure_dirs", lambda: None)
    from app import main
    return main


@pytest.fixture
def signed_in(monkeypatch):
    monkeypatch.setattr(auth, "verify_token", lambda token: "admin" if token == "good" else None)


# ---------------------------------------------------------------- writes without a session

def _needs_login(dependant) -> bool:
    return dependant.call is auth.require_user or any(_needs_login(d) for d in dependant.dependencies)


def test_only_public_endpoints_accept_writes_without_a_session(main):
    """A new public endpoint has to be added to the list; a private one must never match it."""
    for route in (*api.router.routes, *api.public_router.routes):
        if not {"POST", "PUT", "PATCH", "DELETE"} & set(getattr(route, "methods", None) or ()):
            continue
        path = route.path.replace("{key}", "survival")
        assert bool(main._PUBLIC_WRITE_RE.match(path)) is not _needs_login(route.dependant), route.path


@pytest.mark.parametrize("cookies", [{}, {"varden_session": "forged.token"}])
def test_anonymous_upload_is_refused_without_reading_the_body(main, signed_in, cookies):
    read = []

    def body():
        for _ in range(4):
            read.append(1)
            yield b"x" * 1024

    client = TestClient(main.app, headers=HEADERS, cookies=cookies)
    r = client.post("/api/servers/s1/files/upload", content=body(),
                    headers={"Content-Type": "multipart/form-data; boundary=b"})
    assert r.status_code == 401 and r.json()["detail"] == "Wymagane logowanie"

    async def scenario():  # the same at the ASGI level: receive() is never asked for the body
        async def receive():
            pytest.fail("the body was read before the login check")
        sent = []

        async def send(message):
            sent.append(message)
        await main.app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                        "scheme": "http", "path": "/api/servers/s1/files/upload", "raw_path": b"", "query_string": b"",
                        "root_path": "", "client": ("1.2.3.4", 1), "server": ("panel", 80),
                        "headers": [(b"host", b"panel"), (b"x-requested-with", b"varden"),
                                    (b"content-type", b"multipart/form-data; boundary=b")]}, receive, send)
        assert sent[0]["status"] == 401

    asyncio.run(scenario())


def test_login_body_is_limited(main, signed_in):
    client = TestClient(main.app, headers=HEADERS)
    huge = client.post("/api/auth/login", content=b"x" * 100_000, headers={"Content-Type": "application/json"})
    assert huge.status_code == 413
    streamed = client.post("/api/auth/login", content=iter([b"{}"]), headers={"Content-Type": "application/json"})
    assert streamed.status_code == 413  # no declared length
    assert client.post("/api/auth/logout").status_code == 200


def test_cookie_with_any_characters_is_just_invalid():
    assert auth.verify_token("abc.żółć") is None


# ---------------------------------------------------------------- downloads and archives

def test_download_names_outside_latin1_reach_the_browser(tmp_path, monkeypatch):
    folder = tmp_path / "świat"
    folder.mkdir()
    (folder / "level.dat").write_bytes(b"level")
    monkeypatch.setattr(api, "manager", SimpleNamespace(
        get=lambda sid: SimpleNamespace(dir=tmp_path, cfg=SimpleNamespace(name="Survival"))), raising=False)
    r = asyncio.run(api.files_download("s1", "świat", "admin"))
    assert r.headers["content-disposition"] == "attachment; filename*=utf-8''survival-%C5%9Bwiat.zip"
    assert api.attachment("a.zip") == {"Content-Disposition": 'attachment; filename="a.zip"'}
    assert '"' not in api.attachment('a";x="b.zip')["Content-Disposition"]
    files.forget(tmp_path)


def _damage(path, marker: bytes) -> None:
    data = bytearray(path.read_bytes())
    at = data.index(marker)
    data[at] ^= 0xFF
    path.write_bytes(data)


def test_extracting_a_damaged_zip_gives_a_message(tmp_path, monkeypatch):
    with zipfile.ZipFile(tmp_path / "pack.zip", "w") as zf:
        zf.writestr("config.yml", "CONTENT")
    _damage(tmp_path / "pack.zip", b"CONTENT")
    inst = SimpleNamespace(dir=tmp_path, cfg=SimpleNamespace(name="S", java=SimpleNamespace(disk_limit_mb=None)))
    monkeypatch.setattr(api, "manager", SimpleNamespace(get=lambda sid: inst), raising=False)
    with pytest.raises(api.HTTPException) as exc:
        asyncio.run(api.files_extract("s1", api.PathBody(path="pack.zip"), "admin"))
    assert exc.value.status_code == 400 and "config.yml" in exc.value.detail


# ---------------------------------------------------------------- other services

@pytest.mark.parametrize("exc,status,text", [
    (httpx.HTTPStatusError("x", request=httpx.Request("GET", "https://meta.example/v"), response=httpx.Response(404)),
     400, "meta.example nie zna"),
    (httpx.HTTPStatusError("x", request=httpx.Request("GET", "https://meta.example/v"), response=httpx.Response(502)),
     503, "błędem 502"),
    (httpx.ConnectTimeout("", request=httpx.Request("GET", "https://meta.example/v")), 503, "meta.example: ConnectTimeout"),
    (httpx.ConnectError("refused"), 503, "refused"),  # no request attached
    (net.DownloadError("Błędna suma kontrolna"), 503, "Błędna suma"),
])
def test_failure_of_another_service_is_explained(main, exc, status, text):
    r = asyncio.run(main.upstream_error(SimpleNamespace(method="GET", scope={"path": "/api/x"}), exc))
    assert r.status_code == status and text in r.body.decode()
    assert main.app.exception_handlers[httpx.HTTPError] is main.upstream_error


@pytest.mark.parametrize("value,cleaned", [
    ("localhost,127.0.0.1,::1", "localhost,127.0.0.1,::1"),
    ("localhost, [::1] ,.local", "localhost,::1,.local"),
    ("[::1]:8080,10.0.0.0/8", "::1,10.0.0.0/8"),
    ("fd00::/8,example.com", "example.com"),
    ("*", "*"),
    ("", ""),
])
def test_no_proxy_entries_httpx_cannot_parse(value, cleaned, monkeypatch):
    assert net.clean_no_proxy(value) == cleaned
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setenv("NO_PROXY", cleaned)
    monkeypatch.setenv("no_proxy", cleaned)
    httpx.AsyncClient()  # must not raise


def test_unreachable_webdav_is_a_storage_error():
    dest = BackupDestination(id="d", name="NAS", type="webdav", url="http://127.0.0.1:9/dav")
    store = storage.build(dest)

    def refuse(request):
        raise httpx.ConnectError("", request=request)

    store.http = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    for call in (store.test, lambda: store.list("s1"), lambda: store.write_bytes("s1/a.json", b"{}"),
                 lambda: store.download("s1/a.zip", io.BytesIO())):
        with pytest.raises(storage.StorageError, match="WebDAV: ConnectError"):
            asyncio.run(call())
