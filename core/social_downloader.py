# -*- coding: utf-8 -*-
"""
core/social_downloader.py - Safe Video & Subtitle Downloader using yt-dlp
Supports approved creator/open platforms across 80+ yt-dlp extractors without bypassing
DRM, paywalls, logins, or browser cookies. Uses UTF-8 safe Khmer/Chinese filenames and
never overwrites existing files.
"""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

_QUALITY_FORMAT_MAP = {
    "best": "bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
    "1080p": "bestvideo[height<=1080][ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best[height<=1080]/best",
    "720p": "bestvideo[height<=720][ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best[height<=720]/best",
    "audio": "bestaudio[ext=m4a]/bestaudio/best",
}


def sanitize_utf8_filename(name: str, fallback: str = "video", max_len: int = 80) -> str:
    """Keeps Khmer, Chinese, Latin, digits, and safe separators; removes only invalid OS chars."""
    txt = (name or "").strip()
    txt = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", txt)
    txt = re.sub(r"\s+", " ", txt).strip(" .")
    if not txt:
        txt = fallback
    if len(txt) > max_len:
        txt = txt[:max_len].rstrip(" ._-") or fallback
    return txt


def ensure_unique_stem(output_dir: Path, stem: str, ext: str = ".mp4") -> str:
    """Ensures no original file in output_dir will be overwritten by appending _1, _2, ..."""
    clean_stem = sanitize_utf8_filename(stem)
    candidate = output_dir / f"{clean_stem}{ext}"
    if not candidate.exists():
        return clean_stem
    idx = 1
    while (output_dir / f"{clean_stem}_{idx}{ext}").exists():
        idx += 1
    return f"{clean_stem}_{idx}"


def build_format_selector(quality: str = "best") -> str:
    q = (quality or "best").strip().lower()
    return _QUALITY_FORMAT_MAP.get(q, _QUALITY_FORMAT_MAP["best"])


def find_downloaded_subtitles(video_path: str | Path) -> List[str]:
    """Finds original .srt / .vtt subtitle sidecar files downloaded next to a video."""
    vp = Path(video_path)
    if not vp.parent.exists():
        return []
    stem = vp.stem
    subs: List[str] = []
    for cand in sorted(vp.parent.iterdir()):
        if not cand.is_file():
            continue
        low_suf = cand.suffix.lower()
        if low_suf in (".srt", ".vtt", ".ass") and (
            cand.stem == stem or cand.name.startswith(stem + ".")
        ):
            subs.append(str(cand.resolve()))
    return subs


class SocialVideoDownloader:
    """Downloader helper for approved video links (legacy batch + Download Center single worker)."""

    @staticmethod
    def extract_urls(text: str, max_count: int = 50) -> List[str]:
        """Extracts clean HTTP/HTTPS URLs from pasted text while removing duplicates."""
        if not text:
            return []

        pattern = r"https?://[^\s<>\"'()]+"
        matches = re.findall(pattern, text)
        cleaned: List[str] = []
        seen = set()

        for m in matches:
            u = m.rstrip(".,;!?:")
            if u and u not in seen:
                seen.add(u)
                cleaned.append(u)
                if len(cleaned) >= max_count:
                    break
        return cleaned

    @staticmethod
    def simulate_site(url: str) -> Dict[str, Any]:
        """Runs a non-downloading yt-dlp --simulate check to verify site extractor health."""
        try:
            import yt_dlp
        except ImportError:
            return {"ok": False, "error": "yt-dlp is not installed.", "title": "", "extractor": ""}

        ydl_opts = {
            "simulate": True,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "socket_timeout": 15,
        }
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
            if isinstance(info, dict):
                return {
                    "ok": True,
                    "title": str(info.get("title") or ""),
                    "extractor": str(info.get("extractor_key") or info.get("extractor") or ""),
                    "error": "",
                }
            return {"ok": False, "error": "No info returned by extractor.", "title": "", "extractor": ""}
        except Exception as e:
            return {"ok": False, "error": str(e), "title": "", "extractor": ""}

    @staticmethod
    def download_single_url(
        url: str,
        output_dir: str,
        quality: str = "best",
        preferred_title: str = "",
        fetch_subtitles: bool = True,
        progress_cb: Optional[Callable[[dict], None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        stop_event: Optional[threading.Event] = None,
        index: int = 1,
        total: int = 1,
    ) -> Dict[str, Any]:
        """
        Downloads a single approved URL with resume (`continuedl=True`), UTF-8 filename safety,
        never overwriting original files, plus optional original human subtitle download.
        """
        try:
            import yt_dlp
        except ImportError:
            msg = "Missing yt-dlp (pip install yt-dlp)"
            if log_cb:
                log_cb(msg)
            return {"ok": False, "error": msg, "video_path": "", "subtitle_paths": []}

        out_path = Path(output_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        q_clean = (quality or "best").strip().lower()
        target_ext = ".m4a" if q_clean == "audio" else ".mp4"
        safe_stem = ensure_unique_stem(out_path, preferred_title or "download", ext=target_ext) if preferred_title else None

        current_file: List[Optional[str]] = [None]

        def ydl_hook(d: Dict[str, Any]):
            if stop_event and stop_event.is_set():
                raise Exception("Download cancelled or paused by user")

            st = d.get("status")
            if st == "downloading":
                total_bytes = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded_bytes = d.get("downloaded_bytes") or 0
                pct = round((downloaded_bytes / total_bytes) * 100.0, 1) if total_bytes > 0 else 0.0
                if progress_cb:
                    progress_cb({
                        "index": index,
                        "total": total,
                        "percent": pct,
                        "speed_bytes": d.get("speed") or 0,
                        "eta_sec": d.get("eta") or 0,
                        "filename": Path(d.get("filename", "")).name,
                    })
            elif st == "finished":
                fn = d.get("filename")
                if fn:
                    current_file[0] = fn

        tmpl = (
            str(out_path / f"{safe_stem}.%(ext)s")
            if safe_stem
            else str(out_path / "%(title).55s_%(id)s.%(ext)s")
        )
        ydl_opts: Dict[str, Any] = {
            "format": build_format_selector(q_clean),
            "outtmpl": tmpl,
            "noplaylist": True,
            "no_color": True,
            "quiet": True,
            "no_warnings": True,
            "continuedl": True,
            "overwrites": False,
            "windowsfilenames": True,
            "socket_timeout": 20,
            "progress_hooks": [ydl_hook],
        }
        if q_clean != "audio":
            ydl_opts["merge_output_format"] = "mp4"
        if fetch_subtitles:
            ydl_opts["writesubtitles"] = True
            ydl_opts["subtitlesformat"] = "srt/vtt/best"

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                if not info:
                    return {"ok": False, "error": "No media info returned.", "video_path": "", "subtitle_paths": []}

                final_fn = current_file[0]
                if not final_fn or not os.path.exists(final_fn):
                    req_fn = ydl.prepare_filename(info)
                    base, _ = os.path.splitext(req_fn)
                    for cand_ext in (target_ext, ".mp4", ".m4a", ".webm", ".mkv"):
                        if os.path.exists(base + cand_ext):
                            final_fn = base + cand_ext
                            break
                    if not final_fn and os.path.exists(req_fn):
                        final_fn = req_fn

                if not final_fn or not os.path.exists(final_fn):
                    return {"ok": False, "error": "Downloaded output file not found on disk.", "video_path": "", "subtitle_paths": []}

                resolved = str(Path(final_fn).resolve())
                subs = find_downloaded_subtitles(resolved)
                if log_cb:
                    log_cb(f"✓ ទាញយកបានជោគជ័យ: {Path(resolved).name}")
                return {
                    "ok": True,
                    "error": "",
                    "video_path": resolved,
                    "subtitle_paths": subs,
                    "title": str(info.get("title") or Path(resolved).stem),
                    "owner": str(info.get("uploader") or info.get("channel") or ""),
                    "duration_sec": int(info.get("duration") or 0),
                }
        except Exception as e:
            err_s = str(e)
            if stop_event and stop_event.is_set():
                return {"ok": False, "cancelled": True, "error": "Paused / Cancelled", "video_path": "", "subtitle_paths": []}
            if log_cb:
                log_cb(f"⚠ មិនអាចទាញយក link ទី {index} បានទេ: {err_s}")
            return {"ok": False, "error": err_s, "video_path": "", "subtitle_paths": []}

    @staticmethod
    def download_urls(
        urls: List[str],
        output_dir: str,
        progress_cb: Optional[Callable[[dict], None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        stop_event: Optional[threading.Event] = None,
    ) -> List[str]:
        """Legacy sequential batch helper preserved for backward compatibility."""
        downloaded_files: List[str] = []
        total_links = len(urls)
        for idx, url in enumerate(urls, start=1):
            if stop_event and stop_event.is_set():
                if log_cb:
                    log_cb("បានផ្អាកការទាញយកតាមការស្នើសុំ។")
                break
            if log_cb:
                log_cb(f"[{idx}/{total_links}] កំពុងទាញយក: {url[:55]}...")
            res = SocialVideoDownloader.download_single_url(
                url=url,
                output_dir=output_dir,
                quality="best",
                fetch_subtitles=True,
                progress_cb=progress_cb,
                log_cb=log_cb,
                stop_event=stop_event,
                index=idx,
                total=total_links,
            )
            if res.get("cancelled"):
                break
            if res.get("ok") and res.get("video_path"):
                downloaded_files.append(res["video_path"])
        return downloaded_files
