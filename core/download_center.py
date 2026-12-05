# -*- coding: utf-8 -*-
"""
core/download_center.py
Concurrent QThread Download Queue (default 2 workers), pause/cancel/resume/retry,
startup runtime diagnostics helper, yt-dlp self-updater, Library sidecar scanner,
and VTT->SRT converter for straight-to-translation handoff.
"""

from __future__ import annotations

import datetime as _dt
import re
import shutil
import subprocess
import sys
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QObject, QThread, Signal

from core.rights_checker import (
    RightsInspectionResult,
    load_rights_sidecar,
    save_rights_sidecar,
)
from core.social_downloader import (
    SocialVideoDownloader,
    ensure_unique_stem,
    find_downloaded_subtitles,
)

MEDIA_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".m4a", ".avi"}


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def convert_vtt_to_srt(vtt_path: str | Path, out_srt_path: Optional[str | Path] = None) -> Path:
    """
    Converts a WebVTT (.vtt) subtitle file to UTF-8 SubRip (.srt) safely without
    altering the original .vtt file.
    """
    src = Path(vtt_path)
    dst = Path(out_srt_path) if out_srt_path else src.with_suffix(".srt")
    raw = src.read_text(encoding="utf-8-sig", errors="replace")
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")

    blocks = re.split(r"\n{2,}", raw.strip())
    srt_chunks: List[str] = []
    cue_idx = 1

    ts_re = re.compile(
        r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})"
    )

    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        head_up = lines[0].upper()
        if head_up.startswith("WEBVTT") or head_up.startswith("NOTE") or head_up.startswith("STYLE") or head_up.startswith("REGION"):
            continue

        ts_line_i = -1
        m = None
        for i, ln in enumerate(lines[:2]):
            cand = ts_re.search(ln)
            if cand:
                ts_line_i = i
                m = cand
                break
        if m is None or ts_line_i < 0:
            continue

        h1, m1, s1, ms1, h2, m2, s2, ms2 = m.groups()
        t_start = f"{int(h1 or 0):02d}:{int(m1):02d}:{int(s1):02d},{ms1}"
        t_end = f"{int(h2 or 0):02d}:{int(m2):02d}:{int(s2):02d},{ms2}"

        text_lines = lines[ts_line_i + 1 :]
        if not text_lines:
            continue
        clean_body = "\n".join(re.sub(r"<[^>]+>", "", ln).strip() for ln in text_lines).strip()
        if not clean_body:
            continue

        srt_chunks.append(f"{cue_idx}\n{t_start} --> {t_end}\n{clean_body}\n")
        cue_idx += 1

    dst.write_text("\n".join(srt_chunks), encoding="utf-8")
    return dst


def scan_library(downloads_dir: str | Path = "data/downloads") -> List[Dict[str, Any]]:
    """Lists downloaded media items paired with <video>.rights.json and original subtitles."""
    root = Path(downloads_dir)
    if not root.exists():
        return []

    items: List[Dict[str, Any]] = []
    for p in root.iterdir():
        if not p.is_file() or p.suffix.lower() not in MEDIA_EXTS:
            continue
        if p.name.endswith(".part"):
            continue
        rights = load_rights_sidecar(p) or {}
        subs = find_downloaded_subtitles(p)
        stat = p.stat()
        items.append({
            "video_path": str(p.resolve()),
            "filename": p.name,
            "size_mb": round(stat.st_size / (1024 * 1024), 2),
            "mtime": stat.st_mtime,
            "title": rights.get("title") or p.stem,
            "owner": rights.get("owner") or "Unknown",
            "source_url": rights.get("source_url") or "",
            "source_domain": rights.get("source_domain") or "",
            "licence_code": rights.get("licence_code") or "unknown",
            "licence_label": rights.get("licence_label") or "Unknown / Unverified",
            "rights_record": rights,
            "subtitle_paths": subs,
            "policy": rights.get("policy") or {},
        })

    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


@dataclass
class DownloadTask:
    task_id: str
    url: str
    title: str
    owner: str
    source_domain: str
    licence_code: str
    licence_label: str
    quality: str
    translate_after: bool
    rights_record: Dict[str, Any]
    output_dir: str = "data/downloads"
    status: str = "queued"  # queued | downloading | paused | cancelled | completed | failed
    percent: float = 0.0
    speed_bytes: float = 0.0
    eta_sec: int = 0
    error_message: str = ""
    output_path: str = ""
    subtitle_paths: List[str] = field(default_factory=list)
    created_at: str = field(default_factory=_now_iso)


class DownloadWorker(QThread):
    """Background worker executing one DownloadTask safely off the UI thread."""

    progress_signal = Signal(str, dict)
    finished_signal = Signal(str, dict)

    def __init__(self, task: DownloadTask, parent=None):
        super().__init__(parent)
        self.task = task
        self.stop_event = threading.Event()
        self.pause_requested = False

    def request_pause(self):
        self.pause_requested = True
        self.stop_event.set()

    def request_cancel(self):
        self.pause_requested = False
        self.stop_event.set()

    def _copy_local_file(self) -> Dict[str, Any]:
        src_raw = self.task.url
        if src_raw.lower().startswith("file://"):
            from urllib.parse import unquote, urlparse
            parsed = urlparse(src_raw)
            src_raw = unquote(parsed.path.lstrip("/") if parsed.path.startswith("/") and len(parsed.path) > 2 and parsed.path[2] == ":" else parsed.path)
        src = Path(src_raw)
        if not src.exists():
            return {"ok": False, "error": f"Local file not found: {src}", "video_path": "", "subtitle_paths": []}

        out_dir = Path(self.task.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = src.suffix or ".mp4"
        stem = ensure_unique_stem(out_dir, self.task.title or src.stem, ext=ext)
        dst = out_dir / f"{stem}{ext}"
        shutil.copy2(src, dst)
        return {
            "ok": True,
            "error": "",
            "video_path": str(dst.resolve()),
            "subtitle_paths": find_downloaded_subtitles(dst),
            "title": self.task.title or src.stem,
            "owner": self.task.owner or "Me",
        }

    def run(self):
        try:
            url_low = (self.task.url or "").strip().lower()
            is_local = self.task.source_domain == "local" or url_low.startswith("file://") or Path(self.task.url).exists()

            if is_local:
                res = self._copy_local_file()
            else:
                res = SocialVideoDownloader.download_single_url(
                    url=self.task.url,
                    output_dir=self.task.output_dir,
                    quality=self.task.quality,
                    preferred_title=self.task.title,
                    fetch_subtitles=True,
                    progress_cb=lambda data: self.progress_signal.emit(self.task.task_id, data),
                    stop_event=self.stop_event,
                )

            if res.get("ok") and res.get("video_path"):
                vpath = res["video_path"]
                rec = dict(self.task.rights_record or {})
                rec["downloaded_at"] = _now_iso()
                rec["output_file"] = Path(vpath).name
                save_rights_sidecar(vpath, rec)
                res["rights_record"] = rec

            res["paused"] = bool(self.pause_requested and res.get("cancelled"))
            self.finished_signal.emit(self.task.task_id, res)
        except Exception as e:
            self.finished_signal.emit(
                self.task.task_id,
                {"ok": False, "error": str(e), "paused": self.pause_requested, "video_path": "", "subtitle_paths": []},
            )


class YTDlpUpdateWorker(QThread):
    """Updates yt-dlp in background without blocking Qt UI."""

    finished_signal = Signal(bool, str)

    def run(self):
        if getattr(sys, "frozen", False):
            self.finished_signal.emit(
                False,
                "Running packaged .exe build — please use Update Manager or rebuild with latest yt-dlp.",
            )
            return
        try:
            cflags = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp"],
                capture_output=True,
                text=True,
                timeout=120,
                creationflags=cflags,
            )
            if proc.returncode == 0:
                import importlib
                import yt_dlp
                importlib.reload(yt_dlp)
                ver = getattr(getattr(yt_dlp, "version", None), "__version__", "updated")
                self.finished_signal.emit(True, f"yt-dlp updated cleanly to v{ver}")
            else:
                err = (proc.stderr or proc.stdout or "").strip()[-300:]
                self.finished_signal.emit(False, f"yt-dlp update failed: {err}")
        except Exception as e:
            self.finished_signal.emit(False, f"yt-dlp update error: {e}")


class DownloadQueueManager(QObject):
    """Manages queued/active/paused/completed downloads with max 2 concurrent QThread workers."""

    task_added = Signal(str)
    task_updated = Signal(str)
    task_completed = Signal(str)
    task_failed = Signal(str, str)
    library_changed = Signal()
    translate_requested = Signal(dict)

    def __init__(self, max_concurrent: int = 2, parent=None):
        super().__init__(parent)
        self.max_concurrent = max(1, int(max_concurrent or 2))
        self.tasks: List[DownloadTask] = []
        self._task_map: Dict[str, DownloadTask] = {}
        self._workers: Dict[str, DownloadWorker] = {}

    def get_task(self, task_id: str) -> Optional[DownloadTask]:
        return self._task_map.get(task_id)

    def enqueue_from_rights(
        self,
        inspection: RightsInspectionResult,
        output_dir: str = "data/downloads",
        quality: str = "best",
        translate_after: bool = True,
        start_immediately: bool = True,
    ) -> DownloadTask:
        """
        Adds a checked video into the download queue.
        Strictly enforces rights verification — blocks unapproved / DRM / unknown licence!
        """
        if not inspection.allow_download:
            raise ValueError(inspection.blocked_reason or "Download blocked by Rights Check.")

        can_translate = inspection.translate_policy != "no"
        task_id = uuid.uuid4().hex[:10]
        task = DownloadTask(
            task_id=task_id,
            url=inspection.url,
            title=inspection.title or inspection.source_name or "Untitled Video",
            owner=inspection.owner or "Unknown",
            source_domain=inspection.domain or "local",
            licence_code=inspection.licence_code,
            licence_label=inspection.licence_label,
            quality=(quality or "best").lower(),
            translate_after=bool(translate_after and can_translate),
            rights_record=inspection.to_rights_record(),
            output_dir=output_dir,
            status="queued",
        )
        self.tasks.append(task)
        self._task_map[task_id] = task
        self.task_added.emit(task_id)
        if start_immediately:
            self._dispatch_next()
        return task

    def _dispatch_next(self):
        while len(self._workers) < self.max_concurrent:
            next_task = next((t for t in self.tasks if t.status == "queued"), None)
            if next_task is None:
                break
            next_task.status = "downloading"
            next_task.error_message = ""
            worker = DownloadWorker(next_task, parent=self)
            worker.progress_signal.connect(self._on_worker_progress)
            worker.finished_signal.connect(self._on_worker_finished)
            self._workers[next_task.task_id] = worker
            self.task_updated.emit(next_task.task_id)
            worker.start()

    def _on_worker_progress(self, task_id: str, data: dict):
        task = self._task_map.get(task_id)
        if not task or task.status != "downloading":
            return
        task.percent = float(data.get("percent") or 0.0)
        task.speed_bytes = float(data.get("speed_bytes") or 0.0)
        task.eta_sec = int(data.get("eta_sec") or 0)
        self.task_updated.emit(task_id)

    def _on_worker_finished(self, task_id: str, res: dict):
        worker = self._workers.pop(task_id, None)
        if worker is not None:
            worker.deleteLater()

        task = self._task_map.get(task_id)
        if not task:
            self._dispatch_next()
            return

        if res.get("ok") and res.get("video_path"):
            task.status = "completed"
            task.percent = 100.0
            task.speed_bytes = 0.0
            task.eta_sec = 0
            task.error_message = ""
            task.output_path = str(res["video_path"])
            task.subtitle_paths = list(res.get("subtitle_paths") or [])
            if res.get("rights_record"):
                task.rights_record = res["rights_record"]
            self.task_updated.emit(task_id)
            self.task_completed.emit(task_id)
            self.library_changed.emit()

            if task.translate_after and task.rights_record.get("policy", {}).get("translate", "yes") != "no":
                self.translate_requested.emit({
                    "video_path": task.output_path,
                    "subtitle_paths": task.subtitle_paths,
                    "rights_record": task.rights_record,
                })
        elif res.get("paused"):
            task.status = "paused"
            task.speed_bytes = 0.0
            task.error_message = "Paused (partial file kept for resume)"
            self.task_updated.emit(task_id)
        elif res.get("cancelled"):
            task.status = "cancelled"
            task.speed_bytes = 0.0
            task.error_message = "Cancelled by user"
            self.task_updated.emit(task_id)
        else:
            task.status = "failed"
            task.speed_bytes = 0.0
            task.error_message = str(res.get("error") or "Download failed")
            self.task_updated.emit(task_id)
            self.task_failed.emit(task_id, task.error_message)

        self._dispatch_next()

    def pause_task(self, task_id: str) -> bool:
        task = self._task_map.get(task_id)
        if not task:
            return False
        if task_id in self._workers:
            self._workers[task_id].request_pause()
            return True
        if task.status == "queued":
            task.status = "paused"
            task.error_message = "Paused before start"
            self.task_updated.emit(task_id)
            return True
        return False

    def cancel_task(self, task_id: str) -> bool:
        task = self._task_map.get(task_id)
        if not task:
            return False
        if task_id in self._workers:
            self._workers[task_id].request_cancel()
            return True
        if task.status in ("queued", "paused"):
            task.status = "cancelled"
            task.error_message = "Cancelled"
            self.task_updated.emit(task_id)
            return True
        return False

    def retry_task(self, task_id: str) -> bool:
        task = self._task_map.get(task_id)
        if not task or task.status in ("downloading", "queued"):
            return False
        task.status = "queued"
        task.error_message = ""
        task.speed_bytes = 0.0
        self.task_updated.emit(task_id)
        self._dispatch_next()
        return True

    def clear_finished(self):
        keep: List[DownloadTask] = []
        for t in self.tasks:
            if t.status in ("completed", "cancelled"):
                self._task_map.pop(t.task_id, None)
            else:
                keep.append(t)
        self.tasks = keep

    def shutdown(self, wait_ms: int = 2500):
        for w in list(self._workers.values()):
            try:
                w.request_pause()
                w.wait(wait_ms)
            except Exception:
                pass
        self._workers.clear()
