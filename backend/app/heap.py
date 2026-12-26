"""Memory a server really uses, read from the garbage collection log of its JVM.

Aikar's flags (and the ZGC preset) reserve and touch the whole heap right after the start, so the memory
of the Java *process* is always "full" and says nothing about the server. What is left on the heap after
a garbage collection does – and the JVM can log it by itself, without an agent or attaching to it."""
from __future__ import annotations

import logging
import re
from pathlib import Path

log = logging.getLogger("varden.heap")

TAIL = 8 * 1024  # the last few collections are enough
_UNITS = {"B": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}
_SIZE = r"(\d+(?:[.,]\d+)?)([BKMGT])"
# "Pause Young (Normal) (G1 Evacuation Pause) 3277M->412M(10240M) 9.1ms" (Java 9+)
# "[GC pause (G1 Evacuation Pause) (young) 3277M->412M(10240M), 0.0091 secs]" (Java 8)
# "Minor Collection (Allocation Rate) 1024M(10%)->310M(3%) 0.012s" (ZGC)
_COLLECTED = re.compile(rf"{_SIZE}(?:\(\d+%\))?->{_SIZE}(?=[(\s,\]]|$)")
# Steps of G1's concurrent cycle: sizes there still include everything allocated since the last collection.
_NOT_COLLECTED = ("Pause Remark", "Pause Cleanup", "GC remark", "GC cleanup")


def parse(text: str) -> int | None:
    """Heap bytes in use after the most recent collection found in `text`."""
    for line in reversed(text.splitlines()):
        if any(step in line for step in _NOT_COLLECTED):
            continue
        if found := _COLLECTED.findall(line):
            _, _, size, unit = found[-1]
            return int(float(size.replace(",", ".")) * _UNITS[unit])
    return None


class HeapLog:
    def __init__(self, path: Path):
        self.path = path
        self.active = False
        self._used = 0

    def prepare(self, java_feature: int | None, extra_args: str = "") -> list[str]:
        """Start a new log and return the JVM flags that write it ([] when it cannot be used).

        The JVM refuses to start when it cannot open the file, so the flags are only added once the
        panel (same user as the server) has created it."""
        self.active = False
        self._used = 0
        if java_feature is None or java_feature < 8:
            return []
        if java_feature == 8 and "-Xloggc" in extra_args:  # Java 8 has a single GC log and this one is the owner's
            return []
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_bytes(b"")
        except OSError as exc:
            log.warning("GC log %s is not writable: %s", self.path, exc)
            return []
        self.active = True
        if java_feature == 8:
            return [f"-Xloggc:{self.path}"]
        return [f"-Xlog:gc:file={self.path}:uptime:filecount=1,filesize=1m"]

    def read(self) -> int | None:
        """Bytes in use after the last collection, 0 before the first one, None when it is not measured."""
        if not self.active:
            return None
        try:
            with open(self.path, "rb") as fh:
                size = fh.seek(0, 2)
                fh.seek(max(0, size - TAIL))
                used = parse(fh.read().decode("utf-8", "replace"))
        except OSError:  # being rotated
            used = None
        if used is not None:
            self._used = used
        return self._used

    def remove(self) -> None:
        self.active = False
        for path in (self.path, self.path.with_name(self.path.name + ".0")):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("Could not remove %s: %s", path, exc)
