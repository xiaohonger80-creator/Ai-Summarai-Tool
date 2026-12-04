# -*- coding: utf-8 -*-
"""
core/export_v2/capabilities.py
Runtime capability checks for Export v2:
  - FFmpeg filter & buildconf validation (`subtitles`, `ass`, `libass`, `HarfBuzz`, `ssim`, `loudnorm`)
  - Bundled Khmer font locator (`assets/fonts` -> Noto Sans Khmer / Khmer OS Battambang fallback)
  - Real 1-second hardware encoder probe (NVENC > QSV > AMF > VideoToolbox > libx264)
  - `psutil`-based machine tier & `fast_lowend` / `balanced` / `quality` profile resolver
  - Single-call `ffprobe` metadata reader (width, height, fps, sar, rotation, duration, audio)
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psutil
import yaml

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0

_ENCODER_CACHE: Dict[str, List[str]] = {}

DEFAULT_EXPORT_CONFIG: Dict[str, Any] = {
    "engine": "v2",
    "profile": "auto",
    "encoder": "auto",
    "max_height": 0,
    "threads": 0,
    "filter_threads": 1,
    "filter_complex_threads": 1,
    "crf": 0,
    "preset": "auto",
    "chunk_seconds": 180,
    "low_priority": True,
    "cool_mode": False,
    "cool_pause_ms": 350,
    "temp_dir": "data/cache/export_v2",
    "fonts_dir": "assets/fonts",
    "parity_threshold": 0.98,
    "audio_sample_rate": 48000,
    "audio_bitrate": "auto",
    "loudnorm_target_i": -16.0,
    "scale_flags": "bicubic",
}


def load_export_config(config_path: str | Path = "config.yaml") -> Dict[str, Any]:
    out = dict(DEFAULT_EXPORT_CONFIG)
    p = Path(config_path)
    if p.exists():
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            exp = data.get("export", {}) if isinstance(data, dict) else {}
            if isinstance(exp, dict):
                out.update(exp)
        except Exception:
            pass
    return out


def resolve_export_engine(override: Optional[str] = None, config_path: str | Path = "config.yaml") -> str:
    if override and str(override).strip().lower() in ("legacy", "v2"):
        return str(override).strip().lower()
    cfg = load_export_config(config_path)
    eng = str(cfg.get("engine", "v2") or "v2").strip().lower()
    return "legacy" if eng == "legacy" else "v2"


def find_ffmpeg_binaries() -> Tuple[str, str]:
    local_ff = Path("bin/ffmpeg.exe")
    local_fp = Path("bin/ffprobe.exe")
    ff = str(local_ff) if local_ff.exists() else "ffmpeg"
    fp = str(local_fp) if local_fp.exists() else "ffprobe"
    return ff, fp


def check_ffmpeg_capabilities(ffmpeg_bin: Optional[str] = None) -> Dict[str, Any]:
    """
    Verify FFmpeg is installed with `libass`, `libharfbuzz`, `subtitles`/`ass`,
    `ssim`, `loudnorm`, and `sidechaincompress`.
    Returns clear Khmer + English diagnostics if any requirement is missing.
    """
    ff = ffmpeg_bin or find_ffmpeg_binaries()[0]
    info: Dict[str, Any] = {
        "ok": False,
        "ffmpeg": ff,
        "libass": False,
        "libharfbuzz": False,
        "filters": {},
        "error_en": "",
        "error_km": "",
    }
    required_filters = ("ass", "subtitles", "ssim", "psnr", "loudnorm", "sidechaincompress", "adelay", "atempo", "amix")
    try:
        ver_out = subprocess.check_output(
            [ff, "-hide_banner", "-version"],
            stderr=subprocess.STDOUT,
            timeout=5.0,
            creationflags=CREATE_NO_WINDOW,
        ).decode("utf-8", errors="ignore")
        flt_out = subprocess.check_output(
            [ff, "-hide_banner", "-filters"],
            stderr=subprocess.STDOUT,
            timeout=5.0,
            creationflags=CREATE_NO_WINDOW,
        ).decode("utf-8", errors="ignore")
    except Exception as exc:
        info["error_en"] = f"FFmpeg not found or not executable ({exc}). Install FFmpeg full build with libass & HarfBuzz."
        info["error_km"] = "រកមិនឃើញកម្មវិធី FFmpeg ទេ! សូមដំឡើង FFmpeg Full Build ដែលមាន libass និង HarfBuzz។"
        return info

    info["libass"] = "--enable-libass" in ver_out
    info["libharfbuzz"] = "--enable-libharfbuzz" in ver_out
    for f_name in required_filters:
        info["filters"][f_name] = (f" {f_name} " in flt_out) or (f"\t{f_name} " in flt_out)

    missing = [f for f in ("ass", "subtitles", "loudnorm") if not info["filters"].get(f)]
    if not info["libass"] or not info["libharfbuzz"] or missing:
        info["error_en"] = (
            f"FFmpeg lacks libass/HarfBuzz Khmer shaping support (libass={info['libass']}, "
            f"harfbuzz={info['libharfbuzz']}, missing filters={missing}). Install gyan.dev full FFmpeg build."
        )
        info["error_km"] = (
            "FFmpeg របស់អ្នកខ្វះមុខងារ libass ឬ HarfBuzz សម្រាប់ផ្គុំជើងអក្សរខ្មែរ! "
            "សូមប្រើ FFmpeg Full Build (gyan.dev ffmpeg-release-full)។"
        )
        return info

    info["ok"] = True
    return info


def resolve_fonts_dir(
    fonts_dir: str | Path = "assets/fonts",
    preferred_family: str = "Noto Sans Khmer",
) -> Tuple[str, str, str, List[str]]:
    """
    Locate bundled `.ttf/.otf` Khmer fonts under `fonts_dir` (and Windows Fonts fallback).
    Returns `(resolved_fonts_dir, effective_family, chosen_font_file, warnings)`.
    """
    warnings: List[str] = []
    fdir = Path(fonts_dir)
    fdir.mkdir(parents=True, exist_ok=True)
    font_files = sorted(list(fdir.glob("*.ttf")) + list(fdir.glob("*.otf")) + list(fdir.glob("*.ttc")))

    # Auto-seed from Windows Fonts if assets/fonts is empty
    if not font_files and os.name == "nt":
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        for src_name, dst_name in (
            ("Noto Sans Khmer Regular.ttf", "NotoSansKhmer-Regular.ttf"),
            ("Khmer OS Battambang Regular.ttf", "KhmerOSBattambang-Regular.ttf"),
            ("LeelawUI.ttf", "LeelawadeeUI-Regular.ttf"),
        ):
            cand = win_fonts / src_name
            if cand.exists():
                try:
                    import shutil
                    shutil.copy2(cand, fdir / dst_name)
                except Exception:
                    pass
        font_files = sorted(list(fdir.glob("*.ttf")) + list(fdir.glob("*.otf")) + list(fdir.glob("*.ttc")))

    if not font_files:
        warnings.append(
            f"No .ttf/.otf font found in {fdir.resolve()}; libass will rely on system Fontconfig."
        )
        return str(fdir.resolve()), preferred_family or "Noto Sans Khmer", "", warnings

    req_low = (preferred_family or "Noto Sans Khmer").lower().replace(" ", "")
    chosen = None
    for ff in font_files:
        stem_low = ff.stem.lower().replace(" ", "").replace("-", "").replace("_", "")
        if req_low and (req_low in stem_low or stem_low in req_low):
            chosen = ff
            break

    # Fall back cleanly to Noto Sans Khmer -> Khmer OS Battambang -> first bundled font
    if chosen is None:
        for fallback_tok, canonical in (
            ("notosanskhmer", "Noto Sans Khmer"),
            ("khmerosbattambang", "Khmer OS Battambang"),
        ):
            for ff in font_files:
                if fallback_tok in ff.stem.lower().replace(" ", "").replace("-", "").replace("_", ""):
                    chosen = ff
                    eff_name = canonical
                    break
            if chosen is not None:
                break
        if chosen is None:
            chosen = font_files[0]
            eff_name = preferred_family or "Noto Sans Khmer"
        else:
            warnings.append(
                f"Requested font '{preferred_family}' not in {fdir}; using bundled '{eff_name}' ({chosen.name})."
            )
            return str(fdir.resolve()), eff_name, str(chosen.resolve()), warnings

    return str(fdir.resolve()), preferred_family or "Noto Sans Khmer", str(chosen.resolve()), warnings


def _encoder_order(preferred: str = "auto") -> List[Tuple[str, str]]:
    p = str(preferred or "auto").strip().lower()
    if p in ("x264", "cpu", "libx264"):
        return [("x264", "libx264")]
    if p in ("nvenc", "h264_nvenc"):
        return [("nvenc", "h264_nvenc"), ("x264", "libx264")]
    if p in ("qsv", "h264_qsv"):
        return [("qsv", "h264_qsv"), ("x264", "libx264")]
    if p in ("amf", "h264_amf"):
        return [("amf", "h264_amf"), ("x264", "libx264")]
    if p in ("videotoolbox", "h264_videotoolbox"):
        return [("videotoolbox", "h264_videotoolbox"), ("x264", "libx264")]

    # Priority required by architecture: NVENC > QSV > AMF > VideoToolbox > libx264
    order = [
        ("nvenc", "h264_nvenc"),
        ("qsv", "h264_qsv"),
        ("amf", "h264_amf"),
    ]
    if os.name == "posix":
        order.append(("videotoolbox", "h264_videotoolbox"))
    order.append(("x264", "libx264"))
    return order


def detect_best_encoder(preferred: str = "auto", ffmpeg_bin: Optional[str] = None) -> Dict[str, Any]:
    """
    Auto-detect working video encoder using a real 1.0-second synthetic test encode (`color=s=256x256:d=1.0`).
    Falls back cleanly down priority chain (`nvenc -> qsv -> amf -> videotoolbox -> libx264`).
    """
    ff = ffmpeg_bin or find_ffmpeg_binaries()[0]
    cache_key = f"{ff}|{preferred}"
    if cache_key in _ENCODER_CACHE:
        toks = _ENCODER_CACHE[cache_key]
        return {"family": toks[0], "codec": toks[1], "is_hardware": toks[1] != "libx264", "tested": []}

    tested: List[Dict[str, Any]] = []
    for fam, codec in _encoder_order(preferred):
        if codec == "libx264":
            _ENCODER_CACHE[cache_key] = [fam, codec]
            return {"family": fam, "codec": codec, "is_hardware": False, "tested": tested}
        try:
            proc = subprocess.run(
                [
                    ff, "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=256x256:d=1.0:r=30",
                    "-pix_fmt", "yuv420p", "-c:v", codec, "-f", "null", "-",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=6.0,
                creationflags=CREATE_NO_WINDOW,
            )
            ok = (proc.returncode == 0)
            tested.append({"codec": codec, "ok": ok, "err": "" if ok else proc.stderr.decode("utf-8", errors="ignore")[:120]})
            if ok:
                _ENCODER_CACHE[cache_key] = [fam, codec]
                return {"family": fam, "codec": codec, "is_hardware": True, "tested": tested}
        except Exception as exc:
            tested.append({"codec": codec, "ok": False, "err": str(exc)[:120]})

    _ENCODER_CACHE[cache_key] = ["x264", "libx264"]
    return {"family": "x264", "codec": "libx264", "is_hardware": False, "tested": tested}


def resolve_export_profile(
    profile_name: str = "auto",
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Select `fast_lowend`, `balanced`, or `quality` from `psutil` cores + RAM
    (or honor explicit override), returning exact limits (`max_height`, `threads`,
    `filter_threads`, `preset`, `crf`, `audio_bitrate`, `low_priority`, `cool_pause_ms`).
    """
    cfg = dict(DEFAULT_EXPORT_CONFIG)
    if config:
        cfg.update(config)

    cpu_count = int(psutil.cpu_count(logical=True) or os.cpu_count() or 4)
    ram_gb = float(psutil.virtual_memory().total) / (1024.0 ** 3)

    req = str(profile_name or cfg.get("profile", "auto")).strip().lower()
    if req in ("auto", ""):
        if cpu_count <= 4 or ram_gb <= 8.5:
            active = "fast_lowend"
        elif cpu_count <= 8 or ram_gb <= 16.5:
            active = "balanced"
        else:
            active = "quality"
    elif req in ("fast_lowend", "low", "speed"):
        active = "fast_lowend"
    elif req in ("quality", "high"):
        active = "quality"
    else:
        active = "balanced"

    if active == "fast_lowend":
        defaults = {
            "max_height": 720,
            "preset": "veryfast",
            "crf": 24,
            "threads": max(1, cpu_count // 2),
            "filter_threads": 1,
            "filter_complex_threads": 1,
            "audio_bitrate": "128k",
        }
    elif active == "quality":
        defaults = {
            "max_height": 0,
            "preset": "medium",
            "crf": 19,
            "threads": max(2, cpu_count - 1),
            "filter_threads": 2,
            "filter_complex_threads": 2,
            "audio_bitrate": "192k",
        }
    else:
        defaults = {
            "max_height": 1080,
            "preset": "faster",
            "crf": 22,
            "threads": max(2, cpu_count - 1),
            "filter_threads": 1,
            "filter_complex_threads": 1,
            "audio_bitrate": "160k",
        }

    cfg_max_h = int(cfg.get("max_height") or 0)
    cfg_threads = int(cfg.get("threads") or 0)
    cfg_crf = int(cfg.get("crf") or 0)
    cfg_preset = str(cfg.get("preset") or "auto").strip()
    cfg_abr = str(cfg.get("audio_bitrate") or "auto").strip()

    return {
        "profile": active,
        "cpu_cores": cpu_count,
        "ram_gb": round(ram_gb, 1),
        "max_height": cfg_max_h if cfg_max_h > 0 else defaults["max_height"],
        "threads": cfg_threads if cfg_threads > 0 else defaults["threads"],
        "filter_threads": max(1, int(cfg.get("filter_threads") or defaults["filter_threads"])),
        "filter_complex_threads": max(1, int(cfg.get("filter_complex_threads") or defaults["filter_complex_threads"])),
        "preset": defaults["preset"] if cfg_preset in ("", "auto") else cfg_preset,
        "crf": cfg_crf if cfg_crf > 0 else defaults["crf"],
        "audio_bitrate": defaults["audio_bitrate"] if cfg_abr in ("", "auto") else cfg_abr,
        "low_priority": bool(cfg.get("low_priority", True)),
        "cool_mode": bool(cfg.get("cool_mode", False)),
        "cool_pause_ms": int(cfg.get("cool_pause_ms", 350)),
        "chunk_seconds": max(0, int(cfg.get("chunk_seconds", 180))),
        "scale_flags": str(cfg.get("scale_flags") or "bicubic"),
    }


def _parse_fps(rate_str: str) -> float:
    s = str(rate_str or "").strip()
    if "/" in s:
        try:
            a, b = s.split("/", 1)
            denom = float(b)
            return float(a) / denom if denom > 0 else 30.0
        except Exception:
            return 30.0
    try:
        v = float(s)
        return v if v > 0 else 30.0
    except Exception:
        return 30.0


def probe_source_video(video_path: str) -> Dict[str, Any]:
    """Probe source stream width, height, fps, sar, rotation, audio presence, and duration in one ffprobe call."""
    out_meta: Dict[str, Any] = {
        "width": 1280,
        "height": 720,
        "fps": 30.0,
        "sar": "1:1",
        "rotation": 0,
        "duration_ms": 0,
        "has_audio": False,
        "pix_fmt": "yuv420p",
        "color_space": "",
    }
    if not video_path or not Path(video_path).exists():
        return out_meta
    _, fp = find_ffmpeg_binaries()
    try:
        raw = subprocess.check_output(
            [
                fp, "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", str(video_path),
            ],
            stderr=subprocess.DEVNULL,
            timeout=6.0,
            creationflags=CREATE_NO_WINDOW,
        ).decode("utf-8", errors="ignore")
        parsed = json.loads(raw)
        fmt = parsed.get("format", {}) or {}
        if fmt.get("duration"):
            out_meta["duration_ms"] = int(round(float(fmt["duration"]) * 1000.0))

        for st in parsed.get("streams", []) or []:
            ctype = st.get("codec_type", "")
            if ctype == "video" and out_meta["width"] == 1280 and st.get("width"):
                w = int(st.get("width") or 1280)
                h = int(st.get("height") or 720)
                rot = 0
                for sd in st.get("side_data_list", []) or []:
                    if "rotation" in sd:
                        try:
                            rot = int(round(float(sd["rotation"]))) % 360
                        except Exception:
                            pass
                tags = st.get("tags", {}) or {}
                if rot == 0 and "rotate" in tags:
                    try:
                        rot = int(round(float(tags["rotate"]))) % 360
                    except Exception:
                        pass
                # FFmpeg auto-rotates decoded frames by default, so effective orientation swaps when 90/270
                if abs(rot) in (90, 270):
                    w, h = h, w
                out_meta["width"] = w
                out_meta["height"] = h
                out_meta["rotation"] = rot
                out_meta["fps"] = round(_parse_fps(st.get("avg_frame_rate") or st.get("r_frame_rate") or "30/1"), 3)
                out_meta["sar"] = str(st.get("sample_aspect_ratio") or "1:1")
                out_meta["pix_fmt"] = str(st.get("pix_fmt") or "yuv420p")
                out_meta["color_space"] = str(st.get("color_space") or "")
            elif ctype == "audio":
                out_meta["has_audio"] = True
    except Exception:
        pass
    return out_meta
