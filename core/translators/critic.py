# -*- coding: utf-8 -*-
"""
core/translators/critic.py
Stage 5 — Flagged-only Critic loop (runs AFTER Stage 4 deterministic auto-checks).
Only lines flagged by code checks are sent to `model_critic`, reducing latency/cost while
fixing real Khmer defects (max 2 loops back to Stage 3 Rewrite).
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.translators.auto_checks import (
    count_khmer_graphemes,
    run_auto_checks_on_line,
    sanitize_khmer_unicode,
)
from core.translators.gemini_structured import (
    StructuredLLMRunner,
    load_prompt_template,
    load_v2_config,
)
from core.translators.rewrite import _target_graphemes_for_segment, rewrite_to_spoken_khmer
from core.translators.story_bible import format_bible_summary
from core.translators.v2_schemas import (
    AutoCheckFlag,
    CleanSegment,
    CriticBatchOutput,
    CriticReviewLine,
    RewrittenLine,
    StoryBible,
    UnderstoodLine,
)


def _select_voice_cps(seg: CleanSegment, cfg: Dict[str, Any]) -> float:
    dub_cfg = cfg.get("dubbing", {})
    voices = dub_cfg.get("voices", {}) or {}
    vkey = seg.voice_override or dub_cfg.get("default_voice", "km-KH-SreymomNeural")
    v_info = voices.get(vkey) or voices.get(dub_cfg.get("default_voice", ""), {}) or {"target_cps": 8.5}
    return float(v_info.get("target_cps", 8.5))


def collect_auto_flags(
    segments: List[CleanSegment],
    rewritten: Dict[int, RewrittenLine],
    bible: StoryBible,
    cfg: Dict[str, Any],
) -> Dict[int, List[AutoCheckFlag]]:
    """Run deterministic Stage 4 checks on every segment before Critic LLM sees anything."""
    glossary = bible.glossary_dict()
    # Stage 4 pre-Critic length gate flags severe overflows (>40% over target)
    # while fine +/-12% pacing adjustments are handled cleanly in Stage 6 Dub Fit.
    tol_pct = max(40.0, float(cfg.get("dubbing", {}).get("tolerance_pct", 12)) * 3.0)
    out: Dict[int, List[AutoCheckFlag]] = {}
    prev_kh = ""
    prev_src = ""
    for s in segments:
        rw = rewritten.get(s.id)
        kh = rw.kh_spoken if rw else ""
        dur_s = max(0.5, (s.end_ms - s.start_ms) / 1000.0)
        cps = _select_voice_cps(s, cfg)
        flags = run_auto_checks_on_line(
            kh_text=kh,
            source_text=s.text,
            dur_s=dur_s,
            target_cps=cps,
            tolerance_pct=tol_pct,
            prev_kh_text=prev_kh,
            prev_source_text=prev_src,
            glossary=glossary,
        )
        if flags:
            out[s.id] = flags
        prev_kh = kh
        prev_src = s.text
    return out


def review_and_refine_flagged_lines(
    segments: List[CleanSegment],
    understood: Dict[int, UnderstoodLine],
    rewritten: Dict[int, RewrittenLine],
    bible: StoryBible,
    speaker_map: Dict[int, Tuple[str, str]],
    runner: StructuredLLMRunner,
    *,
    tm: Any = None,
    config: Optional[Dict[str, Any]] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    cancel_event: Any = None,
) -> Tuple[Dict[int, RewrittenLine], Dict[int, float], Dict[int, List[str]]]:
    """
    Stage 4 + Stage 5 controller:
      - Run Stage 4 deterministic checks across all lines.
      - Send ONLY flagged lines to `model_critic`.
      - For lines scoring `< score_threshold` (default 8), loop back to Stage 3 Rewrite
        up to `max_loops` (default 2).
      - Returns `(updated_rewritten, scores_by_id, final_flags_by_id)`.
    """
    cfg = config or load_v2_config()
    trans_cfg = cfg.get("translation", {})
    critic_cfg = cfg.get("critic", {})
    threshold = int(critic_cfg.get("score_threshold", 8))
    max_loops = max(0, min(2, int(critic_cfg.get("max_loops", 2))))
    model_critic = str(trans_cfg.get("model_critic", "gemini-2.5-flash"))
    temp_critic = float(trans_cfg.get("temperature_critic", 0.15))

    p_ver, p_tmpl = load_prompt_template("critic_v2.md")
    bible_summary = format_bible_summary(bible)
    seg_by_id = {s.id: s for s in segments}

    scores: Dict[int, float] = {s.id: 9.0 for s in segments}
    flags_map: Dict[int, List[AutoCheckFlag]] = {}
    retried_prev: set[int] = set()

    for loop_idx in range(max_loops + 1):
        if cancel_event is not None and cancel_event.is_set():
            break

        flags_map = collect_auto_flags(segments, rewritten, bible, cfg)
        flagged_ids = list(flags_map.keys())
        for sid in retried_prev:
            if sid not in flags_map:
                scores[sid] = max(float(threshold), 9.0)

        if progress_cb:
            progress_cb(
                68 + min(12, loop_idx * 4),
                f"Stage 4/5 Checks pass {loop_idx + 1}: {len(flagged_ids)}/{len(segments)} lines flagged",
            )

        if not flagged_ids:
            # Clean sweep: no deterministic flags remain
            for s in segments:
                scores.setdefault(s.id, 9.2)
            break

        # Evaluate ONLY Stage-4-flagged lines with non-empty Khmer (empty lines go to fast batch fallback)
        if getattr(runner, "fatal_error", ""):
            for sid in flagged_ids:
                scores[sid] = 5.0
            break

        critic_payload: List[Dict[str, Any]] = []
        for sid in flagged_ids:
            kh = rewritten[sid].kh_spoken if sid in rewritten else ""
            if not kh.strip():
                scores[sid] = 4.0
                continue
            s = seg_by_id[sid]
            u = understood.get(sid)
            sp, addr = speaker_map.get(sid, (s.speaker, "LISTENER"))
            critic_payload.append({
                "id": sid,
                "source_text": s.text,
                "intent_en": u.intent_en if u else s.text,
                "speaker": u.speaker if u else sp,
                "addressee": u.addressee if u else addr,
                "register": u.speech_register if u else "casual",
                "kh_spoken": kh,
                "target_graphemes": _target_graphemes_for_segment(s, cfg),
                "actual_graphemes": count_khmer_graphemes(kh),
                "auto_flags": [f"[{f.code}] {f.message}" for f in flags_map[sid]],
            })

        if not critic_payload:
            break

        def _build_critic_prompt(sub_items: List[Dict[str, Any]]) -> str:
            return p_tmpl.format(
                story_bible_summary=bible_summary,
                score_threshold=threshold,
                flagged_lines=json.dumps(sub_items, ensure_ascii=False, indent=2),
            )

        reviews: List[CriticReviewLine] = []
        critic_batch_sz = max(1, min(15, int(trans_cfg.get("batch_size", 10))))
        for c_start in range(0, len(critic_payload), critic_batch_sz):
            if (cancel_event is not None and cancel_event.is_set()) or getattr(runner, "fatal_error", ""):
                break
            c_chunk = critic_payload[c_start : c_start + critic_batch_sz]
            try:
                c_res = runner.generate_batch_with_split(
                    stage="critic",
                    items=c_chunk,
                    build_prompt_fn=_build_critic_prompt,
                    schema_cls=CriticBatchOutput,
                    list_field="reviews",
                    model_name=model_critic,
                    prompt_version=p_ver,
                    temperature=temp_critic,
                    system_instruction="You are a strict Khmer dubbing script supervisor reviewing only flagged lines. Output strict JSON.",
                )
                reviews.extend(c_res)
            except Exception:
                pass

        review_by_id = {int(r.id): r for r in reviews}
        retry_ids: List[int] = []
        critic_feedback: Dict[int, Dict[str, Any]] = {}

        for sid in flagged_ids:
            rev = review_by_id.get(sid)
            if rev is not None:
                scores[sid] = float(rev.score)
                if rev.score >= threshold:
                    continue
                if rev.suggested_kh and sanitize_khmer_unicode(rev.suggested_kh):
                    # Check whether Critic's direct fix is already clean
                    cand = sanitize_khmer_unicode(rev.suggested_kh)
                    cand_flags = run_auto_checks_on_line(
                        kh_text=cand,
                        source_text=seg_by_id[sid].text,
                        dur_s=max(0.5, (seg_by_id[sid].end_ms - seg_by_id[sid].start_ms) / 1000.0),
                        target_cps=_select_voice_cps(seg_by_id[sid], cfg),
                        glossary=bible.glossary_dict(),
                    )
                    if not [f for f in cand_flags if f.severity == "error"]:
                        rewritten[sid].kh_spoken = cand
                        scores[sid] = max(float(threshold), float(rev.score))
                        continue
                critic_feedback[sid] = {
                    "previous_kh": rewritten[sid].kh_spoken,
                    "score": rev.score,
                    "issues": rev.issues,
                    "fix_hint": rev.fix_hint,
                    "auto_flags": [f"[{f.code}] {f.message}" for f in flags_map[sid]],
                }
                retry_ids.append(sid)
            else:
                # Without Critic response (e.g. offline), only retry if hard error flags exist
                has_err = any(f.severity == "error" for f in flags_map[sid])
                scores[sid] = 6.0 if has_err else 7.5
                if has_err:
                    critic_feedback[sid] = {
                        "previous_kh": rewritten[sid].kh_spoken,
                        "issues": [f.message for f in flags_map[sid]],
                        "fix_hint": "Fix untranslated/broken characters cleanly in natural spoken Khmer.",
                    }
                    retry_ids.append(sid)

        if not retry_ids or loop_idx >= max_loops:
            break

        retry_segs = [seg_by_id[sid] for sid in retry_ids]
        fixed_map = rewrite_to_spoken_khmer(
            segments=retry_segs,
            understood=understood,
            bible=bible,
            speaker_map=speaker_map,
            runner=runner,
            tm=tm,
            config=cfg,
            critic_feedback=critic_feedback,
            cancel_event=cancel_event,
        )
        retried_prev = set(retry_ids)
        for sid, rw in fixed_map.items():
            if rw.kh_spoken:
                rewritten[sid] = rw

    # Final code-check pass so downstream Stage 6/7 sees exact remaining flags
    final_auto = collect_auto_flags(segments, rewritten, bible, cfg)
    final_flag_codes: Dict[int, List[str]] = {
        s.id: [f.code for f in final_auto.get(s.id, [])] for s in segments
    }
    return rewritten, scores, final_flag_codes
