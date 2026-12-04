# -*- coding: utf-8 -*-
"""
core/export_v2/__init__.py
Single-Source-of-Truth (`RenderSpec`) Video Export & Preview Parity Engine (v2).
"""

from core.export_v2.render_spec import (
    AudioMixSpec,
    CropScaleSpec,
    DubClipSpec,
    MaskRegionSpec,
    RenderSpec,
    SubtitleEventSpec,
    SubtitleStyleSpec,
    WatermarkOverlaySpec,
    build_render_spec_from_project,
)
from core.export_v2.capabilities import (
    check_ffmpeg_capabilities,
    detect_best_encoder,
    load_export_config,
    probe_source_video,
    resolve_export_profile,
    resolve_fonts_dir,
)

__all__ = [
    "AudioMixSpec",
    "CropScaleSpec",
    "DubClipSpec",
    "MaskRegionSpec",
    "RenderSpec",
    "SubtitleEventSpec",
    "SubtitleStyleSpec",
    "WatermarkOverlaySpec",
    "build_render_spec_from_project",
    "check_ffmpeg_capabilities",
    "detect_best_encoder",
    "load_export_config",
    "probe_source_video",
    "resolve_export_profile",
    "resolve_fonts_dir",
]
