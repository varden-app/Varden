"""Per-player statistics derived from the server logs and world stats files.

Vanilla writes every death broadcast to the log, including environmental causes (falling, lava,
drowning, anvil, etc.) that are omitted from ``stats/<uuid>.json``. Since 1.13 every engine also
writes per-player ``<uuid>.json`` into ``<level-name>/stats``; that file provides mobs, blocks
and items on the public page.

Each rotated log file is analyzed once and persisted in ``CACHE_DIR/logdeaths`` so panel
restarts and page refreshes never re-scan old archives; ``latest.log`` is read incrementally by
byte offset and file-head hash.
"""
from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import os
import re
import threading
import time
import uuid as uuidlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

from .config import CACHE_DIR

if TYPE_CHECKING:
    from .manager import ServerInstance

LOG_CACHE_SCHEMA = 1
HEAD_FINGERPRINT_BYTES = 512

# "2026-11-19-3.log" / "2026-11-19-3.log.gz" – Minecraft's rotated logs. debug.log and
# other files in logs/ are deliberately ignored (they can repeat the same lines).
_ROTATED_LOG = re.compile(r"^(\d{4})-(\d{2})-(\d{2})-(\d+)\.log(?:\.gz)?$", re.I)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_MC_CODE = re.compile(r"§(?:#[0-9A-Fa-f]{6}|[Xx](?:§[0-9A-Fa-f]){6}|[0-9A-FK-ORXa-fk-orx])")
_SYSTEM_PREFIX = re.compile(r"^(?:\[Not Secure\]\s*|System chat:\s*)+")
_BRACKET_PREFIX = re.compile(r"^(?:\[[^\]]*\]\s*)+")
_TRUNCATED_PREFIX = re.compile(r"^Actually, message was too long to deliver fully\. Sorry! Here's stripped version:\s*")
_NON_INFO_HEADER = re.compile(r"(?:^|[/\s\[])(?:WARN(?:ING)?|ERROR|FATAL|SEVERE|DEBUG|TRACE)\](?:\s|$)", re.I)
_CHAT_HEADER = re.compile(r"Async Chat Thread", re.I)

# Statistics files are named after the player's UUID, and "UUID of player X is ..." is logged
# on every join (premium and offline mode alike).
_UUID_FILE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_LOG_UUID = re.compile(r"UUID of player (\S+) is ([0-9a-fA-F-]{32,36})")
_VERSION = re.compile(r"^\s*(\d+)\.(\d+)")

# Vanilla names the victim first, e.g. "Steve was slain by Zombie", "Alex drowned".
_VICTIM = re.compile(r"^(?P<name>[^\s:<>[\]*/()\"']{1,32})\s+(?P<rest>\S.*)$")

# Specific environmental & non-mob death causes (ordered before generic / entity-kill patterns).
_CAUSE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (cause_id, re.compile(pattern, re.I))
    for cause_id, pattern in (
        ("cause:bad_respawn_point", r"^(?:was|got|has\s+been)\s+killed\s+by\s+\[Intentional\s+Game\s+Design\]"),
        ("cause:anvil", r"^(?:was|got|has\s+been)\s+squashed\s+by\s+a\s+falling\s+anvil\b"),
        ("cause:falling_block", r"^(?:was|got|has\s+been)\s+squashed\s+by\s+a\s+falling\s+block\b"),
        ("cause:cramming", r"^(?:was|got|has\s+been)\s+(?:squished\s+too\s+much|squashed\s+too\s+much|crushed\s+overmuch)\b"),
        ("cause:stalactite", r"^(?:was|got|has\s+been)\s+skewered\s+by\s+a\s+falling\s+stalactite\b"),
        ("cause:stalagmite", r"^(?:was|got|has\s+been)\s+impaled\s+on\s+a\s+stalagmite\b"),
        ("cause:sweet_berry_bush", r"^(?:was|got|has\s+been)\s+poked\s+to\s+death\s+by\s+a\s+sweet\s+berry\s+bush\b"),
        ("cause:cactus", r"^(?:(?:was|got|has\s+been)\s+pricked\s+to\s+death|walked\s+into\s+a\s+cactus)\b"),
        ("cause:out_of_world", r"^(?:fell\s+out\s+of\s+the\s+world|didn't\s+want\s+to\s+live\s+in\s+the\s+same\s+world\s+as|(?:was|got|has\s+been)\s+knocked\s+into\s+the\s+void)\b"),
        ("cause:outside_border", r"^(?:left\s+the\s+confines\s+of\s+this\s+world|walked\s+into\s+the\s+world\s+border)\b"),
        ("cause:fall", r"^(?:hit\s+the\s+ground\s+too\s+hard|(?:was|got|has\s+been)\s+doomed\s+to\s+fall|fell\s+(?:from\s+a\s+high\s+place|off\b|while\s+climbing|out\s+of\s+the\s+water|too\s+far\b)|death\.fell\.accident\.water)\b"),
        ("cause:fly_into_wall", r"^experienced\s+kinetic\s+energy\b"),
        ("cause:lava", r"^(?:tried\s+to\s+swim\s+in\s+lava|walked\s+into\s+lava)\b"),
        ("cause:hot_floor", r"^(?:discovered\s+(?:the\s+)?floor\s+was\s+lava|walked\s+into\s+(?:the\s+)?danger\s+zone)\b"),
        ("cause:fire", r"^(?:went\s+up\s+in\s+flames|walked\s+into\s+fire|burn(?:ed|t)\s+to\s+death|(?:was|got|has\s+been)\s+burn(?:ed|t)\s+to\s+a\s+crisp)\b"),
        ("cause:drown", r"^drowned\b"),
        ("cause:in_wall", r"^suffocated\s+in\s+a\s+wall\b"),
        ("cause:freeze", r"^(?:froze\s+to\s+death|(?:was|got|has\s+been)\s+frozen\s+to\s+death)\b"),
        ("cause:starve", r"^starved\s+to\s+death\b"),
        ("cause:lightning", r"^(?:was|got|has\s+been)\s+struck\s+by\s+lightning\b"),
        ("cause:explosion", r"^blew\s+up\b"),
        ("cause:fireworks", r"^went\s+off\s+with\s+a\s+bang\b"),
        ("cause:wither", r"^withered\s+away\b"),
        ("cause:magic", r"^(?:was|got|has\s+been)\s+killed\s+by\s+(?:even\s+more\s+)?magic\b"),
        ("cause:dragon_breath", r"^(?:was|got|has\s+been)\s+roasted\s+in\s+dragon(?:'s)?\s+breath\b"),
        ("cause:dryout", r"^died\s+from\s+dehydration\b"),
        ("cause:generic", r"^(?:(?:died|has\s+died)(?:\s+because\s+of\s+\S.*)?|(?:was|got|has\s+been)\s+killed(?:\s+whil(?:st|e)\s+fighting\s+\S.*)?)$"),
    )
)

# Direct combat/entity kills (counted in total deaths here; per-entity breakdown comes from stats/*.json).
_ENTITY_DEATH_RE = re.compile(
    r"^(?:was|got|has\s+been)\s+(?:"
    r"slain|shot|killed|blown\s+up|fireballed|pummeled|impaled|smashed|speared|"
    r"stung|obliterated|squashed|skewered|poked|spit\s+on|slobbered\s+on|"
    r"doused\s+in|exploded|murdered|assassinated|eliminated"
    r")\b",
    re.I,
)

# resolved logs/ path -> persistent analysis state {"schema": 1, "files": {...}}
_mem_cache: dict[str, dict] = {}
_cache_lock = threading.Lock()


def clear_cache() -> None:
    """Drop the in-memory log analysis cache (disk cache files remain intact)."""
    with _cache_lock:
        _mem_cache.clear()


def forget(server_dir: Path) -> None:
    """Drop both in-memory and persistent on-disk log analysis cache for a server."""
    logs = (Path(server_dir) / "logs").resolve()
    key = str(logs)
    cache_file = _cache_file_for(logs)
    with _cache_lock:
        _mem_cache.pop(key, None)
        with contextlib.suppress(OSError):
            cache_file.unlink()


def classify_death(rest: str) -> str | None:
    """Return a canonical `cause:*` id, `'entity'` for direct mob/player kills, or None."""
    for cause_id, pattern in _CAUSE_PATTERNS:
        if pattern.match(rest):
            return cause_id
    if _ENTITY_DEATH_RE.match(rest):
        return "entity"
    return None


def _parse_line(
    raw: bytes,
    totals: dict[str, int],
    causes: dict[str, dict[str, int]],
    uuids: dict[str, list],
) -> None:
    line = raw.decode("utf-8", "replace").rstrip("\r\n")
    if um := _LOG_UUID.search(line):
        canonical = _norm_uuid(um.group(2))
        if canonical:
            pname = um.group(1)
            prev = uuids.get(canonical)
            lowers = set(prev[1]) if prev else set()
            lowers.add(pname.lower())
            uuids[canonical] = [pname, sorted(lowers)]
        return

    if "]: " in line:
        header, body = line.split("]: ", 1)
        if _NON_INFO_HEADER.search(header + "]") or _CHAT_HEADER.search(header):
            return
        line = body

    line = _ANSI.sub("", line)
    line = _MC_CODE.sub("", line)
    line = _SYSTEM_PREFIX.sub("", line)
    line = _BRACKET_PREFIX.sub("", line)
    line = _TRUNCATED_PREFIX.sub("", line).strip()
    if not line or line.startswith("<") or line.startswith("* "):
        return

    m = _VICTIM.match(line)
    if not m:
        return
    kind = classify_death(m.group("rest"))
    if kind is None:
        return

    name = m.group("name").lower()
    totals[name] = totals.get(name, 0) + 1
    if kind.startswith("cause:"):
        bucket = causes.setdefault(name, {})
        bucket[kind] = bucket.get(kind, 0) + 1


def _cache_file_for(logs: Path) -> Path:
    digest = hashlib.sha1(str(logs.resolve()).encode("utf-8")).hexdigest()[:20]
    return CACHE_DIR / "logdeaths" / f"{digest}.json"


def _load_disk_state(cache_file: Path) -> dict:
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("schema") == LOG_CACHE_SCHEMA and isinstance(data.get("files"), dict):
            return {"schema": LOG_CACHE_SCHEMA, "files": data["files"]}
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        pass
    return {"schema": LOG_CACHE_SCHEMA, "files": {}}


def _save_disk_state(cache_file: Path, state: dict) -> None:
    payload = json.dumps(
        {"schema": LOG_CACHE_SCHEMA, "files": state["files"]},
        separators=(",", ":"),
    )
    with contextlib.suppress(OSError):
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_file.with_name(f".{cache_file.name}.{threading.get_ident()}.tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, cache_file)


def _rotated_sort_key(path: Path) -> tuple[int, int, int, int, str]:
    m = _ROTATED_LOG.match(path.name)
    if not m:
        return (0, 0, 0, 0, path.name)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), path.name)


def _parse_latest(path: Path, st, cached: dict | None) -> tuple[dict, bool]:
    """Read only unread complete lines of latest.log, verifying file head hasn't changed."""
    if cached and cached.get("size") == st.st_size and cached.get("mtime_ns") == st.st_mtime_ns:
        return cached, False

    old_offset = int(cached.get("offset", 0)) if cached else -1
    old_head_len = int(cached.get("head_len", 0)) if cached else 0
    old_head_sha1 = str(cached.get("head_sha1", "")) if cached else ""

    with path.open("rb") as fh:
        resumable = False
        if cached is not None and 0 <= old_offset <= st.st_size:
            if old_offset == 0:
                resumable = True
            elif old_head_len > 0:
                resumable = hashlib.sha1(fh.read(old_head_len)).hexdigest() == old_head_sha1

        if resumable and cached is not None:
            totals = {k: int(v) for k, v in (cached.get("totals") or {}).items()}
            causes = {
                k: {ck: int(cv) for ck, cv in v.items()}
                for k, v in (cached.get("causes") or {}).items()
            }
            uuids = {
                uid: [val[0], list(val[1])]
                for uid, val in (cached.get("uuids") or {}).items()
            }
            start = old_offset
        else:
            totals = {}
            causes = {}
            uuids = {}
            start = 0

        fh.seek(start)
        offset = start
        for raw in fh:
            if not raw.endswith(b"\n"):
                break
            offset = fh.tell()
            _parse_line(raw, totals, causes, uuids)

        head_len = min(offset, HEAD_FINGERPRINT_BYTES)
        if resumable and cached is not None and old_head_len == HEAD_FINGERPRINT_BYTES:
            head_sha1 = old_head_sha1
        elif head_len > 0:
            fh.seek(0)
            head_sha1 = hashlib.sha1(fh.read(head_len)).hexdigest()
        else:
            head_sha1 = ""

    entry = {
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "offset": offset,
        "head_len": head_len,
        "head_sha1": head_sha1,
        "totals": totals,
        "causes": causes,
        "uuids": uuids,
    }
    changed = (
        not resumable
        or cached is None
        or offset != old_offset
        or cached.get("size") != st.st_size
        or cached.get("mtime_ns") != st.st_mtime_ns
    )
    return entry, changed


def _parse_rotated(path: Path, st, cached: dict | None) -> tuple[dict, bool]:
    if cached and cached.get("size") == st.st_size and cached.get("mtime_ns") == st.st_mtime_ns:
        return cached, False
    totals: dict[str, int] = {}
    causes: dict[str, dict[str, int]] = {}
    uuids: dict[str, list] = {}
    opener = gzip.open if path.name.lower().endswith(".gz") else open
    with opener(path, "rb") as fh:
        for raw in fh:
            _parse_line(raw, totals, causes, uuids)
    return {
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "totals": totals,
        "causes": causes,
        "uuids": uuids,
    }, True


def _analyze_logs(logs: Path) -> dict:
    """Analyze rotated logs once and latest.log incrementally, persisting per-file summaries."""
    logs_resolved = logs.resolve()
    key = str(logs_resolved)
    cache_file = _cache_file_for(logs_resolved)
    try:
        all_files = [p for p in logs_resolved.iterdir() if p.name == "latest.log" or _ROTATED_LOG.match(p.name)]
    except OSError:
        return {"totals": {}, "causes": {}, "latest_names": {}, "aliases": {}}

    rotated = sorted((p for p in all_files if p.name != "latest.log"), key=_rotated_sort_key)
    ordered = rotated + [p for p in all_files if p.name == "latest.log"]
    alive = {p.name for p in ordered}

    with _cache_lock:
        state = _mem_cache.get(key)
        if state is None:
            state = _load_disk_state(cache_file)
            _mem_cache[key] = state
        files_state: dict[str, dict] = state["files"]
        dirty = False

        for stale in [name for name in files_state if name not in alive]:
            files_state.pop(stale, None)
            dirty = True

        ordered_entries: list[dict] = []
        for path in ordered:
            try:
                st = path.stat()
            except OSError:
                continue
            prev = files_state.get(path.name)
            try:
                if path.name == "latest.log":
                    entry, changed = _parse_latest(path, st, prev)
                else:
                    entry, changed = _parse_rotated(path, st, prev)
            except OSError:
                continue
            files_state[path.name] = entry
            if changed:
                dirty = True
            ordered_entries.append(entry)

        if dirty:
            _save_disk_state(cache_file, state)

        totals: dict[str, int] = {}
        causes: dict[str, dict[str, int]] = {}
        latest_names: dict[str, str] = {}
        aliases: dict[str, set[str]] = {}
        for entry in ordered_entries:
            for pname, cnt in (entry.get("totals") or {}).items():
                totals[pname] = totals.get(pname, 0) + int(cnt)
            for pname, cmap in (entry.get("causes") or {}).items():
                bucket = causes.setdefault(pname, {})
                for cause_id, cnt in cmap.items():
                    bucket[cause_id] = bucket.get(cause_id, 0) + int(cnt)
            for uid, pair in (entry.get("uuids") or {}).items():
                if not (isinstance(pair, list) and len(pair) == 2):
                    continue
                latest_name, lower_list = pair
                if isinstance(latest_name, str) and latest_name:
                    latest_names[uid] = latest_name
                aset = aliases.setdefault(uid, set())
                for lower_name in lower_list or ():
                    if isinstance(lower_name, str) and lower_name:
                        aset.add(lower_name)

        return {"totals": totals, "causes": causes, "latest_names": latest_names, "aliases": aliases}


def _current_owners(log_data: dict, known: dict[str, dict]) -> dict[str, str]:
    owners: dict[str, str] = {latest.lower(): uid for uid, latest in log_data["latest_names"].items()}
    for entry in known.values():
        uid = _norm_uuid(entry.get("uuid"))
        ename = entry.get("name")
        if uid and isinstance(ename, str) and ename.strip():
            owners[ename.strip().lower()] = uid
    return owners


def death_counts(inst: "ServerInstance", known: dict[str, dict], online: Iterable[str]) -> dict[str, int]:
    """Deaths per lowercase player key, counted from the logs available on disk."""
    log_data = _analyze_logs(Path(inst.dir) / "logs")
    totals = log_data["totals"]
    aliases_by_uid = log_data["aliases"]
    owners = _current_owners(log_data, known)
    counts: dict[str, int] = {}
    for key, entry in known.items():
        uid = _norm_uuid(entry.get("uuid"))
        nick = str(entry.get("name") or key).lower()
        nicks = {nick}
        if uid:
            for alias in aliases_by_uid.get(uid, set()):
                if owners.get(alias) in (None, uid):
                    nicks.add(alias)
        counts[key] = sum(totals.get(n, 0) for n in nicks)
    for name in online:
        key = name.lower()
        counts.setdefault(key, totals.get(key, 0))
    return counts


# ====================================================================== world statistics (1.13+)

def supported(inst: "ServerInstance") -> bool:
    """Player statistics files exist since Minecraft 1.13.

    Unknown labels (snapshots, custom builds) are treated as modern – the files either exist
    and can be read, or the player simply has no statistics to show.
    """
    match = _VERSION.match(str(getattr(inst.cfg, "mc_version", "") or ""))
    if not match:
        return True
    major, minor = int(match.group(1)), int(match.group(2))
    return major > 1 or (major == 1 and minor >= 13)


def _norm_uuid(value: Any) -> str | None:
    try:
        return str(uuidlib.UUID(str(value).strip()))
    except (ValueError, AttributeError, TypeError):
        return None


def norm_uuid(value: Any) -> str | None:
    """Canonical dashed UUID (lowercase), or None for anything that is not a UUID."""
    return _norm_uuid(value)


def _read_json(path: Path, retries: int = 3, delay: float = 0.05) -> Any:
    """Read JSON that the server may be writing at the same moment (Windows locks it briefly)."""
    for attempt in range(retries):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, PermissionError, OSError, UnicodeDecodeError):
            if attempt == retries - 1:
                raise
            time.sleep(delay)


def level_name(inst: "ServerInstance") -> str:
    level = (inst.props().get("level-name") or "world").strip()
    return level or "world"


def stats_dirs(inst: "ServerInstance") -> list[Path]:
    """The main world's stats folder plus other worlds (Multiverse and similar plugins).

    Since Minecraft 26.1 player files moved under ``<world>/players/`` (stats -> players/stats);
    older versions keep them in ``<world>/stats``. The new layout wins when both exist so a
    migrated world is not counted twice.
    """
    root = Path(inst.dir)
    primary = root / level_name(inst)
    result: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        try:
            key = str(path.resolve())
        except OSError:
            key = str(path)
        if key not in seen:
            seen.add(key)
            result.append(path)

    for candidate in (primary / "players" / "stats", primary / "stats"):
        if candidate.is_dir():
            add(candidate)
            break
    try:
        for path in root.glob("*/players/stats"):
            if path.is_dir():
                add(path)
        for path in root.glob("*/stats"):
            if path.is_dir() and path.parent != primary:
                add(path)
    except OSError:
        pass
    return result


def _stats_files(inst: "ServerInstance", wanted: set[str] | None = None):
    """Yield (uuid, path, mtime) for every valid statistics file on disk."""
    for directory in stats_dirs(inst):
        try:
            files = list(directory.glob("*.json"))
        except OSError:
            continue
        for path in files:
            player_uuid = _norm_uuid(path.stem)
            if not player_uuid or not _UUID_FILE.match(path.stem):
                continue
            if wanted is not None and player_uuid not in wanted:
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            yield player_uuid, path, mtime


def _add_names(names: dict[str, str], uid: Any, name: Any) -> None:
    canonical = _norm_uuid(uid)
    if canonical and isinstance(name, str) and name.strip():
        names[canonical] = name.strip()


def _list_names(path: Path) -> list[dict]:
    try:
        data = _read_json(path)
        return data if isinstance(data, list) else []
    except (FileNotFoundError, json.JSONDecodeError, PermissionError, OSError, UnicodeDecodeError):
        return []


def _log_names(inst: "ServerInstance", wanted: set[str]) -> dict[str, str]:
    """Names of players who fell out of usercache, recovered from the cached log analysis."""
    if not wanted:
        return {}
    latest_names = _analyze_logs(Path(inst.dir) / "logs")["latest_names"]
    return {uid: name for uid, name in latest_names.items() if uid in wanted}


def uuid_names(inst: "ServerInstance", wanted: set[str] | None = None) -> dict[str, str]:
    """UUID -> nickname from the panel's own store and every cache Minecraft/Forge writes."""
    names: dict[str, str] = {}
    known = inst.players_store.data.get("known", {})
    for key, entry in known.items():
        _add_names(names, entry.get("uuid"), entry.get("name") or key)

    root = Path(inst.dir)
    for path in (root / "usercache.json",):
        for entry in _list_names(path):
            _add_names(names, entry.get("uuid"), entry.get("name"))
    for path in (root / "whitelist.json", root / "ops.json"):
        for entry in _list_names(path):
            _add_names(names, entry.get("uuid"), entry.get("name"))
    try:  # Forge/NeoForge: a flat {"uuid": "name"} dictionary
        cache = _read_json(root / "usernamecache.json")
        if isinstance(cache, dict):
            for uid, name in cache.items():
                _add_names(names, uid, name)
    except (FileNotFoundError, json.JSONDecodeError, PermissionError, OSError, UnicodeDecodeError):
        pass

    if wanted:
        missing = set(wanted) - set(names)
        if missing:
            names.update(_log_names(inst, missing))
    return names


def _merge_stats(target: dict[str, dict[str, int]], stats: dict) -> None:
    for category, values in stats.items():
        if not isinstance(values, dict):
            continue
        bucket = target.setdefault(str(category), {})
        for key, value in values.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                bucket[str(key)] = bucket.get(str(key), 0) + value


def _raw_stats(inst: "ServerInstance", wanted: set[str]) -> dict[str, dict]:
    """Merge per-player statistics from every world (Multiverse keeps one stats folder each)."""
    players: dict[str, dict] = {}
    for player_uuid, path, mtime in _stats_files(inst, wanted):
        try:
            raw = _read_json(path)
        except (json.JSONDecodeError, PermissionError, OSError):
            continue
        stats = raw.get("stats") if isinstance(raw, dict) else None
        if not isinstance(stats, dict):
            continue  # legacy flat JSON (< 1.13) – this feature needs the modern format
        entry = players.setdefault(player_uuid, {"stats": {}, "data_version": raw.get("DataVersion")})
        entry["mtime"] = max(entry.get("mtime", 0), mtime)
        _merge_stats(entry["stats"], stats)
    return players


TOP_LIMIT = 2000  # whole lists go to the page (it shows the top 8 and searches the rest); a sane cap


def _top(category: dict[str, int], limit: int = TOP_LIMIT) -> list[dict]:
    items = sorted(((k, v) for k, v in category.items() if isinstance(v, (int, float)) and not isinstance(v, bool)),
                   key=lambda kv: (-kv[1], kv[0]))
    return [{"id": key, "count": value} for key, value in items[:limit] if value]


# Keys of the summary numbers, matching PublicPageSettings.stats_tiles.
TILE_FIELDS = {
    "play_time": ("play_time_seconds", "play_time_hours"), "deaths": ("deaths",), "mob_kills": ("mob_kills",),
    "player_kills": ("player_kills",), "distance": ("distance_km",), "blocks_mined": ("blocks_mined",),
    "time_since_death": ("time_since_death_seconds",), "jumps": ("jumps",),
}


def filter_for_page(data: dict, tiles: dict[str, bool], sections: dict[str, bool]) -> dict:
    """Drop what the owner hid on the public page – hidden numbers are not sent at all."""
    out = dict(data)
    for tile, fields in TILE_FIELDS.items():
        if not tiles.get(tile, True):
            for field in fields:
                out.pop(field, None)
    out["top"] = {k: v for k, v in (data.get("top") or {}).items() if sections.get(k, True)}
    out["tiles"] = [t for t in TILE_FIELDS if tiles.get(t, True)]
    return out


def _normalize(
    stats: dict[str, dict[str, int]],
    *,
    log_causes: dict[str, int] | None = None,
    log_deaths: int = 0,
) -> dict:
    custom = stats.get("minecraft:custom", {})

    def value(key: str) -> int:
        raw = custom.get(key, 0)
        return int(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else 0

    play_ticks = custom.get("minecraft:play_time", custom.get("minecraft:play_one_minute", 0))
    play_ticks = int(play_ticks) if isinstance(play_ticks, (int, float)) and not isinstance(play_ticks, bool) else 0
    distance_cm = sum(v for key, v in custom.items()
                      if key.endswith("_one_cm") and isinstance(v, (int, float)) and not isinstance(v, bool))

    mined = stats.get("minecraft:mined", {})
    crafted = stats.get("minecraft:crafted", {})
    killed_by = {
        k: v for k, v in (stats.get("minecraft:killed_by") or {}).items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }
    if log_causes:
        for cause_id, cnt in log_causes.items():
            killed_by[cause_id] = killed_by.get(cause_id, 0) + cnt
    # time_since_death is a live counter in ticks that resets on every death (1 tick = 50 ms).
    return {
        "play_time_seconds": round(play_ticks / 20, 1),
        "play_time_hours": round(play_ticks / 72000, 2),
        "deaths": max(value("minecraft:deaths"), int(log_deaths)),
        "mob_kills": value("minecraft:mob_kills"),
        "player_kills": value("minecraft:player_kills"),
        "jumps": value("minecraft:jump"),
        "distance_km": round(distance_cm / 100_000, 2),
        "blocks_mined": int(sum(mined.values())),
        "time_since_death_seconds": round(value("minecraft:time_since_death") / 20, 1),
        "top": {
            "mined": _top(mined),
            "crafted": _top(crafted),
            "killed": _top(stats.get("minecraft:killed", {})),
            "killed_by": _top(killed_by),
            "used": _top(stats.get("minecraft:used", {})),
            "broken": _top(stats.get("minecraft:broken", {})),
            "picked_up": _top(stats.get("minecraft:picked_up", {})),
            "dropped": _top(stats.get("minecraft:dropped", {})),
        },
    }


def player_stats(inst: "ServerInstance", player_uuid: str) -> dict | None:
    """Normalized statistics of one player, or None when neither world files nor logs exist."""
    canonical = _norm_uuid(player_uuid)
    if not canonical:
        return None
    records = _raw_stats(inst, {canonical})
    record = records.get(canonical)
    known = inst.players_store.data.get("known", {})
    log_data = _analyze_logs(Path(inst.dir) / "logs")

    name = uuid_names(inst, {canonical}).get(canonical)
    if not name:
        name = next((entry.get("name") for entry in known.values()
                     if _norm_uuid(entry.get("uuid")) == canonical), None)
    last_seen = next((entry.get("last_seen") for entry in known.values()
                      if _norm_uuid(entry.get("uuid")) == canonical and entry.get("last_seen")), None)

    owners = _current_owners(log_data, known)
    nicks: set[str] = set()
    if name:
        nicks.add(name.lower())
    for alias in log_data["aliases"].get(canonical, set()):
        if owners.get(alias) in (None, canonical):
            nicks.add(alias)

    log_deaths = sum(log_data["totals"].get(n, 0) for n in nicks)
    log_causes: dict[str, int] = {}
    for n in nicks:
        for cause_id, cnt in (log_data["causes"].get(n) or {}).items():
            log_causes[cause_id] = log_causes.get(cause_id, 0) + cnt

    if not record and not log_deaths and not log_causes:
        return None

    return {
        "uuid": canonical,
        "name": name,
        "last_seen": last_seen or (record.get("mtime") if record else None),
        "data_version": record.get("data_version") if record else None,
        **_normalize(record["stats"] if record else {}, log_causes=log_causes, log_deaths=log_deaths),
    }


def sync_known(inst: "ServerInstance") -> None:
    """Import players found in world stats files into the panel's persistent player store.

    Joins/leaves already keep nicknames and UUIDs, but a fresh panel (or one installed after
    the server had been running) would otherwise only know players from the current caches.
    The stats file's modification time is a good approximation of the last time played.
    """
    if not supported(inst):
        return
    files = list(_stats_files(inst))
    if not files:
        return
    data = inst.players_store.data
    known = data.setdefault("known", {})
    changed = False

    # Merge entries that already refer to the same UUID (a premium player changed their nick).
    # last_seen must never shrink: a naive dict.update would overwrite the newer value with the
    # older one when the entry that survives the merge is not the one carrying the newest visit.
    by_uuid: dict[str, tuple[str, dict]] = {}
    for key, entry in list(known.items()):
        canonical = _norm_uuid(entry.get("uuid"))
        if not canonical:
            continue
        if canonical in by_uuid:
            other_key, other = by_uuid[canonical]
            merged = {k: v for k, v in other.items() if v not in (None, "")}
            for k, v in entry.items():
                if v in (None, ""):
                    continue
                if k == "last_seen":
                    merged[k] = max(merged.get(k, 0), v)
                elif not merged.get(k):
                    merged[k] = v
            if entry.get("last_seen", 0) >= other.get("last_seen", 0):
                known.pop(other_key, None)
                known[key] = merged
                by_uuid[canonical] = (key, merged)
            else:
                known.pop(key, None)
                known[other_key] = merged
                by_uuid[canonical] = (other_key, merged)
            changed = True
        else:
            by_uuid[canonical] = (key, entry)

    wanted = {uid for uid, _, _ in files}
    names = uuid_names(inst, wanted)
    for player_uuid, _, mtime in files:
        name = names.get(player_uuid)
        if not name or not re.match(r"^[A-Za-z0-9_]{1,16}$", name):
            continue
        if player_uuid in by_uuid:
            entry = by_uuid[player_uuid][1]
            if not entry.get("name"):
                entry["name"] = name
                changed = True
            if not entry.get("uuid"):
                entry["uuid"] = player_uuid
                changed = True
            if not entry.get("last_seen"):
                entry["last_seen"] = mtime
                changed = True
            continue
        key = name.lower()
        entry = known.get(key)
        if entry is None:
            entry = {"name": name, "uuid": player_uuid, "last_seen": mtime}
            known[key] = entry
            changed = True
        else:
            if not entry.get("uuid"):
                entry["uuid"] = player_uuid
                changed = True
            if not entry.get("last_seen"):
                entry["last_seen"] = mtime
                changed = True
        by_uuid[player_uuid] = (key, entry)

    if changed:
        inst.players_store.save()

