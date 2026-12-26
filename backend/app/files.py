"""File manager helpers: safe path resolution and streaming ZIP archives."""
from __future__ import annotations

import contextlib
import errno
import os
import queue
import shutil
import threading
import zipfile
from pathlib import Path
from typing import Iterator

from fastapi import HTTPException

TEXT_LIMIT = 4 * 1024 * 1024
STORED_EXT = {".jar", ".zip", ".gz", ".png", ".jpg", ".jpeg", ".mrpack", ".xz", ".7z", ".mca"}

_size_lock = threading.Lock()
_versions: dict[str, int] = {}
_dir_sizes: dict[str, dict[str, int]] = {}
_scan_locks: dict[str, threading.Lock] = {}


def _root_key(root: Path) -> str:
    return str(root.resolve())


def version(root: Path) -> int:
    key = _root_key(root)
    with _size_lock:
        return _versions.get(key, 0)


def invalidate(root: Path) -> int:
    """Drop cached folder sizes for `root` in memory without touching the disk."""
    key = _root_key(root)
    with _size_lock:
        ver = _versions.get(key, 0) + 1
        _versions[key] = ver
        _dir_sizes.pop(key, None)
        return ver


def forget(root: Path) -> None:
    """Remove all cached size state for a deleted server directory."""
    key = _root_key(root)
    with _size_lock:
        _dir_sizes.pop(key, None)
        _versions.pop(key, None)
        _scan_locks.pop(key, None)


def _scan_tree(start_path: Path, start_rel: str) -> tuple[int, dict[str, int]]:
    """Iteratively compute recursive folder sizes bottom-up without following symlinks."""
    order: list[tuple[str, str | None]] = []
    direct: dict[str, int] = {}
    stack: list[tuple[str, str, str | None]] = [(str(start_path), start_rel, None)]
    while stack:
        fs_path, rel_path, parent_rel = stack.pop()
        order.append((rel_path, parent_rel))
        total_files = 0
        try:
            with os.scandir(fs_path) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            sub_rel = f"{rel_path}/{entry.name}" if rel_path else entry.name
                            stack.append((entry.path, sub_rel, rel_path))
                        else:
                            total_files += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            pass
        direct[rel_path] = total_files
    sizes: dict[str, int] = {}
    for rel_path, parent_rel in reversed(order):
        subtotal = direct[rel_path]
        sizes[rel_path] = subtotal
        if parent_rel is not None:
            direct[parent_rel] += subtotal
    return sizes.get(start_rel, 0), sizes


def resolve(root: Path, rel: str | None) -> Path:
    root = root.resolve()
    rel = (rel or "").replace("\\", "/").lstrip("/")
    p = (root / rel).resolve()
    if not p.is_relative_to(root):
        raise HTTPException(400, "Ścieżka poza katalogiem serwera")
    return p


def entry(root: Path, rel: str | None) -> Path:
    """Path of a directory entry itself: unlike resolve(), a symlink is not replaced by its target."""
    rel = (rel or "").replace("\\", "/").strip("/")
    parent, _, name = rel.rpartition("/")
    if name in ("", ".", ".."):
        return resolve(root, rel)
    p = resolve(root, parent) / name
    if not p.is_relative_to(root.resolve()):
        raise HTTPException(400, "Ścieżka poza katalogiem serwera")
    return p


def check_movable(root: Path, src: Path, dst: Path) -> None:
    """Refuse moves the filesystem cannot do: the server folder itself, or a folder into its own inside."""
    if src == root.resolve():
        raise HTTPException(400, "Nie można przenieść katalogu głównego")
    if not os.path.lexists(src):
        raise HTTPException(404, "Plik nie istnieje")
    if src.is_dir() and not src.is_symlink() and dst.is_relative_to(src):
        raise HTTPException(400, "Nie można przenieść folderu do niego samego")


def _rename(src: Path, dst: Path) -> None:
    try:
        os.rename(src, dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.move(src, dst)  # another volume mounted inside the server folder: copy, then delete


def move(root: Path, paths: list[str], dest: str) -> list[str]:
    """Move entries into the existing folder `dest` – all of them or, when something is in the way, none."""
    root = root.resolve()
    target = resolve(root, dest)
    if not target.is_dir():
        raise HTTPException(404, "Folder nie istnieje")
    plan: dict[Path, Path] = {}  # new path -> current path
    for rel in paths:
        src = entry(root, rel)
        check_movable(root, src, target)
        dst = target / src.name
        if dst == src or plan.get(dst) == src:  # already there, or listed twice
            continue
        if dst in plan or os.path.lexists(dst):  # never overwrite
            raise HTTPException(409, f"W folderze docelowym istnieje już „{src.name}”")
        plan[dst] = src
    done: list[tuple[Path, Path]] = []
    for dst, src in plan.items():
        try:
            _rename(src, dst)
        except OSError as exc:
            for old, new in reversed(done):
                with contextlib.suppress(OSError):
                    _rename(new, old)
            raise HTTPException(409, f"Nie udało się przenieść „{src.name}”: {exc.strerror or exc}") from exc
        done.append((src, dst))
    return [dst.relative_to(root).as_posix() for dst in plan]


def rel_of(root: Path, p: Path) -> str:
    return p.resolve().relative_to(root.resolve()).as_posix()


def list_dir(root: Path, rel: str) -> dict:
    root_resolved = root.resolve()
    d = resolve(root_resolved, rel)
    if not d.exists():
        raise HTTPException(404, "Folder nie istnieje")
    if not d.is_dir():
        raise HTTPException(400, "To nie jest folder")
    key = str(root_resolved)
    base_rel = rel_of(root_resolved, d) if d != root_resolved else ""
    with _size_lock:
        ver = _versions.get(key, 0)
        cached = dict(_dir_sizes.get(key, {}))
    entries = []
    with os.scandir(d) as it:
        for e in it:
            try:
                is_dir = e.is_dir(follow_symlinks=False)
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                child_rel = f"{base_rel}/{e.name}" if base_rel else e.name
                size = cached.get(child_rel)
            else:
                size = st.st_size
            entries.append({
                "name": e.name, "dir": is_dir,
                "size": size, "mtime": st.st_mtime,
            })
    entries.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return {"path": base_rel, "rev": ver, "entries": entries}


def dir_sizes(root: Path, rel: str = "", *, refresh: bool = False) -> dict:
    """Compute recursive sizes of immediate subdirectories under `rel` on demand."""
    root_resolved = root.resolve()
    d = resolve(root_resolved, rel)
    if not d.exists():
        raise HTTPException(404, "Folder nie istnieje")
    if not d.is_dir():
        raise HTTPException(400, "To nie jest folder")
    key = str(root_resolved)
    base_rel = rel_of(root_resolved, d) if d != root_resolved else ""
    with _size_lock:
        scan_lock = _scan_locks.setdefault(key, threading.Lock())
    with scan_lock:
        if refresh:
            invalidate(root_resolved)
        with _size_lock:
            ver_before = _versions.get(key, 0)
        child_dirs: list[tuple[str, str, Path]] = []
        direct_files = 0
        with os.scandir(d) as it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        child_rel = f"{base_rel}/{e.name}" if base_rel else e.name
                        child_dirs.append((e.name, child_rel, Path(e.path)))
                    else:
                        direct_files += e.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
        result: dict[str, int] = {}
        missing: list[tuple[str, str, Path]] = []
        with _size_lock:
            cached = _dir_sizes.get(key, {}) if _versions.get(key, 0) == ver_before else {}
            base_cached = base_rel in cached
            for name, child_rel, child_path in child_dirs:
                if child_rel in cached:
                    result[name] = cached[child_rel]
                else:
                    missing.append((name, child_rel, child_path))
        new_sizes: dict[str, int] = {}
        for name, child_rel, child_path in missing:
            total, tree_sizes = _scan_tree(child_path, child_rel)
            result[name] = total
            new_sizes.update(tree_sizes)
        if missing or not base_cached:
            new_sizes[base_rel] = direct_files + sum(result.values())
            with _size_lock:
                if _versions.get(key, 0) == ver_before:
                    _dir_sizes.setdefault(key, {}).update(new_sizes)
        return {"path": base_rel, "rev": ver_before, "sizes": result}


def is_text(path: Path) -> bool:
    with open(path, "rb") as fh:
        chunk = fh.read(8192)
    if b"\x00" in chunk:
        return False
    try:
        chunk.decode("utf-8")
        return True
    except UnicodeDecodeError as exc:
        return exc.start > len(chunk) - 4  # cut in the middle of a multibyte char


class _QueueWriter:
    def __init__(self, q: queue.Queue, cancelled: threading.Event):
        self.q, self.cancelled = q, cancelled

    def write(self, b) -> int:
        if not b:
            return 0
        data = bytes(b)
        while True:
            if self.cancelled.is_set():
                raise OSError("client disconnected")
            try:
                self.q.put(data, timeout=1)
                return len(data)
            except queue.Full:
                continue

    def flush(self) -> None:
        pass


def _iter_files(paths: list[Path], root: Path):
    for p in paths:
        if p.is_file():
            yield p, rel_of(root, p)
        elif p.is_dir():
            for dirpath, _dirs, files in os.walk(p):
                for f in files:
                    fp = Path(dirpath) / f
                    if fp.name.endswith(".part"):
                        continue
                    yield fp, rel_of(root, fp)


def stream_zip(paths: list[Path], root: Path) -> Iterator[bytes]:
    """Stream a ZIP of `paths` (relative names based on `root`) without a temporary file."""
    q: queue.Queue = queue.Queue(maxsize=32)
    cancelled = threading.Event()
    sentinel = object()

    def worker() -> None:
        try:
            with zipfile.ZipFile(_QueueWriter(q, cancelled), "w", zipfile.ZIP_DEFLATED, compresslevel=5,
                                 strict_timestamps=False) as zf:  # files dated before 1980
                for fp, rel in _iter_files(paths, root):
                    try:
                        comp = zipfile.ZIP_STORED if fp.suffix.lower() in STORED_EXT else zipfile.ZIP_DEFLATED
                        zf.write(fp, rel, compress_type=comp)
                    except (FileNotFoundError, PermissionError):
                        continue
        except Exception as exc:  # noqa: BLE001 – forwarded to the consumer
            if not cancelled.is_set():
                q.put(exc)
        finally:
            if not cancelled.is_set():
                q.put(sentinel)

    threading.Thread(target=worker, daemon=True, name="zip-stream").start()
    try:
        while True:
            item = q.get()
            if item is sentinel:
                return
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        cancelled.set()
