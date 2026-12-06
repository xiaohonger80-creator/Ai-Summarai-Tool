# -*- coding: utf-8 -*-
"""
core/export_v2/render_spec.py
Serializable `RenderSpec` (Pydantic v2 -> JSON): the SINGLE SOURCE OF TRUTH consumed by
BOTH Preview frame/audio rendering and Final Export. Every spatial dimension & font size is
stored RELATIVE (% of target video width/height) and resolved deterministically at render time.
"""

from __future__ import annotations

import json
import wave
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from core.sub_styles import get_sub_style


class SubtitleStyleSpec(BaseModel):
    style_id: str = "default"
    font_family: str = "Noto Sans Khmer"
    font_file: str = ""
    font_size_pct: float = Field(default=5.0, ge=1.0, le=18.0, description="Font size as % of target height")
    primary_color: str = "#FFFFFF"
    outline_color: str = "#000000"
    back_color: str = "#000000"
    back_alpha: float = Field(default=0.55, ge=0.0, le=1.0)
    outline_pct: float = Field(default=0.25, ge=0.0, le=2.0, description="Outline thickness as % of target height")
    shadow_pct: float = Field(default=0.18, ge=0.0, le=2.0, description="Shadow offset as % of target height")
    bold: bool = True
    italic: bool = False
    border_style: int = Field(default=3, description="3 = opaque box fill, 1 = outline + shadow")
    alignment: int = Field(default=2, ge=1, le=9, description="ASS alignment 1..9 (2 = bottom-center)")
    margin_h_pct: float = Field(default=6.0, ge=0.0, le=30.0)
    margin_v_pct: float = Field(default=8.0, ge=1.0, le=90.0, description="Vertical margin % from alignment edge")
    max_lines: int = Field(default=2, ge=1, le=5)
    max_chars_per_line: int = Field(default=34, ge=10, le=80)


class SubtitleEventSpec(BaseModel):
    id: int
    start_ms: int = Field(..., ge=0)
    end_ms: int = Field(..., ge=0)
    text: str
    style_id: str = "default"
    pos_x_pct: Optional[float] = None
    pos_y_pct: Optional[float] = None


class MaskRegionSpec(BaseModel):
    x_pct: float = Field(default=5.0, ge=0.0, le=98.0)
    y_pct: float = Field(default=76.0, ge=0.0, le=98.0)
    w_pct: float = Field(default=90.0, ge=1.0, le=100.0)
    h_pct: float = Field(default=16.0, ge=1.0, le=100.0)
    mode: Literal["blur", "solid"] = "blur"
    strength: float = Field(default=0.80, ge=0.05, le=1.0)
    color: str = "#000000"
    start_ms: Optional[int] = None
    end_ms: Optional[int] = None


class WatermarkOverlaySpec(BaseModel):
    text: str = ""
    font_family: str = "Noto Sans Khmer"
    x_pct: float = Field(default=50.0, ge=2.0, le=98.0)
    y_pct: float = Field(default=12.0, ge=2.0, le=98.0)
    size_pct: float = Field(default=3.5, ge=1.0, le=14.0)
    opacity: float = Field(default=0.75, ge=0.05, le=1.0)
    color: str = "#FFFFFF"
    direction: Literal["static", "left_right", "right_left", "top_bottom", "bottom_top", "bounce_lr", "bounce_tb"] = "left_right"
    speed_px_720: float = Field(default=120.0, ge=10.0, le=600.0)


class DubClipSpec(BaseModel):
    id: int
    file_path: str
    start_ms: int = Field(..., ge=0)
    duration_ms: int = Field(default=0, ge=0)
    gain: float = Field(default=1.9, ge=0.0, le=6.0)
    speed: float = Field(default=1.0, ge=0.25, le=4.0)


class CropScaleSpec(BaseModel):
    aspect_ratio: Literal["original", "16:9", "9:16", "1:1"] = "original"
    target_width: int = Field(default=0, ge=0)
    target_height: int = Field(default=0, ge=0)
    fps: float = Field(default=0.0, ge=0.0, description="0 = source CFR nominal fps")
    rotation: int = Field(default=0, description="Normalized clockwise degrees: 0, 90, 180, 270")
    scale_flags: str = "bicubic"
    sar_one: bool = True
    pixel_format: str = "yuv420p"
    color_space: str = "bt709"
    color_primaries: str = "bt709"
    color_trc: str = "bt709"
    color_range: str = "tv"


class AudioMixSpec(BaseModel):
    orig_gain: float = Field(default=0.25, ge=0.0, le=3.0)
    mute_original: bool = False
    custom_bgm_path: str = ""
    custom_bgm_gain: float = Field(default=0.18, ge=0.0, le=3.0)
    duck_under_dub: bool = True
    duck_threshold: float = Field(default=0.015, ge=0.001, le=0.5)
    duck_ratio: float = Field(default=8.0, ge=1.0, le=20.0)
    duck_attack_ms: float = Field(default=40.0, ge=5.0, le=500.0)
    duck_release_ms: float = Field(default=250.0, ge=20.0, le=2000.0)
    loudnorm_i: float = Field(default=-16.0, ge=-30.0, le=-5.0)
    loudnorm_tp: float = Field(default=-1.5, ge=-6.0, le=-0.1)
    loudnorm_lra: float = Field(default=11.0, ge=1.0, le=20.0)
    sample_rate: int = 48000
    channels: int = 2


class RenderSpec(BaseModel):
    schema_version: str = "2.0.0"
    source_path: str
    output_path: str = ""
    burn_subtitles: bool = True
    has_source_audio: bool = True
    source_duration_ms: int = Field(default=0, ge=0)
    trim_start_ms: int = Field(default=0, ge=0)
    trim_end_ms: int = Field(default=0, ge=0)
    crop_scale: CropScaleSpec = Field(default_factory=CropScaleSpec)
    subtitle_styles: Dict[str, SubtitleStyleSpec] = Field(default_factory=lambda: {"default": SubtitleStyleSpec()})
    subtitle_events: List[SubtitleEventSpec] = Field(default_factory=list)
    masks: List[MaskRegionSpec] = Field(default_factory=list)
    text_watermark: Optional[WatermarkOverlaySpec] = None
    dub_clips: List[DubClipSpec] = Field(default_factory=list)
    audio: AudioMixSpec = Field(default_factory=AudioMixSpec)
    fonts_dir: str = "assets/fonts"
    profile: str = "auto"
    encoder: str = "auto"

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.model_dump(), ensure_ascii=False, indent=indent)

    def save_json(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.to_json(), encoding="utf-8")
        return p

    @classmethod
    def load_json(cls, path: str | Path) -> "RenderSpec":
        return cls.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


def _ass_color_to_hex(ass_bgr: str, default: str = "#FFFFFF") -> tuple[str, float]:
    """Convert ASS `&HAABBGGRR` into `(#RRGGBB, opacity 0..1)`."""
    raw = str(ass_bgr or "").strip().upper().replace("&H", "")
    if len(raw) == 6:
        b, g, r = raw[0:2], raw[2:4], raw[4:6]
        return f"#{r}{g}{b}", 1.0
    if len(raw) == 8:
        a = int(raw[0:2], 16)
        b, g, r = raw[2:4], raw[4:6], raw[6:8]
        return f"#{r}{g}{b}", round(max(0.0, min(1.0, 1.0 - (a / 255.0))), 3)
    return default, 1.0


def _compute_target_dims(
    src_w: int,
    src_h: int,
    ratio: str,
    resolution: str,
    max_height_cap: int = 0,
) -> tuple[int, int]:
    """Compute exact cropped & capped target `(width, height)` divisible by 2."""
    sw = max(16, int(src_w or 1280))
    sh = max(16, int(src_h or 720))

    if ratio == "9:16":
        cw = min(sw, int(sh * 9 / 16))
        ch = sh
    elif ratio == "1:1":
        cw = ch = min(sw, sh)
    elif ratio == "16:9":
        cw = sw
        ch = min(sh, int(sw * 9 / 16))
    else:
        cw, ch = sw, sh

    is_portrait = ch > cw
    rk = str(resolution or "original").lower().strip()
    if rk in ("2k", "1440p"):
        tw, th = (1440, 2560) if is_portrait else ((1440, 1440) if cw == ch else (2560, 1440))
    elif rk in ("1080p", "fhd"):
        tw, th = (1080, 1920) if is_portrait else ((1080, 1080) if cw == ch else (1920, 1080))
    elif rk in ("720p", "hd"):
        tw, th = (720, 1280) if is_portrait else ((720, 720) if cw == ch else (1280, 720))
    elif rk in ("480p", "preview"):
        if is_portrait:
            th = 480
            tw = int(round(480 * (cw / max(1, ch))))
        else:
            th = 480
            tw = int(round(480 * (cw / max(1, ch))))
    else:
        tw, th = cw, ch

    # Apply profile max_height cap without distorting aspect ratio
    if max_height_cap and th > max_height_cap:
        scale_r = float(max_height_cap) / float(max(1, th))
        tw = int(round(tw * scale_r))
        th = int(max_height_cap)

    tw = max(16, (tw // 2) * 2)
    th = max(16, (th // 2) * 2)
    return tw, th


def build_render_spec_from_project(
    *,
    video_path: str,
    segments: List[Dict[str, Any]],
    edits: Optional[Dict[str, Any]] = None,
    output_path: str = "",
    resolution: str = "original",
    fps: str = "original",
    bgm_volume: float = 0.25,
    voice_gain: float = 1.9,
    profile: str = "auto",
    encoder: str = "auto",
    max_height_cap: int = 0,
    fonts_dir: str = "assets/fonts",
) -> RenderSpec:
    """
    Build a canonical `RenderSpec` from UI `edits`, database `segments`, and probe metadata.
    Notice: Preview and Export BOTH call this same builder so sizes, margins, crops,
    colors, subtitle wrapping, and audio gains stay 100% consistent.
    """
    from core.export_v2.capabilities import probe_source_video, resolve_fonts_dir

    ed = dict(edits or {})
    meta = probe_source_video(video_path)
    ratio_raw = str(ed.get("aspect_ratio") or "original").split(" ")[0].strip()
    ratio = ratio_raw if ratio_raw in ("original", "16:9", "9:16", "1:1") else "original"
    tw, th = _compute_target_dims(meta["width"], meta["height"], ratio, resolution, max_height_cap=max_height_cap)

    # Resolve target CFR framerate
    fps_str = str(fps or "original").strip()
    try:
        fps_num = float(fps_str) if fps_str not in ("", "original", "auto") else float(meta["fps"] or 30.0)
    except Exception:
        fps_num = float(meta["fps"] or 30.0)
    fps_num = max(15.0, min(60.0, fps_num))

    # Resolve Khmer subtitle style -> % relative geometry
    style_key = str(ed.get("sub_style") or "classic_box")
    st = get_sub_style(style_key)
    req_font = str(ed.get("sub_font_family") or "").strip() or str(st.get("font") or "Noto Sans Khmer")
    eff_fonts_dir, resolved_font, font_file, _ = resolve_fonts_dir(fonts_dir, req_font)

    # Legacy `sub_font_size` defaulted around 24 against a 480 reference height -> convert cleanly to % of height!
    raw_fs = float(ed.get("sub_font_size") if ed.get("sub_font_size") is not None else 24.0)
    font_size_pct = max(2.2, min(14.0, round((raw_fs / 480.0) * 100.0, 2)))
    sub_y = max(0.08, min(0.95, float(ed.get("sub_y") if ed.get("sub_y") is not None else 0.85)))
    margin_v_pct = max(2.0, min(88.0, round((1.0 - sub_y) * 100.0, 2)))

    sub_color = str(ed.get("sub_color") or "").strip()
    if style_key == "classic_box" and sub_color:
        prim_hex = sub_color
        border_style = 3 if int(ed.get("sub_bg", 1)) else 1
    else:
        prim_hex, _ = _ass_color_to_hex(st.get("primary", "&H00FFFFFF"), "#FFFFFF")
        border_style = int(st.get("border_style", 1))

    outline_hex, _ = _ass_color_to_hex(st.get("outline_col", "&H00000000"), "#000000")
    back_hex, back_alpha = _ass_color_to_hex(st.get("back_col", "&H48000000"), "#000000")
    outline_px = float(ed.get("sub_outline") if ed.get("sub_outline") is not None else st.get("outline", 2))

    default_style = SubtitleStyleSpec(
        style_id="default",
        font_family=resolved_font,
        font_file=font_file,
        font_size_pct=font_size_pct,
        primary_color=prim_hex,
        outline_color=outline_hex,
        back_color=back_hex,
        back_alpha=max(0.20, back_alpha) if border_style == 3 else back_alpha,
        outline_pct=round(max(0.0, (outline_px / 480.0) * 100.0), 3),
        shadow_pct=round(max(0.0, (float(st.get("shadow", 2)) / 480.0) * 100.0), 3),
        bold=bool(st.get("bold", 1)),
        border_style=border_style,
        alignment=2,
        margin_h_pct=6.5,
        margin_v_pct=margin_v_pct,
        max_lines=2,
        max_chars_per_line=34,
    )

    raw_dub_vol = ed.get("dub_volume")
    try:
        eff_clip_gain = float(raw_dub_vol) * 1.9 if raw_dub_vol not in (None, "") else float(voice_gain)
    except Exception:
        eff_clip_gain = float(voice_gain)

    sub_events: List[SubtitleEventSpec] = []
    dub_clips: List[DubClipSpec] = []
    for idx, seg in enumerate(segments or [], start=1):
        sid = int(seg.get("id") or idx)
        s_ms = max(0, int(seg.get("final_start_ms") or seg.get("target_start_ms") or seg.get("start_ms") or 0))
        e_ms = max(s_ms + 250, int(seg.get("final_end_ms") or seg.get("end_ms") or (s_ms + 1500)))
        txt = str(seg.get("kh_text") or seg.get("zh_text") or seg.get("text") or "").strip()
        if txt:
            sub_events.append(SubtitleEventSpec(id=sid, start_ms=s_ms, end_ms=e_ms, text=txt, style_id="default"))
        tts_p = str(seg.get("tts_audio_path") or "").strip()
        if tts_p and Path(tts_p).exists() and Path(tts_p).stat().st_size > 128:
            dur_ms = int(seg.get("tts_duration_ms") or 0)
            if dur_ms <= 0 and tts_p.lower().endswith(".wav"):
                try:
                    with wave.open(tts_p, "rb") as _wf:
                        fr = _wf.getframerate()
                        nf = _wf.getnframes()
                        if fr > 0 and nf > 0:
                            dur_ms = int(round((nf / float(fr)) * 1000.0))
                except Exception:
                    dur_ms = 0
            dub_clips.append(
                DubClipSpec(
                    id=sid,
                    file_path=tts_p,
                    start_ms=s_ms,
                    duration_ms=dur_ms,
                    gain=max(0.0, eff_clip_gain),
                    speed=float(seg.get("dub_speed") or 1.0),
                )
            )

    # Masks (% relative coordinates)
    mask_specs: List[MaskRegionSpec] = []
    raw_masks = ed.get("masks_json")
    parsed_masks = []
    if raw_masks:
        try:
            parsed_masks = json.loads(raw_masks) if isinstance(raw_masks, str) else list(raw_masks)
        except Exception:
            parsed_masks = []
    if not parsed_masks and ed.get("mask_enabled", 0):
        parsed_masks = [{
            "enabled": 1,
            "mode": ed.get("mask_mode", "blur"),
            "x": float(ed.get("mask_x", 0.05)),
            "y": float(ed.get("mask_y", 0.78)),
            "w": float(ed.get("mask_w", 0.90)),
            "h": float(ed.get("mask_h", 0.14)),
            "strength": float(ed.get("mask_strength", 0.75)),
            "color": str(ed.get("mask_color", "#000000")),
        }]
    for m in parsed_masks:
        if not isinstance(m, dict) or not m.get("enabled", 1):
            continue
        mask_specs.append(
            MaskRegionSpec(
                x_pct=round(max(0.0, min(98.0, float(m.get("x", 0.05)) * 100.0)), 2),
                y_pct=round(max(0.0, min(98.0, float(m.get("y", 0.78)) * 100.0)), 2),
                w_pct=round(max(2.0, min(100.0, float(m.get("w", 0.90)) * 100.0)), 2),
                h_pct=round(max(2.0, min(100.0, float(m.get("h", 0.14)) * 100.0)), 2),
                mode="solid" if str(m.get("mode", "blur")).lower() == "solid" else "blur",
                strength=max(0.1, min(1.0, float(m.get("strength", 0.75)))),
                color=str(m.get("color", "#000000")),
            )
        )

    wm_spec = None
    if bool(ed.get("text_wm_enabled", 0)) and str(ed.get("text_wm_text") or "").strip():
        wm_raw_sz = float(ed.get("text_wm_size") or 28.0)
        wm_spec = WatermarkOverlaySpec(
            text=str(ed["text_wm_text"]).strip(),
            font_family=str(ed.get("text_wm_font") or resolved_font).strip() or resolved_font,
            x_pct=round(max(2.0, min(98.0, float(ed.get("text_wm_x", 0.50) or 0.50) * 100.0)), 2),
            y_pct=round(max(2.0, min(98.0, float(ed.get("text_wm_y", 0.12) or 0.12) * 100.0)), 2),
            size_pct=round(max(1.5, min(12.0, (wm_raw_sz / 720.0) * 100.0)), 2),
            opacity=max(0.05, min(1.0, float(ed.get("text_wm_opacity", 0.75) or 0.75))),
            color=str(ed.get("text_wm_color") or "#FFFFFF"),
            direction=str(ed.get("text_wm_direction", "left_right") or "left_right").lower().strip(),  # type: ignore[arg-type]
            speed_px_720=max(20.0, min(500.0, float(ed.get("text_wm_speed", 120) or 120))),
        )

    is_orig_muted = bool(ed.get("mute_original_audio", 0)) or bool(ed.get("dubbed_no_orig_audio", 0)) or float(bgm_volume) <= 0.001
    if bool(ed.get("keep_bgm_only", 0)) and float(bgm_volume) <= 0.001:
        is_orig_muted = False
        bgm_volume = max(0.30, float(ed.get("orig_volume") or 0.35))

    return RenderSpec(
        source_path=str(video_path),
        output_path=str(output_path or ""),
        burn_subtitles=bool(ed.get("burn_subs", 1)),
        has_source_audio=bool(meta["has_audio"]),
        source_duration_ms=int(meta["duration_ms"]),
        trim_start_ms=max(0, int(ed.get("trim_start_ms") or 0)),
        trim_end_ms=max(0, int(ed.get("trim_end_ms") or 0)),
        crop_scale=CropScaleSpec(
            aspect_ratio=ratio,  # type: ignore[arg-type]
            target_width=tw,
            target_height=th,
            fps=round(fps_num, 3),
            rotation=int(meta["rotation"]),
        ),
        subtitle_styles={"default": default_style},
        subtitle_events=sub_events,
        masks=mask_specs,
        text_watermark=wm_spec,
        dub_clips=dub_clips,
        audio=AudioMixSpec(
            orig_gain=0.0 if is_orig_muted else float(bgm_volume),
            mute_original=is_orig_muted,
            custom_bgm_path=str(ed.get("custom_bgm_path") or ""),
            custom_bgm_gain=float(ed.get("custom_bgm_vol") or 0.18),
            duck_under_dub=bool(ed.get("auto_ducking", 1)) and bool(dub_clips),
        ),
        fonts_dir=eff_fonts_dir,
        profile=profile,
        encoder=encoder,
    )
