"""Disk space limit per server (off by default) and CPU limit off by default."""
import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app import api, disklimit
from app.manager import Manager, ServerError
from app.models import JavaConfig, ServerConfig

MB = 1024 * 1024


@pytest.fixture(autouse=True)
def _fresh_cache():
    disklimit._cache.clear()
    yield
    disklimit._cache.clear()


def _inst(tmp_path, limit_mb=None, state="online"):
    cfg = ServerConfig(id="s1", name="S", type="paper", mc_version="26.3", subdomain="s", internal_port=25600,
                       java=JavaConfig(disk_limit_mb=limit_mb))
    logs, commands = [], []

    async def send_command(cmd, echo=True):
        commands.append(cmd)

    stopped = []
    inst = SimpleNamespace(cfg=cfg, dir=tmp_path, state=state, _disk_over_since=None, logs=logs, commands=commands,
                           stopped=stopped, panel_log=logs.append, send_command=send_command,
                           spawn=lambda coro: (stopped.append(True), coro.close()), stop=lambda: asyncio.sleep(0))
    return inst


def _fill(path, mb):
    (path / f"blob-{mb}.bin").write_bytes(b"\0" * int(mb * MB))


def test_new_servers_have_no_disk_or_cpu_limit():
    java = JavaConfig()
    assert java.disk_limit_mb is None and java.cpu_limit_percent is None
    for create in (api.CreateServer, api.CreateModpack):
        field = create.model_fields["java"].default
        assert field.disk_limit_mb is None and field.cpu_limit_percent is None


def test_disk_limit_validation():
    assert JavaConfig(disk_limit_mb=0).disk_limit_mb is None
    assert JavaConfig(disk_limit_mb="").disk_limit_mb is None
    assert JavaConfig(disk_limit_mb=10240).disk_limit_mb == 10240
    for bad in (100, -5, "abc"):
        with pytest.raises(ValidationError):
            JavaConfig(disk_limit_mb=bad)


def test_usage_counts_every_file(tmp_path):
    (tmp_path / "world" / "region").mkdir(parents=True)
    (tmp_path / "world" / "region" / "r.0.0.mca").write_bytes(b"x" * 3000)
    (tmp_path / "server.properties").write_bytes(b"y" * 1000)
    assert disklimit.usage(tmp_path, 0) == 4000


def test_ensure_room(tmp_path):
    inst = _inst(tmp_path, limit_mb=256)
    _fill(tmp_path, 200)
    disklimit.ensure_room(inst, 50 * MB)  # fits
    with pytest.raises(disklimit.DiskLimitError, match="Za mało miejsca"):
        disklimit.ensure_room(inst, 60 * MB)
    _fill(tmp_path, 60)
    disklimit.forget(tmp_path)
    with pytest.raises(disklimit.DiskLimitError, match="Przekroczono limit"):
        disklimit.ensure_room(inst)
    disklimit.ensure_room(_inst(tmp_path, limit_mb=None), 10 ** 12)  # no limit – anything goes


def test_running_server_is_warned_then_stopped(tmp_path):
    m = object.__new__(Manager)
    inst = _inst(tmp_path, limit_mb=256)
    _fill(tmp_path, 300)
    asyncio.run(m.check_disk_limit(inst, now=1000))
    assert inst._disk_over_since == 1000 and not inst.stopped
    assert inst.commands and "limit" in inst.commands[0]
    asyncio.run(m.check_disk_limit(inst, now=1000 + disklimit.GRACE - 1))
    assert not inst.stopped
    asyncio.run(m.check_disk_limit(inst, now=1000 + disklimit.GRACE))
    assert inst.stopped and inst._disk_over_since is None


def test_freeing_space_cancels_the_stop(tmp_path):
    m = object.__new__(Manager)
    inst = _inst(tmp_path, limit_mb=256)
    _fill(tmp_path, 300)
    asyncio.run(m.check_disk_limit(inst, now=1000))
    for f in tmp_path.iterdir():
        f.unlink()
    asyncio.run(m.check_disk_limit(inst, now=1000 + disklimit.GRACE))
    assert not inst.stopped and inst._disk_over_since is None


def test_servers_without_limit_are_never_checked(tmp_path):
    m = object.__new__(Manager)
    inst = _inst(tmp_path, limit_mb=None)
    _fill(tmp_path, 10)
    asyncio.run(m.check_disk_limit(inst, now=1000))
    assert inst._disk_over_since is None and not inst.commands


def test_server_over_limit_does_not_start(tmp_path, monkeypatch):
    from app.manager import ServerInstance
    inst = object.__new__(ServerInstance)
    inst.m = None
    inst.cfg = ServerConfig(id="s1", name="S", type="paper", mc_version="26.3", subdomain="s", internal_port=25600,
                            installed=True, java=JavaConfig(disk_limit_mb=256))
    inst.proc = None
    inst.state = "offline"
    inst._lock = asyncio.Lock()
    monkeypatch.setattr(ServerInstance, "dir", property(lambda self: tmp_path))
    (tmp_path / "eula.txt").write_text("eula=true\n")
    _fill(tmp_path, 300)
    with pytest.raises(ServerError, match="Przekroczono limit"):
        asyncio.run(inst.start())
