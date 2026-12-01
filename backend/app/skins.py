"""SkinsRestorer: skins for players on offline-mode (non-premium) servers.

On an offline-mode server Minecraft shows every player as Steve/Alex. SkinsRestorer looks up the
Minecraft Java account with the player's name and gives the player that account's skin; players
without such an account keep a default skin and can pick one themselves (``/skin set <name>``,
``/skin url <link>``). Its default settings already do this, so the panel only installs, updates and
switches it on or off (plugin on Paper/Purpur, mod on Fabric/Quilt/NeoForge – no Forge build).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import re
import uuid as uuidlib
from pathlib import Path
from typing import TYPE_CHECKING, Optional
from urllib.parse import urlparse

from .managedjar import ManagedJar

if TYPE_CHECKING:
    from .manager import ServerInstance

SKINSRESTORER = ManagedJar(
    "skinsrestorer", "SkinsRestorer", "TsLS8Py5", r"^SkinsRestorer(?:-Mod-(?:Fabric|NeoForge))?(?:-\d[\w.\-+]*)?\.jar$",
    {"paper": ["paper"], "purpur": ["paper"], "fabric": ["fabric"], "quilt": ["fabric"], "neoforge": ["neoforge"]},
    fallback="plugin")


def supported(inst: "ServerInstance") -> bool:
    return SKINSRESTORER.engine_supported(inst)


def unsupported_reason(inst: "ServerInstance") -> Optional[str]:
    if supported(inst):
        return None
    if inst.cfg.type in ("vanilla", "custom"):
        return "Wymaga silnika z pluginami lub modami (Paper, Purpur, Fabric, Quilt, NeoForge)."
    if inst.cfg.type == "forge":
        return "SkinsRestorer nie ma wersji dla Forge – użyj NeoForge, Fabric albo Paper."
    return "Ten silnik nie jest obsługiwany."


def enabled(inst: "ServerInstance") -> bool:
    return bool(getattr(inst.cfg, "skins_enabled", False))


async def prepare(inst: "ServerInstance", refresh: bool = False) -> Optional[dict]:
    """Before a start (or when switched): install/update SkinsRestorer, or keep its jar disabled."""
    if enabled(inst) and supported(inst):
        return await SKINSRESTORER.ensure(inst, refresh=refresh)
    await asyncio.to_thread(SKINSRESTORER.disable, inst)
    return None


async def state(inst: "ServerInstance", refresh: bool = False) -> dict:
    ok = supported(inst)
    out = {"enabled": enabled(inst), "supported": ok, "reason": unsupported_reason(inst),
           "kind": "plugin" if inst.cfg.type in ("paper", "purpur") else "mod",
           "online_mode": bool(getattr(inst, "online_mode", False)), "restart_required": False}
    if ok:
        out.update(await SKINSRESTORER.status(inst, refresh=refresh))
    return out


# ====================================================================== player heads with SkinsRestorer skins
#
# The panel and the public page draw player heads. Without SkinsRestorer they come from mc-heads.net by
# name – that is also what SkinsRestorer shows by default (the skin of the Java account with the same
# name). When a player picked another skin (/skin set, /skin url, a custom skin), SkinsRestorer keeps
# it in its file storage: players/<uuid>.player names the skin, skins/<…> holds its Mojang texture.

_SR_DIRS = ("plugins/SkinsRestorer", "config/skinsrestorer", "config/SkinsRestorer", "skinsrestorer")
_TEXTURE_HOSTS = ("textures.minecraft.net",)
_HEAD_CACHE: dict[tuple[str, int], bytes] = {}
_HEAD_CACHE_MAX = 512
HEAD_NAME_RE = re.compile(r"^\.?[A-Za-z0-9_ ]{1,32}$")  # Java names; Bedrock (Geyser) names may start with "."


def sr_data_dir(server_dir: Path) -> Optional[Path]:
    for rel in _SR_DIRS:
        d = Path(server_dir) / rel
        if (d / "players").is_dir():
            return d
    return None


def _read_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _texture_from_value(value: str) -> Optional[str]:
    try:
        payload = json.loads(base64.b64decode(value + "=" * (-len(value) % 4)).decode("utf-8"))
        url = payload["textures"]["SKIN"]["url"]
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        return None
    host = urlparse(url).hostname or ""
    return url.replace("http://", "https://", 1) if host in _TEXTURE_HOSTS else None


def skin_texture_url(server_dir: Path, player_uuid: str) -> Optional[str]:
    """Texture URL of the skin SkinsRestorer gives this player, or None (no SkinsRestorer / no own skin)."""
    d = sr_data_dir(server_dir)
    if not d:
        return None
    try:
        uid = str(uuidlib.UUID(str(player_uuid)))
    except ValueError:
        return None
    player = _read_json(d / "players" / f"{uid}.player")
    ident = (player or {}).get("skinIdentifier") or {}
    kind = str(ident.get("type") or ident.get("skinType") or "").upper()
    ident_value = str(ident.get("identifier") or "")
    if not ident_value:
        return None
    skins = d / "skins"
    files: list[Path] = []
    if kind == "PLAYER":
        try:
            files = [skins / f"{uuidlib.UUID(ident_value)}.playerskin"]
        except ValueError:
            return None
    elif kind == "CUSTOM":
        if "/" in ident_value or "\\" in ident_value or ".." in ident_value:
            return None
        files = [skins / f"{ident_value.lower()}.customskin"]
    elif kind == "URL":
        digest = hashlib.sha256(ident_value.encode("utf-8")).hexdigest()
        variant = ident.get("skinVariant")
        files = ([skins / f"{digest}_{variant}.urlskin"] if variant else []) + sorted(skins.glob(f"{digest}_*.urlskin"))
    for f in files:
        data = _read_json(f)
        if data and isinstance(data.get("value"), str):
            return _texture_from_value(data["value"])
    return None


def render_head(skin_png: bytes, size: int) -> bytes:
    """The face (with the hat layer) of a Minecraft skin, scaled up without blurring."""
    from PIL import Image
    skin = Image.open(io.BytesIO(skin_png)).convert("RGBA")
    face = skin.crop((8, 8, 16, 16))
    hat = skin.crop((40, 8, 48, 16))
    # Like Minecraft: a hat layer without any transparent pixel (common in old 64×32 skins, which filled
    # unused areas with black) is not drawn.
    if hat.getextrema()[3][0] < 255:
        face.alpha_composite(hat)
    out = io.BytesIO()
    face.resize((size, size), Image.NEAREST).save(out, "PNG")
    return out.getvalue()


async def head_png(inst: "ServerInstance", name: str, size: int) -> Optional[bytes]:
    """PNG head of the skin SkinsRestorer set for this player, or None to fall back to mc-heads.net."""
    from . import net
    from .config import CACHE_DIR
    from .players import offline_uuid
    known = (inst.players_store.data.get("known") or {}).get(name.lower()) or {}
    uid = known.get("uuid") or (None if getattr(inst, "online_mode", True) else offline_uuid(name))
    if not uid:
        return None
    url = await asyncio.to_thread(skin_texture_url, inst.dir, uid)
    if not url:
        return None
    key = (url, size)
    if key in _HEAD_CACHE:
        return _HEAD_CACHE[key]
    cached = CACHE_DIR / "skins" / (hashlib.sha1(url.encode()).hexdigest() + ".png")
    if not cached.is_file():
        await net.download(url, cached)
    png = await asyncio.to_thread(render_head, cached.read_bytes(), size)
    if len(_HEAD_CACHE) >= _HEAD_CACHE_MAX:
        _HEAD_CACHE.pop(next(iter(_HEAD_CACHE)))
    _HEAD_CACHE[key] = png
    return png
