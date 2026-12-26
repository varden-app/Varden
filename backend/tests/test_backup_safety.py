"""Backups must not race with starting or deleting a server, nor fail because of a single odd file."""
import asyncio
import os
import time
import zipfile

import pytest

from app import backups as backups_mod
from app import files, manager as manager_mod
from app.backups import BackupError, BackupManager, safe_extract, zip_dir
from app.manager import Manager, ServerError
from app.models import JavaConfig, LaunchSpec


@pytest.fixture
def mgr(tmp_path, monkeypatch):
    for mod, name in ((manager_mod, "SERVERS_DIR"), (manager_mod, "PANEL_DIR"), (manager_mod, "TMP_DIR"),
                      (backups_mod, "BACKUPS_DIR"), (backups_mod, "TMP_DIR")):
        folder = tmp_path / name.removesuffix("_DIR").lower()
        folder.mkdir(exist_ok=True)
        monkeypatch.setattr(mod, name, folder)
    monkeypatch.setattr(backups_mod.st, "BACKUPS_DIR", tmp_path / "backups")
    m = Manager()
    m.backups = BackupManager(m)
    return m


def make_server(m, name="Survival"):
    inst = m.create(name=name, type="custom", mc_version="1.21.4", loader_version=None, subdomain=name.lower())
    inst.cfg.installed = True
    inst.cfg.launch = LaunchSpec(kind="jar", target="server.jar")
    inst.cfg.java = JavaConfig()
    inst.state = "offline"
    (inst.dir / "world").mkdir(parents=True)
    (inst.dir / "world" / "level.dat").write_text("old world")
    (inst.dir / "eula.txt").write_text("eula=true")
    (inst.dir / "server.jar").write_bytes(b"jar")
    return inst


# ---------------------------------------------------------------- restore

def test_nothing_starts_the_server_during_a_restore(mgr, monkeypatch):
    async def scenario():
        inst = make_server(mgr)
        backup = await mgr.backups.create(inst)
        (inst.dir / "world" / "level.dat").write_text("new world")
        launched = []

        async def launch(*args, **kw):
            launched.append(args)
            raise OSError("no java in tests")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
        extract, seen = backups_mod.safe_extract, []

        def slow_extract(zf, dest, *a):
            # The panel stays usable while files are unpacked: try every way to start the server.
            loop = main_loop
            for attempt in (inst.start, inst.install):
                call = attempt() if attempt == inst.start else attempt(eula=False)
                try:
                    asyncio.run_coroutine_threadsafe(call, loop).result(5)
                except ServerError as exc:
                    seen.append(str(exc))
            inst.cfg.start_on_join = True
            seen.append(inst.request_start())
            extract(zf, dest, *a)

        main_loop = asyncio.get_running_loop()
        monkeypatch.setattr(backups_mod, "safe_extract", slow_extract)
        await mgr.backups.restore(inst, backup["id"])
        assert len(seen) == 3 and all("przywracanie" in s for s in seen[:2]) and seen[2] is False
        assert launched == [] and inst.state == "offline"
        assert (inst.dir / "world" / "level.dat").read_text() == "old world"
        assert not inst.restoring  # and afterwards it may start again
        with pytest.raises(ServerError, match="no java"):
            inst.cfg.required_java = 21
            monkeypatch.setattr(manager_mod.javamod, "ensure_java", _java)
            await inst.start()
        assert launched

    asyncio.run(scenario())


async def _java(_required, _log):
    return 21, "java"


def test_restore_waits_for_a_start_already_under_way(mgr):
    async def scenario():
        inst = make_server(mgr)
        backup = await mgr.backups.create(inst)
        await inst._lock.acquire()  # held by start() until the process exists
        task = asyncio.create_task(mgr.backups.restore(inst, backup["id"]))
        await asyncio.sleep(0.2)
        assert not task.done() and (inst.dir / "world" / "level.dat").exists()
        inst._lock.release()
        await task

    asyncio.run(scenario())


def test_damaged_backup_leaves_the_server_untouched(mgr):
    async def scenario():
        inst = make_server(mgr)
        backup = await mgr.backups.create(inst)
        archive = backups_mod.BACKUPS_DIR / inst.cfg.id / f"{backup['id']}.zip"
        (inst.dir / "world" / "level.dat").write_text("current")
        for damaged in (b"not a zip at all", archive.read_bytes()[:-30]):
            archive.write_bytes(damaged)
            with pytest.raises(BackupError, match="bez zmian"):
                await mgr.backups.restore(inst, backup["id"])
            assert (inst.dir / "world" / "level.dat").read_text() == "current"
        assert not mgr.backups.busy(inst.cfg.id) and not inst.restoring
        assert not list(backups_mod.TMP_DIR.glob("restore-*"))

    asyncio.run(scenario())


def test_archive_entries_stay_inside_the_target(tmp_path):
    for name in ("../outside/", "../outside.txt", "a/../../outside/"):
        archive = tmp_path / "a.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("fine/", "")
            zf.writestr(name, "")
        (tmp_path / "srv").mkdir(exist_ok=True)
        with zipfile.ZipFile(archive) as zf, pytest.raises(ValueError, match="Niebezpieczna"):
            safe_extract(zf, tmp_path / "srv")
        assert not (tmp_path / "outside").exists() and not (tmp_path / "outside.txt").exists()
    assert (tmp_path / "srv" / "fine").is_dir()


# ---------------------------------------------------------------- delete

def test_server_cannot_be_deleted_during_its_backup(mgr):
    async def scenario():
        inst = make_server(mgr)
        sid = inst.cfg.id
        mgr.backups._busy.add(sid)
        with pytest.raises(ServerError, match="kopii zapasowej"):
            await mgr.delete(sid)
        assert sid in mgr.instances and inst.dir.exists()
        mgr.backups._busy.discard(sid)
        await mgr.delete(sid)
        assert sid not in mgr.servers_store.data
        # A backup that was only just scheduled must not write the deleted server back.
        await mgr.backups.create(inst)
        assert sid not in mgr.servers_store.data

    asyncio.run(scenario())


# ---------------------------------------------------------------- schedule

def test_failed_scheduled_backup_waits_before_the_next_try(mgr):
    inst = make_server(mgr)
    inst.cfg.backup.enabled = True
    inst.cfg.backup.interval_hours = 24
    now = time.time()
    inst.cfg.created_at = now - 25 * 3600
    assert mgr._backup_due(inst, now)
    inst._backup_tried_at = now  # it failed: last_backup_at did not move
    assert not mgr._backup_due(inst, now + 30)
    assert mgr._backup_due(inst, now + manager_mod.BACKUP_RETRY)
    inst.cfg.backup.interval_hours = 0.5  # a shorter interval is not stretched to an hour
    assert mgr._backup_due(inst, now + 1800)
    inst.cfg.last_backup_at = now + 1800
    assert not mgr._backup_due(inst, now + 1900)


# ---------------------------------------------------------------- odd files

def test_files_dated_before_1980_do_not_break_archives(tmp_path):
    src = tmp_path / "srv"
    src.mkdir()
    (src / "old.txt").write_text("old")
    (src / "new.txt").write_text("new")
    os.utime(src / "old.txt", (86400, 86400))  # 1970
    zip_dir(src, tmp_path / "b.zip")
    (tmp_path / "all.zip").write_bytes(b"".join(files.stream_zip([src], src)))
    for archive in ("b.zip", "all.zip"):
        with zipfile.ZipFile(tmp_path / archive) as zf:
            assert zf.testzip() is None
            assert {i.filename: zf.read(i) for i in zf.infolist()} == {"old.txt": b"old", "new.txt": b"new"}


def test_file_that_vanishes_while_listing_is_skipped(tmp_path, monkeypatch):
    src = tmp_path / "srv"
    src.mkdir()
    (src / "keep.txt").write_text("keep")
    (src / "gone.txt").write_text("gone")
    path_type = type(src)
    is_file = path_type.is_file

    def vanishing(self, **kw):
        found = is_file(self, **kw)
        if self.name == "gone.txt" and found:
            self.unlink()
        return found

    monkeypatch.setattr(path_type, "is_file", vanishing)
    progress = []
    zip_dir(src, tmp_path / "b.zip", progress.append)
    with zipfile.ZipFile(tmp_path / "b.zip") as zf:
        assert zf.namelist() == ["keep.txt"]
    assert progress == [1.0]


def test_errors_reach_the_api_as_400(mgr, monkeypatch):
    from app import api
    monkeypatch.setattr(api, "manager", mgr, raising=False)
    inst = make_server(mgr)
    mgr.backups._busy.add(inst.cfg.id)
    monkeypatch.setattr(mgr.backups, "locate", _anywhere)
    with pytest.raises(api.HTTPException) as exc:
        asyncio.run(api.backups_restore(inst.cfg.id, "b1", None, "admin"))
    assert exc.value.status_code == 400 and "Trwa inna operacja" in exc.value.detail


async def _anywhere(*_a):
    return backups_mod.LOCAL
