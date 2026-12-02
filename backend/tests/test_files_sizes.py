import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import config, files


@pytest.fixture(autouse=True)
def _cleanup_files_cache(tmp_path):
    yield
    for p in (tmp_path, tmp_path / "srv", tmp_path / "srv1"):
        files.forget(p)


def test_list_dir_is_lazy_when_cold(tmp_path, monkeypatch):
    (tmp_path / "world" / "region").mkdir(parents=True)
    (tmp_path / "world" / "region" / "r.0.0.mca").write_bytes(b"a" * 500)
    (tmp_path / "mods").mkdir()
    (tmp_path / "mods" / "mod.jar").write_bytes(b"b" * 200)
    (tmp_path / "server.properties").write_bytes(b"c" * 42)

    monkeypatch.setattr(files, "_scan_tree", lambda *_a, **_kw: pytest.fail("list_dir must not scan subdirectories"))

    res = files.list_dir(tmp_path, "")
    assert res["path"] == ""
    assert res["rev"] == 0
    by_name = {e["name"]: e for e in res["entries"]}
    assert by_name["mods"]["dir"] is True and by_name["mods"]["size"] is None
    assert by_name["world"]["dir"] is True and by_name["world"]["size"] is None
    assert by_name["server.properties"]["dir"] is False and by_name["server.properties"]["size"] == 42


def test_dir_sizes_computes_recursive_and_caches_subfolders(tmp_path, monkeypatch):
    (tmp_path / "world" / "region").mkdir(parents=True)
    (tmp_path / "world" / "DIM-1" / "region").mkdir(parents=True)
    (tmp_path / "empty_dir").mkdir()
    (tmp_path / "world" / "level.dat").write_bytes(b"x" * 10)
    (tmp_path / "world" / "region" / "r.0.0.mca").write_bytes(b"y" * 500)
    (tmp_path / "world" / "DIM-1" / "region" / "r.0.0.mca").write_bytes(b"z" * 300)
    (tmp_path / "root.txt").write_bytes(b"r" * 25)

    res = files.dir_sizes(tmp_path, "")
    assert res == {"path": "", "rev": 0, "sizes": {"world": 810, "empty_dir": 0}}

    # Subsequent listings and nested folder size queries must hit cache with zero tree scans.
    monkeypatch.setattr(files, "_scan_tree", lambda *_a, **_kw: pytest.fail("unexpected rescan after cache warm-up"))

    root_entries = {e["name"]: e for e in files.list_dir(tmp_path, "")["entries"]}
    assert root_entries["world"]["size"] == 810
    assert root_entries["empty_dir"]["size"] == 0
    assert root_entries["root.txt"]["size"] == 25

    world_entries = {e["name"]: e for e in files.list_dir(tmp_path, "world")["entries"]}
    assert world_entries["DIM-1"]["size"] == 300
    assert world_entries["region"]["size"] == 500
    assert world_entries["level.dat"]["size"] == 10

    dim_sizes = files.dir_sizes(tmp_path, "world/DIM-1")
    assert dim_sizes == {"path": "world/DIM-1", "rev": 0, "sizes": {"region": 300}}


def test_dir_sizes_skips_symlinks_and_cycles(tmp_path):
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"O" * 4096)
    srv = tmp_path / "srv"
    sub = srv / "sub"
    sub.mkdir(parents=True)
    (sub / "real.bin").write_bytes(b"R" * 100)
    try:
        os.symlink(outside, sub / "link-file")
        os.symlink(srv, sub / "loop-dir", target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks unavailable in this environment: {exc}")

    res = files.dir_sizes(srv, "")
    # Neither the 4096-byte symlink target nor the directory symlink cycle may be followed.
    assert 100 <= res["sizes"]["sub"] < 500


def test_invalidate_is_memory_only_and_clears_stale_sizes(tmp_path, monkeypatch):
    (tmp_path / "mods").mkdir()
    (tmp_path / "mods" / "a.jar").write_bytes(b"a" * 128)
    assert files.dir_sizes(tmp_path, "")["sizes"] == {"mods": 128}

    (tmp_path / "mods" / "b.jar").write_bytes(b"b" * 256)
    with monkeypatch.context() as mp:
        mp.setattr(os, "scandir", lambda *_a, **_kw: pytest.fail("invalidate must not scan disk"))
        mp.setattr(os, "walk", lambda *_a, **_kw: pytest.fail("invalidate must not walk disk"))
        rev = files.invalidate(tmp_path)

    assert rev == 1
    assert files.version(tmp_path) == 1
    listing = files.list_dir(tmp_path, "")
    assert listing["rev"] == 1
    assert listing["entries"][0]["size"] is None

    refreshed = files.dir_sizes(tmp_path, "")
    assert refreshed == {"path": "", "rev": 1, "sizes": {"mods": 384}}


def test_dir_sizes_refresh_recomputes_immediately(tmp_path):
    (tmp_path / "plugins").mkdir()
    (tmp_path / "plugins" / "p.jar").write_bytes(b"p" * 100)
    assert files.dir_sizes(tmp_path, "") == {"path": "", "rev": 0, "sizes": {"plugins": 100}}

    (tmp_path / "plugins" / "p.jar").write_bytes(b"p" * 250)
    refreshed = files.dir_sizes(tmp_path, "", refresh=True)
    assert refreshed == {"path": "", "rev": 1, "sizes": {"plugins": 250}}


def test_concurrent_invalidation_discards_stale_scan(tmp_path, monkeypatch):
    (tmp_path / "world").mkdir()
    (tmp_path / "world" / "chunk.dat").write_bytes(b"c" * 100)
    orig_scan = files._scan_tree
    triggered = False

    def racing_scan(start_path: Path, start_rel: str):
        nonlocal triggered
        res = orig_scan(start_path, start_rel)
        if not triggered:
            triggered = True
            (tmp_path / "world" / "extra.dat").write_bytes(b"e" * 500)
            files.invalidate(tmp_path)
        return res

    monkeypatch.setattr(files, "_scan_tree", racing_scan)
    files.dir_sizes(tmp_path, "")

    listing = files.list_dir(tmp_path, "")
    assert listing["rev"] == 1
    assert listing["entries"][0]["size"] is None

    monkeypatch.setattr(files, "_scan_tree", orig_scan)
    assert files.dir_sizes(tmp_path, "") == {"path": "", "rev": 1, "sizes": {"world": 600}}


def test_notify_server_mutation_routes_and_skips(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ensure_dirs", lambda: None)
    from app import main

    srv_dir = tmp_path / "srv1"
    (srv_dir / "world").mkdir(parents=True)
    (srv_dir / "world" / "a.dat").write_bytes(b"1" * 100)
    assert files.dir_sizes(srv_dir, "") == {"path": "", "rev": 0, "sizes": {"world": 100}}

    broadcasts: list[dict] = []
    fake_inst = SimpleNamespace(dir=srv_dir, broadcast=broadcasts.append)
    monkeypatch.setattr(main.api, "manager", SimpleNamespace(instances={"s1": fake_inst}))
    monkeypatch.setattr(main.api, "_disk_cache", {str(srv_dir): (9e9, 100)})
    monkeypatch.setattr(files, "_scan_tree", lambda *_a, **_kw: pytest.fail("mutation notify must not scan disk"))

    mutating_paths = (
        "/api/servers/s1/files/upload",
        "/api/servers/s1/content/install",
        "/api/updates/servers/s1",
        "/api/servers/s1/backups/b1/restore",
    )
    for route in mutating_paths:
        main._notify_server_mutation(route)

    assert broadcasts == [
        {"type": "files_changed", "rev": 1},
        {"type": "files_changed", "rev": 2},
        {"type": "files_changed", "rev": 3},
        {"type": "files_changed", "rev": 4},
    ]
    assert main.api._disk_cache == {}
    assert files.version(srv_dir) == 4

    skipped_paths = (
        "/api/servers/s1/export/start",
        "/api/servers/s1/export/job123",
        "/api/servers/s1/public-page",
        "/api/servers/s1/backups",
        "/api/servers/s1/backups/schedule",
        "/api/servers/s1/backups/b1",
        "/api/servers/unknown/files/upload",
    )
    for route in skipped_paths:
        main._notify_server_mutation(route)

    assert len(broadcasts) == 4
    assert files.version(srv_dir) == 4
