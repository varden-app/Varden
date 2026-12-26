import asyncio
import errno
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import files


@pytest.fixture
def srv(tmp_path):
    root = tmp_path / "srv"
    (root / "plugins" / "Essentials").mkdir(parents=True)
    (root / "world" / "region").mkdir(parents=True)
    (root / "plugins" / "Essentials" / "config.yml").write_text("a: 1")
    (root / "world" / "level.dat").write_text("level")
    (root / "a.jar").write_text("a")
    (root / "b.jar").write_text("b")
    yield root
    files.forget(root)


def tree(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


def refused(root, paths, dest):
    """The move fails and changes nothing; returns (status, message)."""
    before = tree(root)
    with pytest.raises(HTTPException) as exc:
        files.move(root, paths, dest)
    assert tree(root) == before
    return exc.value.status_code, exc.value.detail


def test_moves_files_and_folders_into_a_folder(srv):
    assert files.move(srv, ["a.jar", "world"], "plugins") == ["plugins/a.jar", "plugins/world"]
    assert (srv / "plugins" / "a.jar").read_text() == "a"
    assert (srv / "plugins" / "world" / "level.dat").read_text() == "level"
    assert not (srv / "a.jar").exists() and not (srv / "world").exists()


def test_moves_back_up_to_the_server_folder(srv):
    assert files.move(srv, ["plugins/Essentials/config.yml"], "") == ["config.yml"]
    assert (srv / "config.yml").read_text() == "a: 1"


def test_name_conflict_never_overwrites_and_moves_nothing(srv):
    (srv / "plugins" / "b.jar").write_text("other")
    status, message = refused(srv, ["a.jar", "b.jar"], "plugins")
    assert status == 409 and "b.jar" in message
    assert (srv / "plugins" / "b.jar").read_text() == "other"


def test_two_entries_with_the_same_name_conflict(srv):
    (srv / "world" / "a.jar").write_text("second")
    assert refused(srv, ["a.jar", "world/a.jar"], "plugins")[0] == 409


@pytest.mark.parametrize("dest", ["world", "world/region"])
def test_folder_cannot_go_into_itself(srv, dest):
    assert refused(srv, ["world"], dest)[0] == 400


def test_similar_folder_name_is_not_itself(srv):
    (srv / "world_nether").mkdir()
    assert files.move(srv, ["world"], "world_nether") == ["world_nether/world"]


@pytest.mark.parametrize("root", ["", "/", ".", "plugins/.."])
def test_server_folder_itself_cannot_be_moved(srv, root):
    assert refused(srv, [root], "plugins")[0] == 400


def test_missing_source_and_bad_destination(srv):
    assert refused(srv, ["nope.jar"], "plugins")[0] == 404
    assert refused(srv, ["a.jar"], "nope")[0] == 404
    assert refused(srv, ["a.jar"], "b.jar")[0] == 404  # a file is not a destination


@pytest.mark.parametrize("paths,dest", [(["../secret.txt"], "plugins"), (["a.jar"], ".."), (["a.jar"], "../../x")])
def test_paths_outside_the_server_are_refused(srv, paths, dest):
    (srv.parent / "secret.txt").write_text("secret")
    assert refused(srv, paths, dest)[0] == 400
    assert (srv.parent / "secret.txt").exists()


def test_entry_already_in_place_is_left_alone(srv):
    assert files.move(srv, ["a.jar"], "") == []
    assert files.move(srv, ["a.jar", "a.jar"], "plugins") == ["plugins/a.jar"]


def test_failure_half_way_puts_everything_back(srv, monkeypatch):
    rename = os.rename

    def failing(src, dst):
        if os.path.basename(src) == "b.jar":
            raise PermissionError(errno.EACCES, "Permission denied")
        rename(src, dst)

    monkeypatch.setattr(files.os, "rename", failing)
    status, message = refused(srv, ["a.jar", "b.jar"], "plugins")
    assert status == 409 and "b.jar" in message


def test_moves_across_volumes_by_copying(srv, monkeypatch):
    def other_volume(_src, _dst):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(files.os, "rename", other_volume)
    files.move(srv, ["world"], "plugins")
    assert (srv / "plugins" / "world" / "level.dat").read_text() == "level"
    assert not (srv / "world").exists()


def test_a_symlink_is_moved_not_its_target(srv, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, srv / "link", target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks unavailable in this environment: {exc}")
    files.move(srv, ["link"], "plugins")
    assert (srv / "plugins" / "link").is_symlink() and outside.is_dir()


def test_api_move_and_rename_guards(srv, monkeypatch):
    from app import api
    monkeypatch.setattr(api, "manager", SimpleNamespace(get={"s1": SimpleNamespace(dir=srv)}.__getitem__), raising=False)

    async def status(coro):
        try:
            return await coro
        except HTTPException as exc:
            return exc.status_code

    async def scenario():
        rev = files.version(srv)
        res = await api.files_move("s1", api.MoveBody(paths=["a.jar"], dest="plugins"), "admin")
        assert res == {"ok": True, "moved": ["plugins/a.jar"]}
        assert files.version(srv) > rev  # cached folder sizes are dropped
        # The rename dialog accepts a path too: these used to end in an internal error.
        assert await status(api.files_rename("s1", api.RenameBody(src="world", dst="world/copy"), "admin")) == 400
        assert await status(api.files_rename("s1", api.RenameBody(src="", dst="copy"), "admin")) == 400
        assert await status(api.files_rename("s1", api.RenameBody(src="b.jar", dst="c.jar"), "admin")) == {"ok": True}

    asyncio.run(scenario())
    assert (srv / "world" / "level.dat").exists() and (srv / "c.jar").exists()
