import asyncio
import json
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import auth_lobby, picolimbo


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(picolimbo, "BINARY", tmp_path / "app-bin" / "pico_limbo")
    monkeypatch.setattr(picolimbo, "VERSION_FILE", tmp_path / "app-bin" / "picolimbo-version.json")
    monkeypatch.setattr(picolimbo, "LOCAL_OVERRIDE", None)


def test_patch_and_repo_defaults():
    assert picolimbo.REPO == "Quozul/PicoLimbo"
    assert picolimbo.PATCH.is_file() and b"pico_limbo/src/auth.rs" in picolimbo.PATCH.read_bytes()
    assert picolimbo.display_version("v1.15.0+mc26.3") == "1.15.0+mc26.3"
    assert picolimbo.display_version(None) is None


def test_image_binary_and_metadata_status():
    picolimbo.BINARY.parent.mkdir(parents=True, exist_ok=True)
    picolimbo.BINARY.write_text("elf-binary", encoding="utf-8")
    picolimbo.VERSION_FILE.write_text(
        json.dumps({
            "tag": "v1.15.0+mc26.3",
            "version": "1.15.0+mc26.3",
            "repo": "Quozul/PicoLimbo",
            "source": "image",
            "built_at": 123.0,
        }),
        encoding="utf-8",
    )

    assert picolimbo.binary() == picolimbo.BINARY
    info = picolimbo.installed()
    assert info is not None and info["tag"] == "v1.15.0+mc26.3"
    assert picolimbo.status() == {
        "source": "image",
        "repo": "Quozul/PicoLimbo",
        "version": "1.15.0+mc26.3",
        "tag": "v1.15.0+mc26.3",
        "built_at": 123.0,
    }


def test_missing_binary_raises_clear_error():
    assert picolimbo.installed() is None
    assert picolimbo.status() == {
        "source": "image",
        "repo": "Quozul/PicoLimbo",
        "version": None,
        "tag": None,
        "built_at": None,
    }
    with pytest.raises(picolimbo.PicoLimboError, match="VARDEN_PICOLIMBO_BINARY"):
        picolimbo.binary()


def test_local_binary_override(tmp_path, monkeypatch):
    local = tmp_path / "my_pico_limbo"
    monkeypatch.setattr(picolimbo, "LOCAL_OVERRIDE", str(local))
    with pytest.raises(picolimbo.PicoLimboError, match="VARDEN_PICOLIMBO_BINARY"):
        picolimbo.binary()

    local.write_text("x", encoding="utf-8")
    assert picolimbo.binary() == local
    assert picolimbo.status()["source"] == "local"
    assert picolimbo.status()["version"] is None

    local.with_name("picolimbo-version.json").write_text(
        json.dumps({"tag": "v1.16.0+mc26.4", "built_at": 456.0}),
        encoding="utf-8",
    )
    assert picolimbo.status()["source"] == "local"
    assert picolimbo.status()["version"] == "1.16.0+mc26.4"
    assert picolimbo.status()["tag"] == "v1.16.0+mc26.4"
    assert picolimbo.status()["built_at"] == 456.0


def test_cleanup_legacy_data_removes_only_runtime_build_dirs(tmp_path):
    lobby_dir = tmp_path / "auth-lobby"
    (lobby_dir / "rust" / "bin").mkdir(parents=True)
    (lobby_dir / "rust" / "bin" / "rustc").write_text("old", encoding="utf-8")
    (lobby_dir / "build" / "target").mkdir(parents=True)
    (lobby_dir / "build" / "target" / "a.o").write_text("old", encoding="utf-8")
    (lobby_dir / "bin").mkdir(parents=True)
    (lobby_dir / "bin" / "pico_limbo").write_text("old", encoding="utf-8")
    config_file = lobby_dir / "server.toml"
    config_file.write_text('bind = "127.0.0.1:25999"\n', encoding="utf-8")

    removed = picolimbo.cleanup_legacy_data(lobby_dir)

    assert sorted(removed) == ["bin", "build", "rust"]
    assert not (lobby_dir / "rust").exists()
    assert not (lobby_dir / "build").exists()
    assert not (lobby_dir / "bin").exists()
    assert config_file.is_file()


def test_auth_lobby_start_handles_missing_binary_gracefully(tmp_path, monkeypatch):
    lobby_dir = tmp_path / "auth-lobby"
    (lobby_dir / "rust").mkdir(parents=True)
    (lobby_dir / "rust" / "x").write_text("stale", encoding="utf-8")
    monkeypatch.setattr(auth_lobby, "AUTH_LOBBY_DIR", lobby_dir)

    async def scenario():
        lobby = auth_lobby.AuthLobby(manager=None)
        await lobby.start()
        assert not lobby.running
        assert lobby.proc is None
        assert lobby.error and "PicoLimbo" in lobby.error
        assert lobby.picolimbo_status()["source"] == "image"
        assert lobby._cleanup_task is not None
        await lobby._cleanup_task
        await lobby.stop()

    asyncio.run(scenario())
    assert not (lobby_dir / "rust").exists()


def test_dockerfile_builds_picolimbo_latest_without_runtime_compiler():
    dockerfile = Path(__file__).resolve().parents[2] / "Dockerfile"
    text = dockerfile.read_text(encoding="utf-8")

    assert "FROM rust:1-slim-bookworm AS picolimbo" in text
    assert "ARG PICOLIMBO_TAG=latest" in text
    assert "COPY --from=picolimbo /out/pico_limbo ./bin/pico_limbo" in text
    assert "COPY --from=picolimbo /out/picolimbo-version.json ./bin/picolimbo-version.json" in text

    runtime_section = text.split("FROM python:3.14-slim-bookworm", 1)[1]
    assert "gcc" not in runtime_section
    assert "libc6-dev" not in runtime_section
    assert "patch" not in runtime_section


def test_dockerfile_oci_metadata_and_notices():
    root = Path(__file__).resolve().parents[2]
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    deploy_cmd = (root / "deploy.cmd").read_text(encoding="utf-8")

    runtime_section = dockerfile.split("FROM python:3.14-slim-bookworm", 1)[1]
    assert "COPY LICENSE NOTICE ./" in runtime_section

    pip_pos = runtime_section.index("RUN pip install -r requirements.txt")
    for arg in ("IMAGE_VERSION", "IMAGE_REVISION", "IMAGE_CREATED"):
        decl = f"ARG {arg}="
        assert decl in runtime_section
        assert runtime_section.index(decl) > pip_pos

    expected_labels = [
        'org.opencontainers.image.title="Varden"',
        'org.opencontainers.image.description="Self-hosted Minecraft server management panel with built-in reverse proxy, Bedrock gateway, live maps, and backups"',
        'org.opencontainers.image.url="https://github.com/Varden-app/Varden"',
        'org.opencontainers.image.source="https://github.com/Varden-app/Varden"',
        'org.opencontainers.image.documentation="https://github.com/Varden-app/Varden/tree/main/docs"',
        'org.opencontainers.image.authors="Bernard Wieczorek, Piotr Janaszak"',
        'org.opencontainers.image.vendor="Varden"',
        'org.opencontainers.image.licenses="Apache-2.0"',
        'org.opencontainers.image.base.name="docker.io/library/python:3.14-slim-bookworm"',
        'org.opencontainers.image.version="${IMAGE_VERSION}"',
        'org.opencontainers.image.revision="${IMAGE_REVISION}"',
        'org.opencontainers.image.created="${IMAGE_CREATED}"',
    ]
    for label in expected_labels:
        assert label in runtime_section

    for arg in ("IMAGE_VERSION", "IMAGE_REVISION", "IMAGE_CREATED"):
        assert f'--build-arg "{arg}=!{arg}!"' in deploy_cmd

    assert "LEGACY_IMAGE" not in deploy_cmd
    assert deploy_cmd.count("docker push") == 1

    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "Python-3.14" in readme and "Python-3.12" not in readme
    assert "zzabek/varden:latest" in readme and "nofile" in readme

    dockerhub_md = (root / "docker" / "DOCKERHUB.md").read_text(encoding="utf-8")
    assert len(dockerhub_md.encode("utf-8")) <= 25000
    assert "Python-3.14" in dockerhub_md and "Python-3.12" not in dockerhub_md and "nofile" in dockerhub_md
    for token in (
        "https://github.com/Varden-app/Varden",
        "Bernard Wieczorek",
        "Piotr Janaszak",
        "Apache",
        "zzabek/varden:latest",
    ):
        assert token in dockerhub_md

    arch_md = (root / "docs" / "architecture.md").read_text(encoding="utf-8")
    assert "Python 3.14" in arch_md and "Python 3.12" not in arch_md


def test_render_server_toml_valid_and_configures_void_lobby_and_newer_clients():
    for lang, expected_phrase in (("pl", "Wymagane logowanie"), ("en", "Login required")):
        rendered = auth_lobby.render_server_toml(25999, lang)
        cfg = tomllib.loads(rendered)

        assert cfg["bind"] == "127.0.0.1:25999"
        assert cfg["default_game_mode"] == "spectator"
        assert cfg["fetch_player_skins"] is False
        assert cfg["connection"] == {
            "keep_alive_interval_seconds": 15,
            "allow_unsupported_versions": True,
        }
        assert cfg["world"] == {
            "dimension": "overworld",
            "spawn_position": [0.5, 320.0, 0.5],
            "spawn_rotation": [0.0, 0.0],
            "time": "midnight",
            "boundaries": {"enabled": True, "min_y": 200, "teleport_message": ""},
            "experimental": {"schematic_file": "", "view_distance": 2, "lock_time": True},
        }
        assert cfg["fly"] == {"allow_flight": False, "flying": True, "flying_speed": 0.0}
        assert cfg["commands"] == {"spawn": "", "fly": "", "fly_speed": "", "transfer": ""}
        assert cfg["title"]["enabled"] is True
        assert cfg["title"]["stay"] == 1000000
        assert cfg["boss_bar"] == {
            "enabled": True,
            "title": cfg["boss_bar"]["title"],
            "health": 1.0,
            "color": "green",
            "division": 0,
        }
        assert cfg["tab_list"]["enabled"] is True
        assert cfg["tab_list"]["player_listed"] is False
        assert cfg["forwarding"] == {"method": "NONE"}

        assert expected_phrase in cfg["welcome_message"]
        for field in (
            cfg["welcome_message"],
            cfg["action_bar"],
            cfg["title"]["subtitle"],
            cfg["boss_bar"]["title"],
            cfg["tab_list"]["footer"],
        ):
            assert "/login" in field
            assert "/register" in field
            for raw_tag in ("<hasło>", "<powtórz>", "<password>", "<repeat>"):
                assert raw_tag not in field


def test_auth_lobby_ensure_writes_language_aware_server_toml(tmp_path, monkeypatch):
    bin_file = tmp_path / "pico_limbo"
    bin_file.write_text("elf-binary", encoding="utf-8")
    monkeypatch.setattr(picolimbo, "LOCAL_OVERRIDE", str(bin_file))

    lobby_dir = tmp_path / "auth-lobby"
    session_file = tmp_path / "auth" / "sessions.db"
    monkeypatch.setattr(auth_lobby, "AUTH_LOBBY_DIR", lobby_dir)
    monkeypatch.setattr(auth_lobby, "SESSION_FILE", session_file)

    async def scenario():
        en_mgr = SimpleNamespace(settings=SimpleNamespace(default_language="en"))
        lobby_en = auth_lobby.AuthLobby(manager=en_mgr)
        await lobby_en._ensure()
        cfg_en = tomllib.loads((lobby_dir / "server.toml").read_text(encoding="utf-8"))
        assert "Login required" in cfg_en["welcome_message"]
        assert cfg_en["connection"]["keep_alive_interval_seconds"] == 15
        assert cfg_en["connection"]["allow_unsupported_versions"] is True

        lobby_pl = auth_lobby.AuthLobby(manager=None)
        await lobby_pl._ensure()
        cfg_pl = tomllib.loads((lobby_dir / "server.toml").read_text(encoding="utf-8"))
        assert "Wymagane logowanie" in cfg_pl["welcome_message"]
        assert session_file.is_file()

    asyncio.run(scenario())


def test_auth_lobby_start_handles_immediate_exit_and_cleared_proc_without_attribute_error(tmp_path, monkeypatch):
    bin_file = tmp_path / "pico_limbo"
    bin_file.write_text("elf-binary", encoding="utf-8")
    monkeypatch.setattr(picolimbo, "LOCAL_OVERRIDE", str(bin_file))

    lobby_dir = tmp_path / "auth-lobby"
    session_file = tmp_path / "auth" / "sessions.db"
    monkeypatch.setattr(auth_lobby, "AUTH_LOBBY_DIR", lobby_dir)
    monkeypatch.setattr(auth_lobby, "SESSION_FILE", session_file)

    class FakeStdout:
        def __init__(self, lines):
            self._lines = list(lines)

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._lines:
                raise StopAsyncIteration
            return self._lines.pop(0)

    class FakeProc:
        def __init__(self):
            self.returncode = None
            self.stdout = FakeStdout([b"\x1b[31mERROR\x1b[0m Failed to load configuration: missing field\n"])

        def terminate(self):
            if self.returncode is None:
                self.returncode = -15

        async def wait(self):
            return self.returncode

    fake_proc = FakeProc()
    lobby = auth_lobby.AuthLobby(manager=None)

    async def fake_exec(*args, **kwargs):
        return fake_proc

    async def fake_open_connection(host, port):
        fake_proc.returncode = 1
        lobby.proc = None
        raise ConnectionRefusedError

    orig_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(asyncio, "open_connection", fake_open_connection)
    monkeypatch.setattr(asyncio, "sleep", lambda _: orig_sleep(0))

    async def scenario():
        await lobby.start()
        assert not lobby.running
        assert lobby.proc is None
        assert lobby._watch_task is None
        assert lobby.error is not None
        assert "PicoLimbo lobby zakończyło pracę przed rozpoczęciem nasłuchiwania" in lobby.error
        assert "missing field" in lobby.error
        assert "NoneType" not in lobby.error
        assert "\x1b" not in lobby.error
        assert "[31m" not in lobby.error
        await lobby.stop()

    asyncio.run(scenario())
