# -*- coding: utf-8 -*-
"""
core/translators/dub_fit.py
Stage 6 — Khmer grapheme-cluster CPS timing fit + pause/emphasis markers.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.translators.auto_checks import count_khmer_graphemes, sanitize_khmer_unicode
from core.translators.gemini_structured import (
    StructuredLLMRunner,
    load_prompt_template,
    load_v2_config,
)
from core.translators.v2_schemas import (
    CleanSegment,
    DubFitBatchOutput,
    DubFitLine,
    RewrittenLine,
    UnderstoodLine,
)


def _voice_bounds(seg: CleanSegment, cfg: Dict[str, Any]) -> Tuple[float, float, float]:
    dub_cfg = cfg.get("dubbing", {})
    voices = dub_cfg.get("voices", {}) or {}
    vkey = seg.voice_override or dub_cfg.get("default_voice", "km-KH-SreymomNeural")
    v_info = voices.get(vkey) or voices.get(dub_cfg.get("default_voice", ""), {}) or {}
    return (
        float(v_info.get("target_cps", 8.5)),
        float(v_info.get("min_cps", 4.5)),
        float(v_info.get("max_cps", 11.5)),
    )


def _apply_prosody_markers(kh_text: str, u: Optional[UnderstoodLine]) -> str:
    """Inject subtle pause (`...`) or emotional intensity punctuation for TTS."""
    t = sanitize_khmer_unicode(kh_text)
    if not t or u is None:
        return t
    if u.is_question and not t.endswith(("?", "!")):
        t = t.rstrip("។៕., ") + "?"
    elif u.emotion in ("angry", "furious", "shocked", "urgent") and not t.endswith(("!", "?", "...", "…")):
        t = t.rstrip("។៕., ") + "!"
    elif u.needs_pause_after and not t.endswith(("...", "…", "!", "?")):
        t = t.rstrip("។៕., ") + "..."
    return t


def fit_dubbing_timing(
    segments: List[CleanSegment],
    understood: Dict[int, UnderstoodLine],
    rewritten: Dict[int, RewrittenLine],
    runner: StructuredLLMRunner,
    *,
    config: Optional[Dict[str, Any]] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    cancel_event: Any = None,
) -> Dict[int, Dict[str, Any]]:
    """
    Stage 6 entrypoint:
      - Computes Khmer grapheme cluster count & CPS per calibrated voice.
      - Sends ONLY out-of-tolerance lines to `model_fit` (`prompts/fit_v2.md`).
      - Inserts natural TTS pause / emphasis markers without clipping meaning.
    """
    cfg = config or load_v2_config()
    trans_cfg = cfg.get("translation", {})
    tol_pct = float(cfg.get("dubbing", {}).get("tolerance_pct", 12))
    model_fit = str(trans_cfg.get("model_fit", "gemini-2.5-flash-lite"))
    temp_fit = float(trans_cfg.get("temperature_fit", 0.20))
    p_ver, p_tmpl = load_prompt_template("fit_v2.md")

    fit_results: Dict[int, Dict[str, Any]] = {}
    need_llm_fit: List[Dict[str, Any]] = []
    seg_by_id = {s.id: s for s in segments}

    for s in segments:
        u = understood.get(s.id)
        rw = rewritten.get(s.id)
        kh_base = _apply_prosody_markers(rw.kh_spoken if rw else "", u)
        dur_s = max(0.5, (s.end_ms - s.start_ms) / 1000.0)
        target_cps, min_cps, max_cps = _voice_bounds(s, cfg)
        target_g = max(3, int(round(dur_s * target_cps)))
        min_g = max(2, int(round(target_g * (1.0 - tol_pct / 100.0))))
        max_g = max(min_g + 2, int(round(target_g * (1.0 + tol_pct / 100.0))))
        actual_g = count_khmer_graphemes(kh_base)
        cps = round(actual_g / dur_s, 2)

        fit_results[s.id] = {
            "kh_dub": kh_base,
            "graphemes": actual_g,
            "target_graphemes": target_g,
            "min_graphemes": min_g,
            "max_graphemes": max_g,
            "cps": cps,
            "min_cps": min_cps,
            "max_cps": max_cps,
            "timing_warn": (cps > max_cps * 1.15) or (cps < min_cps * 0.55 and dur_s >= 2.0),
        }

        if kh_base and ((actual_g > max_g and cps > max_cps) or (actual_g < min_g and dur_s >= 2.0 and cps < min_cps)):
            need_llm_fit.append({
                "id": s.id,
                "dur_s": round(dur_s, 2),
                "intent_en": u.intent_en if u else s.text,
                "emotion": u.emotion if u else "neutral",
                "current_kh": kh_base,
                "actual_graphemes": actual_g,
                "min_graphemes": min_g,
                "target_graphemes": target_g,
                "max_graphemes": max_g,
                "direction": "shorten" if actual_g > max_g else "expand",
            })

    if need_llm_fit and not getattr(runner, "fatal_error", "") and not (cancel_event is not None and cancel_event.is_set()):
        if progress_cb:
            progress_cb(85, f"Stage 6 Fitting duration for {len(need_llm_fit)} line(s)...")

        def _build_fit_prompt(sub_items: List[Dict[str, Any]]) -> str:
            return p_tmpl.format(fit_payload=json.dumps(sub_items, ensure_ascii=False, indent=2))

        fitted_rows: List[DubFitLine] = []
        fit_batch_sz = max(1, min(15, int(trans_cfg.get("batch_size", 10))))
        for f_start in range(0, len(need_llm_fit), fit_batch_sz):
            if (cancel_event is not None and cancel_event.is_set()) or getattr(runner, "fatal_error", ""):
                break
            f_chunk = need_llm_fit[f_start : f_start + fit_batch_sz]
            try:
                f_res = runner.generate_batch_with_split(
                    stage="dub_fit",
                    items=f_chunk,
                    build_prompt_fn=_build_fit_prompt,
                    schema_cls=DubFitBatchOutput,
                    list_field="items",
                    model_name=model_fit,
                    prompt_version=p_ver,
                    temperature=temp_fit,
                    system_instruction="Adjust spoken Khmer length to fit dubbing slot cleanly. Output strict JSON.",
                )
                fitted_rows.extend(f_res)
            except Exception:
                pass

        for row in fitted_rows:
            sid = int(row.id)
            if sid not in fit_results or not row.kh_dub_fit.strip():
                continue
            s = seg_by_id[sid]
            u = understood.get(sid)
            new_kh = _apply_prosody_markers(row.kh_dub_fit, u)
            dur_s = max(0.5, (s.end_ms - s.start_ms) / 1000.0)
            target_cps, min_cps, max_cps = _voice_bounds(s, cfg)
            new_g = count_khmer_graphemes(new_kh)
            new_cps = round(new_g / dur_s, 2)
            # Accept edit only if it improved closeness to target_graphemes or kept non-empty valid Khmer
            old_dist = abs(fit_results[sid]["graphemes"] - fit_results[sid]["target_graphemes"])
            new_dist = abs(new_g - fit_results[sid]["target_graphemes"])
            if new_dist <= old_dist or fit_results[sid]["timing_warn"]:
                fit_results[sid]["kh_dub"] = new_kh
                fit_results[sid]["graphemes"] = new_g
                fit_results[sid]["cps"] = new_cps
                fit_results[sid]["timing_warn"] = (new_cps > max_cps * 1.15) or (new_cps < min_cps * 0.55 and dur_s >= 2.0)

    return fit_results
