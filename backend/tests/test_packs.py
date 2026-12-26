import asyncio
import threading
from types import SimpleNamespace

import pytest

from app import packs
from app.models import ServerConfig


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(packs, "TMP_DIR", tmp_path / "tmp")
    monkeypatch.setattr(packs, "PANEL_DIR", tmp_path / "panel")
    monkeypatch.setattr(packs, "SERVERS_DIR", tmp_path / "servers")


def _make_inst(tmp_path, *, running: bool = False):
    srv_dir = tmp_path / "servers" / "srv1"
    (srv_dir / "world").mkdir(parents=True)
    (srv_dir / "plugins").mkdir(parents=True)
    (srv_dir / "server.properties").write_text("motd=Varden Test\n", encoding="utf-8")
    (srv_dir / "world" / "region.bin").write_bytes(b"ABCD1234" * 4096)
    (srv_dir / "plugins" / "plugin.jar").write_bytes(b"PK\x03\x04dummy-jar" * 512)
    players_file = tmp_path / "panel" / "players" / "srv1.json"
    players_file.parent.mkdir(parents=True, exist_ok=True)
    players_file.write_text('{"known":{}}', encoding="utf-8")
    cfg = ServerConfig(
        id="srv1",
        name="Survival",
        type="paper",
        mc_version="1.21.4",
        subdomain="survival",
        internal_port=25600,
        installed=True,
    )
    return SimpleNamespace(dir=srv_dir, cfg=cfg, running=running)


def test_create_reports_progress_and_validates(tmp_path, monkeypatch):
    monkeypatch.setattr(packs, "CHUNK_SIZE", 1024)
    inst = _make_inst(tmp_path)
    events: list[tuple[int, int, int, int]] = []

    archive = packs.create(inst, progress=lambda d, t, fd, ft: events.append((d, t, fd, ft)))
    try:
        assert archive.is_file()
        assert len(events) > 4
        assert events[0][0] == 0 and events[0][2] == 0
        last_done, total_bytes, files_done, total_files = events[-1]
        assert total_files == 4
        assert last_done == total_bytes and total_bytes > 0
        assert files_done == total_files
        assert all(events[i][0] <= events[i + 1][0] for i in range(len(events) - 1))
        manifest = packs.validate(archive)
        assert manifest["format"] == packs.FORMAT
    finally:
        archive.unlink(missing_ok=True)


def test_create_cancel_removes_partial_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(packs, "CHUNK_SIZE", 512)
    inst = _make_inst(tmp_path)
    cancel = threading.Event()
    calls = 0

    def on_progress(_done, _total, _fd, _ft):
        nonlocal calls
        calls += 1
        if calls >= 3:
            cancel.set()

    with pytest.raises(packs.PackCancelled):
        packs.create(inst, progress=on_progress, cancel=cancel)

    assert not list((tmp_path / "tmp").glob("*.vardenpack"))


def test_export_manager_pack_and_stream_progress(tmp_path, monkeypatch):
    monkeypatch.setattr(packs, "CHUNK_SIZE", 1024)
    monkeypatch.setattr(packs, "STREAM_CHUNK_SIZE", 512)
    running_inst = _make_inst(tmp_path, running=True)
    stopped_inst = _make_inst(tmp_path, running=False)

    async def scenario():
        mgr = packs.ExportManager()
        with pytest.raises(packs.PackError, match="Zatrzymaj"):
            mgr.start(running_inst)

        job = mgr.start(stopped_inst)
        assert job.filename == "survival.vardenpack"
        assert mgr.start(stopped_inst) is job
        assert job.task is not None
        await job.task

        ready = job.to_dict()
        assert ready["state"] == "ready"
        assert ready["pack_percent"] == 100.0
        assert ready["archive_size"] > 0
        temp_path = job.path
        assert temp_path is not None and temp_path.is_file()

        payload = bytearray()
        saw_sending = False
        percents: list[float] = []
        async for chunk in mgr.stream(job):
            payload.extend(chunk)
            snap = job.to_dict()
            saw_sending = saw_sending or snap["state"] == "sending"
            percents.append(snap["send_percent"])

        assert saw_sending
        assert percents and all(percents[i] <= percents[i + 1] for i in range(len(percents) - 1))
        done = job.to_dict()
        assert done["state"] == "done"
        assert done["send_percent"] == 100.0
        assert done["sent_bytes"] == len(payload) == done["archive_size"]
        assert not temp_path.exists()

        repacked = tmp_path / "downloaded.vardenpack"
        repacked.write_bytes(payload)
        assert packs.validate(repacked)["server_config"]["subdomain"] == "survival"
        mgr.close()

    asyncio.run(scenario())


def test_export_manager_cancel_and_close_cleanup(tmp_path):
    inst = _make_inst(tmp_path)

    async def scenario():
        mgr = packs.ExportManager()
        job1 = mgr.start(inst)
        assert job1.task is not None
        await job1.task
        path1 = job1.path
        assert path1 is not None and path1.is_file()

        cancelled = mgr.cancel("srv1", job1.id)
        assert cancelled.state == "cancelled"
        assert not path1.exists()

        job2 = mgr.start(inst)
        assert job2.task is not None
        await job2.task
        path2 = job2.path
        assert path2 is not None and path2.is_file()

        mgr.close()
        assert not path2.exists()

    asyncio.run(scenario())


def test_import_finishes_on_the_event_loop(tmp_path, monkeypatch):
    """Applying the Bedrock setup needs the event loop; from the import thread it failed after the server was created."""
    from app import api

    (tmp_path / "tmp").mkdir()
    archive = packs.create(_make_inst(tmp_path))
    applied, saved = [], []

    def request_apply():
        applied.append(asyncio.get_running_loop())  # raises outside the event loop

    created = SimpleNamespace(summary=lambda: {"id": "new"})

    def import_pack(path, manager, name, subdomain):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()  # a worker thread: the panel stays responsive
        saved.append((packs.validate(path)["format"], name, subdomain))
        return created

    monkeypatch.setattr(api, "TMP_DIR", tmp_path / "tmp")
    monkeypatch.setattr(packs, "import_pack", import_pack)
    monkeypatch.setattr(api, "manager", SimpleNamespace(bedrock=SimpleNamespace(request_apply=request_apply)), raising=False)

    async def scenario():
        from fastapi import UploadFile
        with archive.open("rb") as fh:
            return await api.import_server(file=UploadFile(fh, filename="s.vardenpack"), name="", subdomain="", _="admin")

    assert asyncio.run(scenario()) == {"id": "new"}
    assert len(applied) == 1 and saved == [(packs.FORMAT, None, None)]


def test_real_import_does_not_touch_bedrock_from_its_thread():
    import inspect
    assert "request_apply" not in inspect.getsource(packs.import_pack)


def test_damaged_pack_gives_a_message(tmp_path):
    (tmp_path / "tmp").mkdir()
    archive = packs.create(_make_inst(tmp_path))
    archive.write_bytes(archive.read_bytes()[:-40])
    with pytest.raises(packs.PackError, match="poprawnym archiwum"):
        packs.validate(archive)
