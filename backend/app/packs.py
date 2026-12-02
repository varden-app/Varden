"""Portable Varden server packages (.vardenpack)."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable, Literal

from .config import PANEL_DIR, SERVERS_DIR, TMP_DIR, VERSION
from .models import ServerConfig

if TYPE_CHECKING:
    from .manager import Manager, ServerInstance

FORMAT = "vardenpack"
SCHEMA = 1
MAX_ENTRIES = 200_000
MAX_UNCOMPRESSED = 100 * 1024 * 1024 * 1024  # 100 GiB, protects imports from zip bombs
STORED_EXT = (".jar", ".zip", ".gz", ".png", ".jpg", ".mrpack", ".xz", ".7z")
CHUNK_SIZE = 1024 * 1024
STREAM_CHUNK_SIZE = 256 * 1024


class PackError(RuntimeError):
    pass


class PackCancelled(PackError):
    pass


def _safe_member(name: str) -> bool:
    p = Path(name)
    return bool(name) and not p.is_absolute() and ".." not in p.parts and "\\" not in name


def _slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:40] or "server"


def _iter_server_files(root: Path):
    if not root.exists():
        return
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(base) / d).is_symlink()]
        for name in files:
            path = Path(base) / name
            if path.is_symlink() or name.endswith(".part"):
                continue
            yield path, path.relative_to(root).as_posix()


def create(
    inst: "ServerInstance",
    *,
    progress: Callable[[int, int, int, int], None] | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Create a self-contained package and return its temporary path."""
    if inst.running:
        raise PackError("Zatrzymaj serwer przed eksportem, aby zachować spójność świata")

    entries: list[tuple[Path, str, int]] = []
    for path, rel in _iter_server_files(inst.dir) or ():
        try:
            size = path.stat().st_size
        except OSError:
            continue
        entries.append((path, f"server/{rel}", size))
    players = PANEL_DIR / "players" / f"{inst.cfg.id}.json"
    if players.is_file():
        try:
            entries.append((players, "panel/players.json", players.stat().st_size))
        except OSError:
            pass

    total_bytes = sum(size for _, _, size in entries)
    total_files = len(entries)
    bytes_done = 0
    files_done = 0
    if progress:
        progress(0, total_bytes, 0, total_files)

    TMP_DIR.mkdir(parents=True, exist_ok=True)
    out = TMP_DIR / f"{inst.cfg.subdomain}-{int(time.time())}-{uuid.uuid4().hex[:6]}.vardenpack"
    manifest = {
        "format": FORMAT,
        "schema": SCHEMA,
        "created_at": time.time(),
        "varden_version": VERSION,
        "server_config": inst.cfg.model_dump(mode="json"),
        "contents": "server/",
    }
    try:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=5, allowZip64=True) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
            for path, arcname, size in entries:
                if cancel is not None and cancel.is_set():
                    raise PackCancelled("Eksport anulowany")
                try:
                    zi = zipfile.ZipInfo.from_file(path, arcname, strict_timestamps=False)
                    zi.compress_type = (
                        zipfile.ZIP_STORED if path.suffix.lower() in STORED_EXT else zipfile.ZIP_DEFLATED
                    )
                    with open(path, "rb") as src, zf.open(zi, "w", force_zip64=size >= zipfile.ZIP64_LIMIT) as dst:
                        while chunk := src.read(CHUNK_SIZE):
                            if cancel is not None and cancel.is_set():
                                raise PackCancelled("Eksport anulowany")
                            dst.write(chunk)
                            bytes_done += len(chunk)
                            if progress:
                                progress(min(bytes_done, total_bytes), total_bytes, files_done, total_files)
                except (FileNotFoundError, PermissionError):
                    continue
                files_done += 1
                if progress:
                    progress(min(bytes_done, total_bytes), total_bytes, files_done, total_files)
    except BaseException:
        out.unlink(missing_ok=True)
        raise

    if progress:
        progress(total_bytes, total_bytes, total_files, total_files)
    return out


@dataclass
class ExportJob:
    """State of a server package export (packing + HTTP streaming)."""

    id: str
    server_id: str
    filename: str
    state: Literal["packing", "ready", "sending", "done", "error", "cancelled"] = "packing"
    pack_done: int = 0
    pack_total: int = 0
    files_done: int = 0
    files_total: int = 0
    archive_size: int = 0
    sent_bytes: int = 0
    error: str | None = None
    path: Path | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    task: asyncio.Task | None = None

    def cleanup_file(self) -> None:
        if self.path is not None:
            with contextlib.suppress(OSError):
                self.path.unlink(missing_ok=True)
            self.path = None

    def to_dict(self) -> dict[str, Any]:
        if self.state in ("ready", "sending", "done"):
            pack_percent = 100.0
        elif self.pack_total > 0:
            pack_percent = round(min(100.0, self.pack_done * 100.0 / self.pack_total), 1)
        elif self.files_total > 0:
            pack_percent = round(min(100.0, self.files_done * 100.0 / self.files_total), 1)
        else:
            pack_percent = 0.0

        if self.state == "done":
            send_percent = 100.0
        elif self.state == "sending" and self.archive_size > 0:
            send_percent = round(min(100.0, self.sent_bytes * 100.0 / self.archive_size), 1)
        else:
            send_percent = 0.0

        return {
            "id": self.id,
            "server_id": self.server_id,
            "filename": self.filename,
            "state": self.state,
            "pack_done": self.pack_done,
            "pack_total": self.pack_total,
            "pack_percent": pack_percent,
            "files_done": self.files_done,
            "files_total": self.files_total,
            "archive_size": self.archive_size,
            "sent_bytes": self.sent_bytes,
            "send_percent": send_percent,
            "error": self.error,
        }


class ExportManager:
    """Manages active and recent .vardenpack export jobs for progress polling and download."""

    JOB_TTL = 300.0

    def __init__(self) -> None:
        self._jobs: dict[str, ExportJob] = {}

    def prune(self) -> None:
        now = time.time()
        expired = [
            jid for jid, job in self._jobs.items()
            if job.state not in ("packing", "sending") and now - job.updated_at > self.JOB_TTL
        ]
        for jid in expired:
            job = self._jobs.pop(jid, None)
            if job is not None:
                job.cleanup_file()

    def _schedule_prune(self) -> None:
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().call_later(self.JOB_TTL + 1.0, self.prune)

    def start(self, inst: "ServerInstance") -> ExportJob:
        self.prune()
        if inst.running:
            raise PackError("Zatrzymaj serwer przed eksportem, aby zachować spójność świata")
        for existing in self._jobs.values():
            if existing.server_id == inst.cfg.id and existing.state == "packing":
                return existing
        job = ExportJob(
            id=uuid.uuid4().hex[:12],
            server_id=inst.cfg.id,
            filename=f"{inst.cfg.subdomain}.vardenpack",
        )
        self._jobs[job.id] = job
        job.task = asyncio.create_task(self._run(inst, job), name=f"pack-export-{job.id}")
        return job

    async def _run(self, inst: "ServerInstance", job: ExportJob) -> None:
        def on_progress(done: int, total: int, f_done: int, f_total: int) -> None:
            job.pack_done = done
            job.pack_total = total
            job.files_done = f_done
            job.files_total = f_total
            job.updated_at = time.time()

        try:
            path = await asyncio.to_thread(create, inst, progress=on_progress, cancel=job.cancel_event)
        except (PackCancelled, asyncio.CancelledError):
            job.state = "cancelled"
            job.cleanup_file()
            job.updated_at = time.time()
            self._schedule_prune()
            return
        except Exception as exc:  # noqa: BLE001
            job.state = "error"
            job.error = str(exc)
            job.cleanup_file()
            job.updated_at = time.time()
            self._schedule_prune()
            return

        if job.cancel_event.is_set() or job.state == "cancelled":
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
            job.state = "cancelled"
            job.cleanup_file()
            job.updated_at = time.time()
            self._schedule_prune()
            return

        job.path = path
        job.archive_size = path.stat().st_size
        job.state = "ready"
        job.updated_at = time.time()
        self._schedule_prune()

    def get(self, sid: str, job_id: str) -> ExportJob:
        self.prune()
        job = self._jobs.get(job_id)
        if job is None or job.server_id != sid:
            raise KeyError(job_id)
        return job

    def cancel(self, sid: str, job_id: str) -> ExportJob:
        job = self.get(sid, job_id)
        job.cancel_event.set()
        if job.state in ("packing", "ready", "sending"):
            prev = job.state
            job.state = "cancelled"
            job.updated_at = time.time()
            if prev != "sending":
                job.cleanup_file()
        self._schedule_prune()
        return job

    def stream(self, job: ExportJob) -> AsyncIterator[bytes]:
        """Validate readiness synchronously and return an async byte-chunk iterator."""
        if job.state != "ready" or job.path is None or not job.path.is_file():
            raise PackError("Paczka eksportu nie jest gotowa do pobrania")
        path = job.path
        job.state = "sending"
        job.sent_bytes = 0
        job.updated_at = time.time()

        async def _chunks() -> AsyncIterator[bytes]:
            fh = None
            try:
                fh = await asyncio.to_thread(open, path, "rb")
                while not job.cancel_event.is_set():
                    chunk = await asyncio.to_thread(fh.read, STREAM_CHUNK_SIZE)
                    if not chunk:
                        break
                    job.sent_bytes += len(chunk)
                    job.updated_at = time.time()
                    yield chunk
                if job.cancel_event.is_set():
                    job.state = "cancelled"
                elif job.sent_bytes >= job.archive_size:
                    job.state = "done"
                else:
                    job.state = "error"
                    job.error = "Przerwano wysyłanie pliku"
                job.updated_at = time.time()
            except (asyncio.CancelledError, GeneratorExit):
                if job.state == "sending":
                    job.state = "cancelled"
                    job.updated_at = time.time()
                raise
            except Exception as exc:  # noqa: BLE001
                job.state = "error"
                job.error = str(exc)
                job.updated_at = time.time()
                raise
            finally:
                if fh is not None:
                    with contextlib.suppress(OSError):
                        fh.close()
                job.cleanup_file()
                self._schedule_prune()

        return _chunks()

    def close(self) -> None:
        for job in list(self._jobs.values()):
            job.cancel_event.set()
            if job.task and not job.task.done():
                job.task.cancel()
            job.cleanup_file()
        self._jobs.clear()


def _read_manifest(zf: zipfile.ZipFile) -> dict:
    try:
        manifest = json.loads(zf.read("manifest.json"))
    except (KeyError, ValueError, UnicodeDecodeError) as exc:
        raise PackError("Niepoprawny plik .vardenpack: brak manifest.json") from exc
    if manifest.get("format") != FORMAT:
        raise PackError("To nie jest paczka Varden")
    schema = manifest.get("schema")
    if not isinstance(schema, int) or schema < 1 or schema > SCHEMA:
        raise PackError(f"Nieobsługiwana wersja formatu paczki: {schema}")
    if not isinstance(manifest.get("server_config"), dict):
        raise PackError("Paczka nie zawiera konfiguracji serwera")
    return manifest


def validate(path: Path) -> dict:
    try:
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
            if bad:
                raise PackError(f"Uszkodzony plik w paczce: {bad}")
            if len(zf.infolist()) > MAX_ENTRIES:
                raise PackError("Paczka zawiera zbyt wiele plików")
            total = sum(i.file_size for i in zf.infolist())
            if total > MAX_UNCOMPRESSED:
                raise PackError("Paczka jest zbyt duża")
            return _read_manifest(zf)
    except zipfile.BadZipFile as exc:
        raise PackError("Plik nie jest poprawnym archiwum .vardenpack") from exc


def import_pack(path: Path, manager: "Manager", name: str | None = None,
                subdomain: str | None = None) -> "ServerInstance":
    """Import into a new instance.  Extraction happens in a staging directory."""
    with zipfile.ZipFile(path) as zf:
        manifest = _read_manifest(zf)
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES or sum(i.file_size for i in infos) > MAX_UNCOMPRESSED:
            raise PackError("Paczka jest zbyt duża")
        for info in infos:
            if not _safe_member(info.filename):
                raise PackError(f"Niebezpieczna ścieżka w paczce: {info.filename}")

        raw = dict(manifest["server_config"])
        old_id = str(raw.get("id", ""))
        base_name = name or str(raw.get("name") or "Imported server")
        chosen_sub = subdomain or str(raw.get("subdomain") or base_name)
        # Use the same normalizer/uniqueness checks as normal server creation.
        chosen_sub = _slugify(chosen_sub)
        if not subdomain:
            original = chosen_sub
            n = 2
            while chosen_sub in {i.cfg.subdomain for i in manager.instances.values()}:
                chosen_sub = f"{original}-{n}"
                n += 1
        new_id = uuid.uuid4().hex[:10]
        raw.update({"id": new_id, "name": base_name.strip() or "Imported server",
                    "subdomain": chosen_sub, "internal_port": manager.allocate_port(),
                    "voice_port": manager.allocate_voice_port() if raw.get("voice_enabled") else None,
                    "created_at": time.time()})
        cfg = ServerConfig.model_validate(raw)
        manager.check_unique(cfg.subdomain, cfg.aliases)

        staging = TMP_DIR / f"import-{new_id}"
        try:
            staging.mkdir(parents=True, exist_ok=False)
            for info in infos:
                if not info.filename.startswith("server/") or info.is_dir():
                    continue
                rel = info.filename.removeprefix("server/")
                if not _safe_member(rel):
                    raise PackError(f"Niebezpieczna ścieżka w paczce: {rel}")
                dest = (staging / rel).resolve()
                if not dest.is_relative_to(staging.resolve()):
                    raise PackError("Niebezpieczna ścieżka w paczce")
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
            # The instance is registered only after the staging directory is ready.
            final = SERVERS_DIR / new_id
            os.replace(staging, final)
            from .manager import ServerInstance
            inst = ServerInstance(manager, cfg)
            manager.instances[new_id] = inst
            manager.save_server(cfg)
            panel_players = next((i for i in infos if i.filename == "panel/players.json"), None)
            if panel_players:
                (PANEL_DIR / "players").mkdir(parents=True, exist_ok=True)
                with zf.open(panel_players) as src, open(PANEL_DIR / "players" / f"{new_id}.json", "wb") as dst:
                    shutil.copyfileobj(src, dst)
            if manager.bedrock:
                manager.bedrock.request_apply()
            return inst
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
