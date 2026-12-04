# -*- coding: utf-8 -*-
"""
core/export_v2/video_graph.py
Shared FFmpeg Video Filter Graph & Exact Preview Frame/Proxy Renderer driven strictly by `RenderSpec`.
Ensures Preview and Export use the IDENTICAL crop, scale (`bicubic`), `setsar=1`,
pixel format (`yuv420p`), BT.709 color tags, CFR timing, masks, and `libass` subtitle renderer.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.export_v2.ass_builder import escape_ff_filter_path, write_ass_from_spec
from core.export_v2.capabilities import find_ffmpeg_binaries
from core.export_v2.render_spec import CropScaleSpec, MaskRegionSpec, RenderSpec

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


def build_video_filter_graph(
    spec: RenderSpec,
    *,
    ass_path: Optional[str | Path] = None,
    render_width: Optional[int] = None,
    render_height: Optional[int] = None,
    input_label: str = "0:v",
    output_label: str = "vout",
) -> Tuple[str, str]:
    """
    Build deterministic FFmpeg filter_complex chain for video:
      1. Optional aspect crop (`9:16`, `1:1`, `16:9`)
      2. Scale & pad to target dimensions with uniform `scale_flags` (`bicubic`)
      3. `setsar=1` + `format=yuv420p`
      4. Optional masks (blur/solid boxes BEHIND subtitles)
      5. Unified `ass='<path>':fontsdir='<dir>'` subtitle (+ watermark) burn
    Returns `(filter_complex_segment, output_label)`.
    """
    cs = spec.crop_scale
    tw = max(16, int(render_width or cs.target_width or 1280))
    th = max(16, int(render_height or cs.target_height or 720))
    tw = (tw // 2) * 2
    th = (th // 2) * 2

    parts: List[str] = []
    cur = input_label
    base_ops: List[str] = []

    if cs.aspect_ratio == "9:16":
        base_ops.append(r"crop=min(iw\,ih*9/16):ih:(iw-min(iw\,ih*9/16))/2:0")
    elif cs.aspect_ratio == "1:1":
        base_ops.append(r"crop=min(iw\,ih):min(iw\,ih)")
    elif cs.aspect_ratio == "16:9":
        base_ops.append(r"crop=iw:min(ih\,iw*9/16):0:(ih-min(ih\,iw*9/16))/2")

    s_flags = cs.scale_flags or "bicubic"
    base_ops.append(f"scale={tw}:{th}:force_original_aspect_ratio=decrease:flags={s_flags}")
    base_ops.append(f"pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:black")
    if cs.sar_one:
        base_ops.append("setsar=1")
    if cs.fps and cs.fps > 0:
        base_ops.append(f"fps={cs.fps:.3f}")
    base_ops.append(f"format={cs.pixel_format or 'yuv420p'}")

    parts.append(f"[{cur}]{','.join(base_ops)}[vbase]")
    cur = "vbase"

    # Masks strictly BEHIND subtitles
    for idx, m in enumerate(spec.masks or []):
        mx = max(0.0, min(0.98, m.x_pct / 100.0))
        my = max(0.0, min(0.98, m.y_pct / 100.0))
        mw = max(0.02, min(1.0 - mx, m.w_pct / 100.0))
        mh = max(0.02, min(1.0 - my, m.h_pct / 100.0))
        if m.mode == "solid":
            raw_c = m.color.lstrip("#") if len(m.color.lstrip("#")) == 6 else "000000"
            parts.append(
                f"[{cur}]drawbox=x=iw*{mx:.4f}:y=ih*{my:.4f}:w=iw*{mw:.4f}:h=ih*{mh:.4f}"
                f":color=0x{raw_c}@{m.strength:.2f}:t=fill[vm_{idx}]"
            )
            cur = f"vm_{idx}"
        else:
            sigma = max(4.0, min(20.0, m.strength * 14.0))
            parts.append(
                f"[{cur}]split[vm_main_{idx}][vm_crop_{idx}];"
                f"[vm_crop_{idx}]crop=w=trunc(iw*{mw:.4f}/2)*2:h=trunc(ih*{mh:.4f}/2)*2:"
                f"x=trunc(iw*{mx:.4f}/2)*2:y=trunc(ih*{my:.4f}/2)*2,gblur=sigma={sigma:.1f}:steps=1[vm_b_{idx}];"
                f"[vm_main_{idx}][vm_b_{idx}]overlay=x=trunc(main_w*{mx:.4f}/2)*2:y=trunc(main_h*{my:.4f}/2)*2[vm_{idx}]"
            )
            cur = f"vm_{idx}"

    # Burn subtitles (+ watermark) via ONE libass filter with explicit fontsdir
    if ass_path and Path(ass_path).exists():
        safe_ass = escape_ff_filter_path(ass_path)
        fonts_arg = ""
        if spec.fonts_dir and Path(spec.fonts_dir).exists():
            fonts_arg = f":fontsdir='{escape_ff_filter_path(spec.fonts_dir)}'"
        parts.append(f"[{cur}]ass='{safe_ass}'{fonts_arg}[vsub]")
        cur = "vsub"

    if cur != output_label:
        parts.append(f"[{cur}]null[{output_label}]")

    return ";".join(parts), output_label


def build_color_and_fps_flags(cs: CropScaleSpec) -> List[str]:
    """Consistent CFR + pixel format + BT.709 color tagging across export & preview."""
    return [
        "-fps_mode", "cfr",
        "-pix_fmt", cs.pixel_format or "yuv420p",
        "-colorspace", cs.color_space or "bt709",
        "-color_primaries", cs.color_primaries or "bt709",
        "-color_trc", cs.color_trc or "bt709",
        "-color_range", cs.color_range or "tv",
    ]


def compute_preview_dimensions(spec: RenderSpec, max_height: int = 480) -> Tuple[int, int]:
    tw = max(16, int(spec.crop_scale.target_width or 1280))
    th = max(16, int(spec.crop_scale.target_height or 720))
    if max_height > 0 and th > max_height:
        scale_r = float(max_height) / float(th)
        tw = max(16, (int(round(tw * scale_r)) // 2) * 2)
        th = max(16, (int(max_height) // 2) * 2)
    return (tw // 2) * 2, (th // 2) * 2


def render_preview_frame(
    spec: RenderSpec,
    timestamp_ms: int,
    out_image_path: str | Path,
    *,
    max_height: int = 480,
    work_dir: Optional[str | Path] = None,
    ffmpeg_bin: Optional[str] = None,
) -> Path:
    """
    Render a single preview frame at `timestamp_ms` using the EXACT same ASS + video filter
    renderer used for Export (`ffmpeg` + `libass`), either at `480p` proxy or full export size
    (`max_height=0` for `"Render exact frame"` and SSIM parity).
    """
    ff = ffmpeg_bin or find_ffmpeg_binaries()[0]
    dest = Path(out_image_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(work_dir) if work_dir else dest.parent
    tmp_dir.mkdir(parents=True, exist_ok=True)

    pw, ph = compute_preview_dimensions(spec, max_height=max_height)
    seek_ms = max(0, int(timestamp_ms) + int(spec.trim_start_ms or 0))
    seek_sec = seek_ms / 1000.0
    ass_file = tmp_dir / f"_preview_{dest.stem}.ass"
    written_ass = write_ass_from_spec(
        spec,
        ass_file,
        render_width=pw,
        render_height=ph,
        time_offset_ms=seek_ms,
    )

    vf_str, out_lbl = build_video_filter_graph(
        spec,
        ass_path=written_ass,
        render_width=pw,
        render_height=ph,
        input_label="0:v",
        output_label="pvout",
    )

    cmd = [
        ff, "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{seek_sec:.3f}",
        "-i", str(spec.source_path),
        "-filter_complex", vf_str,
        "-map", f"[{out_lbl}]",
        "-frames:v", "1",
        "-q:v", "2",
        str(dest),
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=15.0, creationflags=CREATE_NO_WINDOW)
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="ignore")[-400:]
            raise RuntimeError(f"Preview frame render failed: {err}")
    finally:
        if written_ass and written_ass.exists():
            written_ass.unlink(missing_ok=True)
    return dest
