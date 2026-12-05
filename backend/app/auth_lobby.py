"""Hidden, minimal PicoLimbo authentication server."""
from __future__ import annotations

import asyncio
from collections import deque
import contextlib
import json
import logging
from pathlib import Path
import re
from typing import TYPE_CHECKING

from . import picolimbo
from .auth_sessions import SESSION_FILE
from .config import AUTH_LOBBY_DIR, AUTH_LOBBY_PORT

if TYPE_CHECKING:
    from .manager import Manager

log = logging.getLogger("varden.auth_lobby")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

_LOBBY_TEXTS = {
    "pl": {
        "welcome_message": (
            "<dark_gray><strikethrough>----------------------------------------</strikethrough></dark_gray>\n"
            "  <green><bold>Varden</bold></green> <dark_gray>»</dark_gray> <white><bold>Wymagane logowanie</bold></white>\n\n"
            "  <gray>Masz już konto? Zaloguj się:</gray>\n"
            "  <yellow><bold>  /login [hasło]</bold></yellow>\n\n"
            "  <gray>Nowy gracz? Zarejestruj się (min. 6 znaków):</gray>\n"
            "  <aqua><bold>  /register [hasło] [powtórz]</bold></aqua>\n\n"
            "  <dark_gray>Po zalogowaniu połącz się ponownie z serwerem.</dark_gray>\n"
            "<dark_gray><strikethrough>----------------------------------------</strikethrough></dark_gray>"
        ),
        "action_bar": "<yellow>/login [hasło]</yellow> <dark_gray>|</dark_gray> <aqua>/register [hasło] [powtórz]</aqua>",
        "title": "<green><bold>» AUTORYZACJA «</bold></green>",
        "subtitle": "<gray>Wpisz </gray><yellow>/login [hasło]</yellow> <dark_gray>•</dark_gray> <aqua>/register [hasło] [powtórz]</aqua>",
        "boss_bar_title": (
            "<white><bold>Varden</bold></white> <dark_gray>|</dark_gray> "
            "<gray>Otwórz czat (</gray><white>T</white><gray>) i wpisz </gray>"
            "<yellow>/login</yellow> <gray>lub</gray> <aqua>/register</aqua>"
        ),
        "tab_header": "\n<green><bold>Varden</bold></green>\n<gray>Lobby autoryzacji</gray>\n",
        "tab_footer": "\n<yellow>/login [hasło]</yellow> <dark_gray>|</dark_gray> <aqua>/register [hasło] [powtórz]</aqua>\n",
    },
    "en": {
        "welcome_message": (
            "<dark_gray><strikethrough>----------------------------------------</strikethrough></dark_gray>\n"
            "  <green><bold>Varden</bold></green> <dark_gray>»</dark_gray> <white><bold>Login required</bold></white>\n\n"
            "  <gray>Already have an account? Log in:</gray>\n"
            "  <yellow><bold>  /login [password]</bold></yellow>\n\n"
            "  <gray>New here? Create an account (min. 6 chars):</gray>\n"
            "  <aqua><bold>  /register [password] [repeat]</bold></aqua>\n\n"
            "  <dark_gray>After logging in, reconnect to enter the server.</dark_gray>\n"
            "<dark_gray><strikethrough>----------------------------------------</strikethrough></dark_gray>"
        ),
        "action_bar": "<yellow>/login [password]</yellow> <dark_gray>|</dark_gray> <aqua>/register [password] [repeat]</aqua>",
        "title": "<green><bold>» AUTHENTICATION «</bold></green>",
        "subtitle": "<gray>Type </gray><yellow>/login [password]</yellow> <dark_gray>•</dark_gray> <aqua>/register [password] [repeat]</aqua>",
        "boss_bar_title": (
            "<white><bold>Varden</bold></white> <dark_gray>|</dark_gray> "
            "<gray>Open chat (</gray><white>T</white><gray>) and type </gray>"
            "<yellow>/login</yellow> <gray>or</gray> <aqua>/register</aqua>"
        ),
        "tab_header": "\n<green><bold>Varden</bold></green>\n<gray>Authentication lobby</gray>\n",
        "tab_footer": "\n<yellow>/login [password]</yellow> <dark_gray>|</dark_gray> <aqua>/register [password] [repeat]</aqua>\n",
    },
}


def _toml_str(value: str) -> str:
    """Serialize a Python string as a valid TOML basic string."""
    return json.dumps(value, ensure_ascii=False)


def render_server_toml(port: int, language: str = "pl") -> str:
    """Render PicoLimbo server.toml for a starry void authentication lobby."""
    lang = "en" if language == "en" else "pl"
    texts = _LOBBY_TEXTS[lang]
    return (
        f'bind = "127.0.0.1:{int(port)}"\n'
        f'welcome_message = {_toml_str(texts["welcome_message"])}\n'
        f'action_bar = {_toml_str(texts["action_bar"])}\n'
        'default_game_mode = "spectator"\n'
        'fetch_player_skins = false\n'
        '\n'
        '[connection]\n'
        'keep_alive_interval_seconds = 15\n'
        'allow_unsupported_versions = true\n'
        '\n'
        '[world]\n'
        'dimension = "overworld"\n'
        'spawn_position = [0.5, 320.0, 0.5]\n'
        'spawn_rotation = [0.0, 0.0]\n'
        'time = "midnight"\n'
        '\n'
        '[world.boundaries]\n'
        'enabled = true\n'
        'min_y = 200\n'
        'teleport_message = ""\n'
        '\n'
        '[world.experimental]\n'
        'schematic_file = ""\n'
        'view_distance = 2\n'
        'lock_time = true\n'
        '\n'
        '[fly]\n'
        'allow_flight = false\n'
        'flying = true\n'
        'flying_speed = 0.0\n'
        '\n'
        '[commands]\n'
        'spawn = ""\n'
        'fly = ""\n'
        'fly_speed = ""\n'
        'transfer = ""\n'
        '\n'
        '[title]\n'
        'enabled = true\n'
        f'title = {_toml_str(texts["title"])}\n'
        f'subtitle = {_toml_str(texts["subtitle"])}\n'
        'fade_in = 10\n'
        'stay = 1000000\n'
        'fade_out = 10\n'
        '\n'
        '[boss_bar]\n'
        'enabled = true\n'
        f'title = {_toml_str(texts["boss_bar_title"])}\n'
        'health = 1.0\n'
        'color = "green"\n'
        'division = 0\n'
        '\n'
        '[tab_list]\n'
        'enabled = true\n'
        'player_listed = false\n'
        f'header = {_toml_str(texts["tab_header"])}\n'
        f'footer = {_toml_str(texts["tab_footer"])}\n'
        '\n'
        '[forwarding]\n'
        'method = "NONE"\n'
    )


class AuthLobby:
    def __init__(self, manager: "Manager"):
        self.m = manager
        self.dir = AUTH_LOBBY_DIR
        self.port = AUTH_LOBBY_PORT
        self.proc: asyncio.subprocess.Process | None = None
        self.error: str | None = None
        self.ready = False
        self._log_task: asyncio.Task | None = None
        self._watch_task: asyncio.Task | None = None
        self._cleanup_task: asyncio.Task | None = None
        self.binary: Path | None = None

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None and self.ready

    def picolimbo_status(self) -> dict:
        return picolimbo.status()

    def _log(self, text: str) -> None:
        # Keep the lobby intentionally quiet; its console is not exposed as a
        # normal user server, but startup failures remain visible in panel logs.
        if self.error:
            self.error = f"{self.error}\n{text}"[-2000:]

    def _language(self) -> str:
        lang = getattr(getattr(self.m, "settings", None), "default_language", None)
        return "en" if lang == "en" else "pl"

    async def _ensure(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.binary = picolimbo.binary()
        (self.dir / "server.toml").write_text(
            render_server_toml(self.port, self._language()),
            encoding="utf-8",
        )
        SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        SESSION_FILE.touch(exist_ok=True)

    async def _exit_error(self, log_task: asyncio.Task | None, recent: deque[str]) -> str:
        """Build a startup failure message including recent PicoLimbo output."""
        if log_task is not None and not log_task.done():
            with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(log_task), 0.2)
        base = "PicoLimbo lobby zakończyło pracę przed rozpoczęciem nasłuchiwania"
        if not recent:
            return base
        detail = "\n".join(recent)[-1000:]
        return f"{base}:\n{detail}"

    async def start(self) -> None:
        if self.running:
            return
        if self._cleanup_task is None and any((self.dir / name).exists() for name in picolimbo._LEGACY_DIRS):
            self._cleanup_task = asyncio.create_task(
                asyncio.to_thread(picolimbo.cleanup_legacy_data, self.dir),
                name="picolimbo-cleanup",
            )
        proc: asyncio.subprocess.Process | None = None
        log_task: asyncio.Task | None = None
        recent: deque[str] = deque(maxlen=12)
        try:
            await self._ensure()
            if self._log_task is not None and not self._log_task.done():
                self._log_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._log_task
            proc = await asyncio.create_subprocess_exec(
                str(self.binary),
                cwd=str(self.dir), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
            self.proc = proc
            self.error = None
            self.ready = False
            log_task = asyncio.create_task(self._read_output(proc, recent), name="picolimbo-auth-log")
            self._log_task = log_task
            for _ in range(360):
                if proc.returncode is not None:
                    raise RuntimeError(await self._exit_error(log_task, recent))
                if self.proc is not proc:
                    return
                try:
                    reader, writer = await asyncio.wait_for(
                        asyncio.open_connection("127.0.0.1", self.port), 0.25)
                    writer.close()
                    await writer.wait_closed()
                    if self.proc is not proc:
                        return
                    self.ready = True
                    break
                except (OSError, asyncio.TimeoutError):
                    await asyncio.sleep(0.25)
            if not self.ready:
                if proc.returncode is not None:
                    raise RuntimeError(await self._exit_error(log_task, recent))
                raise RuntimeError("PicoLimbo lobby nie zaczęło nasłuchiwać w ciągu 90 sekund")
            if self._watch_task is None or self._watch_task.done():
                self._watch_task = asyncio.create_task(self._watch(), name="auth-lobby-watch")
        except picolimbo.PicoLimboError as exc:
            self.error = str(exc)
            self.ready = False
            if self.proc is proc:
                self.proc = None
            log.warning("Authentication lobby unavailable: %s", exc)
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
            self.ready = False
            log.exception("Authentication lobby failed to start")
            if log_task is not None and self._log_task is log_task:
                if not log_task.done():
                    log_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await log_task
                self._log_task = None
            if proc is not None and self.proc is proc:
                self.proc = None
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.terminate()
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(proc.wait(), 5)

    async def stop(self) -> None:
        if self._cleanup_task is not None:
            if not self._cleanup_task.done():
                self._cleanup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._cleanup_task
            self._cleanup_task = None
        await self._stop_process()

    async def reload(self) -> None:
        """Restart the running lobby so updated configuration takes effect."""
        await self._stop_process()
        await self.start()

    async def _stop_process(self) -> None:
        if self._log_task:
            self._log_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._log_task
            self._log_task = None
        if self._watch_task:
            self._watch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watch_task
            self._watch_task = None
        proc, self.proc = self.proc, None
        self.ready = False
        if proc and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), 10)

    async def _watch(self) -> None:
        while True:
            proc = self.proc
            if proc is None:
                return
            await proc.wait()
            if self.proc is not proc:
                return
            self.proc = None
            self.ready = False
            self.error = "Lobby autoryzacji zakończyło pracę – ponawianie za 5 s"
            await asyncio.sleep(5)
            await self.start()

    async def _read_output(
        self,
        proc: asyncio.subprocess.Process | None = None,
        recent: deque[str] | None = None,
    ) -> None:
        target = proc if proc is not None else self.proc
        if not target or not target.stdout:
            return
        try:
            async for raw in target.stdout:
                text = _ANSI_RE.sub("", raw.decode("utf-8", "replace")).strip()
                if text:
                    if recent is not None:
                        recent.append(text)
                    log.info("[PicoLimbo] %s", text)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Reading PicoLimbo output failed")

    def touch(self, name: str, ip: str) -> None:
        from .auth_sessions import touch
        touch(name, ip)
