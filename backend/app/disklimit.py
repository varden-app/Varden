"""Optional limit of disk space for one server's files (no limit by default).

Docker gives a container no per-directory quota without extra privileges, so the panel enforces the
limit itself – the same way other hosting panels do:

* a server that is over its limit does not start;
* a running server that grows over the limit is warned, and stopped (world saved) when it is still
  over the limit after ``GRACE`` seconds;
* uploads, unpacking and installs from the panel are refused when they do not fit.

Everything in the server folder counts: worlds, plugins/mods, logs, resource packs kept for hosting.
Backups live outside the server folder and do not count.
"""
from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from .manager import ServerInstance

MB = 1024 * 1024
GRACE = 60  # seconds a running server may stay over its limit before it is stopped
CHECK_EVERY = 60  # seconds between checks of running servers with a limit

_cache: dict[str, tuple[float, int]] = {}


class DiskLimitError(RuntimeError):
    pass


def fmt(size: float) -> str:
    gb = size / (1024 ** 3)
    return f"{gb:.1f} GB" if gb >= 1 else f"{size / MB:.0f} MB"


def limit_bytes(inst: "ServerInstance") -> Optional[int]:
    mb = getattr(inst.cfg.java, "disk_limit_mb", None)
    return int(mb) * MB if mb else None


def usage(path: Path, max_age: float = 30.0) -> int:
    """Total size of the files under ``path`` (cached for ``max_age`` seconds; 0 = always fresh)."""
    key = str(path)
    hit = _cache.get(key)
    if hit and max_age > 0 and time.time() - hit[0] < max_age:
        return hit[1]
    total = 0
    for dirpath, _dirs, names in os.walk(path):
        for name in names:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(dirpath, name)).st_size
    _cache[key] = (time.time(), total)
    return total


def forget(path: Path) -> None:
    """Files were added or removed – the next check measures again."""
    _cache.pop(str(path), None)


def status(inst: "ServerInstance", max_age: float = 30.0) -> dict:
    used = usage(inst.dir, max_age) if inst.dir.exists() else 0
    limit = limit_bytes(inst)
    return {"used": used, "limit": limit, "over": bool(limit and used > limit),
            "percent": round(used * 100 / limit, 1) if limit else None}


def over_limit_message(used: int, limit: int) -> str:
    return (f"Przekroczono limit miejsca na dysku tego serwera ({fmt(used)} z {fmt(limit)}). "
            "Usuń zbędne pliki albo zwiększ limit w ustawieniach (Java i uruchamianie).")


def ensure_room(inst: "ServerInstance", extra: int = 0, max_age: float = 5.0) -> None:
    """Raise DiskLimitError when ``extra`` more bytes would not fit under the server's limit."""
    limit = limit_bytes(inst)
    if not limit:
        return
    used = usage(inst.dir, max_age) if inst.dir.exists() else 0
    if used + max(0, extra) > limit:
        if extra > 0 and used <= limit:
            raise DiskLimitError(f"Za mało miejsca w limicie serwera: potrzeba {fmt(extra)}, "
                                 f"wolne {fmt(limit - used)} z {fmt(limit)}.")
        raise DiskLimitError(over_limit_message(used, limit))
