# -*- coding: utf-8 -*-
"""
core/export_v2/ass_builder.py
Single ASS generator consumed identically by Preview and Export (`libass` + `HarfBuzz`).
Every geometry field comes from `RenderSpec` relative percentages (`%` of target video).
Supports time-offset windowing for chunked/resumable exports cleanly.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.export_v2.render_spec import RenderSpec, SubtitleStyleSpec, WatermarkOverlaySpec
from core.khmer_text_prep import KhmerTextPreparator


def escape_ff_filter_path(path: str | Path) -> str:
    """
    Escape Windows/POSIX paths for FFmpeg `ass='...'` and `:fontsdir='...'` filter arguments.
    Converts backslashes to `/`, escapes `:` (Windows drive letters) as `\\:`, and quotes/brackets cleanly.
    """
    p = str(Path(path).resolve()).replace("\\", "/")
    p = p.replace(":", r"\:")
    p = p.replace("'", r"\'")
    p = p.replace("[", r"\[").replace("]", r"\]")
    return p


def ms_to_ass_time(ms: int) -> str:
    ms = max(0, int(ms))
    hr, rem = divmod(ms, 3600000)
    mn, rem = divmod(rem, 60000)
    sec, rem_ms = divmod(rem, 1000)
    cs = rem_ms // 10
    return f"{hr}:{mn:02d}:{sec:02d}.{cs:02d}"


def hex_to_ass_bgr(hex_color: str, alpha_0_to_1: float = 1.0) -> str:
    """Convert `#RRGGBB` + opacity (`1.0`=opaque, `0.0`=transparent) -> ASS `&HAABBGGRR`."""
    c = str(hex_color or "#FFFFFF").strip().lstrip("#")
    if len(c) != 6 or not re.fullmatch(r"[0-9A-Fa-f]{6}", c):
        c = "FFFFFF"
    r, g, b = c[0:2].upper(), c[2:4].upper(), c[4:6].upper()
    alpha_byte = max(0, min(255, int(round((1.0 - max(0.0, min(1.0, float(alpha_0_to_1)))) * 255))))
    return f"&H{alpha_byte:02X}{b}{g}{r}"


def escape_ass_text(text: str) -> str:
    """Escape raw braces `{}` while preserving ASS newline tokens cleanly."""
    t = str(text or "").strip()
    t = t.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")
    t = t.replace("\r\n", "\n").replace("\r", "\n")
    return t


def wrap_khmer_for_ass(text: str, max_chars_per_line: int = 34, max_lines: int = 2) -> List[str]:
    """
    Wrap Khmer/mixed dialogue cleanly at orthographic cluster/word boundaries so Preview
    and Export always produce the exact same line breaks.
    """
    if not text:
        return []
    raw_lines = [ln.strip() for ln in str(text).split("\n") if ln.strip()]
    wrapped_all: List[str] = []
    for raw in raw_lines:
        lines = KhmerTextPreparator.wrap_khmer_subtitle_lines(
            text=raw,
            max_chars_per_line=max(10, int(max_chars_per_line or 34)),
            max_lines=0,
            insert_zwsp=False,
        )
        wrapped_all.extend(lines or [raw])
    if max_lines > 0 and len(wrapped_all) > max_lines:
        # Merge trailing overflow onto last line rather than dropping dialogue words!
        head = wrapped_all[: max_lines - 1]
        tail = " ".join(wrapped_all[max_lines - 1 :])
        return head + [tail]
    return wrapped_all


def _style_to_ass_line(name: str, st: SubtitleStyleSpec, vid_w: int, vid_h: int) -> Tuple[str, int, int]:
    """Convert relative `%` style spec into an exact ASS `Style:` line matching `(vid_w, vid_h)`."""
    # Scale reference uses shortest dimension * 1.15 on portrait so 9:16 subs don't become oversized
    ref_h = min(vid_h, int(round(vid_w * 1.15))) if vid_w < vid_h else vid_h
    font_px = max(14, int(round((st.font_size_pct / 100.0) * ref_h)))
    outline_px = max(0, int(round((st.outline_pct / 100.0) * ref_h)))
    shadow_px = max(0, int(round((st.shadow_pct / 100.0) * ref_h)))
    margin_h = max(8, int(round((st.margin_h_pct / 100.0) * vid_w)))
    margin_v = max(8, int(round((st.margin_v_pct / 100.0) * vid_h)))

    prim = hex_to_ass_bgr(st.primary_color, 1.0)
    if int(st.border_style) == 3:
        out_col = hex_to_ass_bgr(st.back_color, st.back_alpha)
        back_col = "&H80000000"
        eff_outline = max(4, outline_px + int(round(font_px * 0.14)))
        eff_shadow = 0
    else:
        out_col = hex_to_ass_bgr(st.outline_color, 1.0)
        back_col = hex_to_ass_bgr(st.back_color, st.back_alpha)
        eff_outline = outline_px
        eff_shadow = shadow_px

    bold_f = -1 if st.bold else 0
    ital_f = -1 if st.italic else 0
    line = (
        f"Style: {name},{st.font_family},{font_px},{prim},&H000000FF,{out_col},{back_col},"
        f"{bold_f},{ital_f},0,0,100,100,0,0,{int(st.border_style)},{eff_outline},{eff_shadow},"
        f"{int(st.alignment)},{margin_h},{margin_h},{margin_v},1"
    )
    return line, font_px, margin_h


def _build_watermark_events(
    wm: WatermarkOverlaySpec,
    vid_w: int,
    vid_h: int,
    total_dur_ms: int,
    time_offset_ms: int = 0,
) -> List[str]:
    txt = escape_ass_text(wm.text)
    if not txt or total_dur_ms <= 0:
        return []
    min_dim = min(vid_w, vid_h)
    ax = int(round((wm.x_pct / 100.0) * vid_w))
    ay = int(round((wm.y_pct / 100.0) * vid_h))
    spd = max(15.0, wm.speed_px_720 * (min_dim / 720.0))
    est_w = max(80, int(round(len(wm.text) * (min_dim * wm.size_pct / 100.0) * 0.55)))
    est_h = max(32, int(round((min_dim * wm.size_pct / 100.0) * 1.35)))

    if wm.direction == "static":
        return [f"Dialogue: 2,{ms_to_ass_time(0)},{ms_to_ass_time(total_dur_ms)},Watermark,,0,0,0,,{{\\an5\\pos({ax},{ay})}}{txt}\n"]

    if wm.direction in ("left_right", "right_left"):
        dist = float(vid_w + est_w * 2)
        x0, x1 = (-est_w, vid_w + est_w) if wm.direction == "left_right" else (vid_w + est_w, -est_w)
        p0, p1 = (x0, ay), (x1, ay)
    elif wm.direction in ("top_bottom", "bottom_top"):
        dist = float(vid_h + est_h * 2)
        y0, y1 = (-est_h, vid_h + est_h) if wm.direction == "top_bottom" else (vid_h + est_h, -est_h)
        p0, p1 = (ax, y0), (ax, y1)
    else:
        # Bounce L<->R or T<->B
        dist = float(max(40, vid_w - est_w)) if wm.direction == "bounce_lr" else float(max(40, vid_h - est_h))
        half_ms = max(1000, int(round((dist / spd) * 1000.0)))
        events: List[str] = []
        cur = -(time_offset_ms % (half_ms * 2))
        forward = True
        while cur < total_dur_ms:
            s_t = max(0, cur)
            e_t = min(total_dur_ms, cur + half_ms)
            if e_t > s_t:
                if wm.direction == "bounce_lr":
                    x_a, x_b = (est_w // 2, vid_w - est_w // 2) if forward else (vid_w - est_w // 2, est_w // 2)
                    events.append(f"Dialogue: 2,{ms_to_ass_time(s_t)},{ms_to_ass_time(e_t)},Watermark,,0,0,0,,{{\\an5\\move({x_a},{ay},{x_b},{ay})}}{txt}\n")
                else:
                    y_a, y_b = (est_h // 2, vid_h - est_h // 2) if forward else (vid_h - est_h // 2, est_h // 2)
                    events.append(f"Dialogue: 2,{ms_to_ass_time(s_t)},{ms_to_ass_time(e_t)},Watermark,,0,0,0,,{{\\an5\\move({ax},{y_a},{ax},{y_b})}}{txt}\n")
            cur += half_ms
            forward = not forward
        return events

    cycle_ms = max(1500, int(round((dist / spd) * 1000.0)))
    events = []
    cur = -(time_offset_ms % cycle_ms)
    while cur < total_dur_ms:
        s_t = cur
        e_t = cur + cycle_ms
        if e_t > 0 and s_t < total_dur_ms:
            events.append(
                f"Dialogue: 2,{ms_to_ass_time(max(0, s_t))},{ms_to_ass_time(min(total_dur_ms, e_t))},"
                f"Watermark,,0,0,0,,{{\\an5\\move({p0[0]},{p0[1]},{p1[0]},{p1[1]})}}{txt}\n"
            )
        cur += cycle_ms
    return events


def write_ass_from_spec(
    spec: RenderSpec,
    out_ass_path: str | Path,
    *,
    render_width: Optional[int] = None,
    render_height: Optional[int] = None,
    time_offset_ms: int = 0,
    window_end_ms: Optional[int] = None,
) -> Optional[Path]:
    """
    Generate the canonical UTF-8-SIG `.ass` script from `RenderSpec`.
    When `time_offset_ms` / `window_end_ms` are supplied (for chunked export), events are
    clipped and shifted cleanly relative to the chunk's `0ms` start so chunk joins are seamless.
    Returns `None` if neither subtitles nor watermark are active.
    """
    has_subs = bool(spec.burn_subtitles and spec.subtitle_events)
    has_wm = bool(spec.text_watermark and spec.text_watermark.text.strip())
    if not has_subs and not has_wm:
        return None

    vid_w = max(16, int(render_width or spec.crop_scale.target_width or 1280))
    vid_h = max(16, int(render_height or spec.crop_scale.target_height or 720))

    styles = dict(spec.subtitle_styles or {"default": SubtitleStyleSpec()})
    if "default" not in styles:
        styles["default"] = SubtitleStyleSpec()

    style_lines: List[str] = []
    style_meta: Dict[str, Tuple[SubtitleStyleSpec, int, int]] = {}
    for sid, st in styles.items():
        s_line, font_px, margin_h = _style_to_ass_line(sid, st, vid_w, vid_h)
        style_lines.append(s_line)
        style_meta[sid] = (st, font_px, margin_h)

    if has_wm and spec.text_watermark is not None:
        wm = spec.text_watermark
        wm_px = max(14, int(round((wm.size_pct / 100.0) * min(vid_w, vid_h))))
        wm_prim = hex_to_ass_bgr(wm.color, wm.opacity)
        wm_out = hex_to_ass_bgr("#000000", wm.opacity * 0.85)
        style_lines.append(
            f"Style: Watermark,{wm.font_family},{wm_px},{wm_prim},&H000000FF,{wm_out},&H00000000,"
            f"-1,0,0,0,100,100,0,0,1,2,1,5,10,10,10,1"
        )

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {vid_w}\n"
        f"PlayResY: {vid_h}\n"
        "WrapStyle: 1\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        + "\n".join(style_lines)
        + "\n\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    events: List[str] = []
    if has_subs:
        for ev in spec.subtitle_events:
            s_ms = int(ev.start_ms)
            e_ms = int(ev.end_ms)
            if e_ms <= time_offset_ms:
                continue
            if window_end_ms is not None and s_ms >= window_end_ms:
                continue
            rel_s = max(0, s_ms - time_offset_ms)
            rel_e = (min(e_ms, window_end_ms) if window_end_ms is not None else e_ms) - time_offset_ms
            if rel_e <= rel_s:
                continue
            st_obj, _, _ = style_meta.get(ev.style_id, style_meta["default"])
            wrapped = wrap_khmer_for_ass(
                ev.text,
                max_chars_per_line=st_obj.max_chars_per_line,
                max_lines=st_obj.max_lines,
            )
            if not wrapped:
                continue
            ass_body = r"\N".join(escape_ass_text(w) for w in wrapped)
            pos_tag = ""
            if ev.pos_x_pct is not None and ev.pos_y_pct is not None:
                px = int(round((ev.pos_x_pct / 100.0) * vid_w))
                py = int(round((ev.pos_y_pct / 100.0) * vid_h))
                pos_tag = f"{{\\pos({px},{py})}}"
            style_name = ev.style_id if ev.style_id in styles else "default"
            events.append(
                f"Dialogue: 0,{ms_to_ass_time(rel_s)},{ms_to_ass_time(rel_e)},{style_name},,0,0,0,,{pos_tag}{ass_body}\n"
            )

    if has_wm and spec.text_watermark is not None:
        chunk_dur = (
            max(1000, window_end_ms - time_offset_ms)
            if window_end_ms is not None
            else max(10000, int(spec.source_duration_ms or 60000))
        )
        events.extend(_build_watermark_events(spec.text_watermark, vid_w, vid_h, chunk_dur, time_offset_ms=time_offset_ms))

    dest = Path(out_ass_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(header + "".join(events), encoding="utf-8-sig")
    return dest
