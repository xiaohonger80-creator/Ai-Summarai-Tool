# -*- coding: utf-8 -*-
"""
core/translators/rewrite.py
Stage 3 — Spoken Khmer Localization (Plain English Intent + Story Bible + Rules + TM -> Natural Spoken Khmer).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.translators.auto_checks import count_khmer_graphemes, sanitize_khmer_unicode
from core.translators.gemini_structured import (
    StructuredLLMRunner,
    load_prompt_template,
    load_v2_config,
)
from core.translators.v2_schemas import (
    CleanSegment,
    RewriteBatchOutput,
    RewrittenLine,
    StoryBible,
    UnderstoodLine,
)


def _load_json_safe(path: str | Path) -> Dict[str, Any]:
    p = Path(path)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _lookup_relationship_hint(bible: StoryBible, speaker: str, addressee: str) -> str:
    for r in bible.relationships or []:
        if r.speaker_a == speaker and r.speaker_b == addressee:
            return f"{r.relation_type} ({r.a_to_b_register}): prefer {r.pronouns_a_to_b}"
        if r.speaker_b == speaker and r.speaker_a == addressee:
            return f"{r.relation_type} ({r.b_to_a_register}): prefer {r.pronouns_b_to_a}"
    return f"default register between {speaker} and {addressee}"


def _build_pronoun_rule_block() -> str:
    rules = _load_json_safe("config/pronoun_rules.json")
    lines: List[str] = []
    rels = rules.get("relationships", {})
    for k, v in rels.items():
        if not isinstance(v, dict):
            continue
        lines.append(
            f"- {k}: self={','.join(v.get('speaker_self', [])[:3])} | "
            f"listener={','.join(v.get('listener_you', [])[:3])} | "
            f"particles={','.join(v.get('particles', [])[:4])}"
        )
    stiff = rules.get("stiff_to_spoken_replacements", [])
    if stiff:
        pairs = ", ".join(f"{s['bad']} -> {s['good']}" for s in stiff[:10] if isinstance(s, dict))
        lines.append(f"Avoid textbook phrases: {pairs}")
    honor = rules.get("honorifics", {})
    if isinstance(honor, dict):
        zh_h = honor.get("zh", {})
        en_h = honor.get("en", {})
        if isinstance(zh_h, dict) and zh_h:
            lines.append("ZH Honorifics: " + ", ".join(f"{k}={v}" for k, v in list(zh_h.items())[:10]))
        if isinstance(en_h, dict) and en_h:
            lines.append("EN Honorifics: " + ", ".join(f"{k}={v}" for k, v in list(en_h.items())[:8]))
    return "\n".join(lines) if lines else "(standard spoken Khmer pronoun rules)"


def _match_slang_and_tm(batch_sources: List[str], tm: Any = None, top_k: int = 4) -> str:
    slang_cfg = _load_json_safe("config/khmer_slang_dictionary.json")
    hints: List[str] = []
    joined_low = "\n".join(batch_sources).lower()

    for entry in slang_cfg.get("entries", []) or []:
        zh = str(entry.get("zh", "")).strip()
        if zh and zh in "\n".join(batch_sources):
            hints.append(f"- [ZH Slang] {zh} -> Spoken KH: {entry.get('natural_kh', '')} (NOT {entry.get('literal_bad', '')})")

    for entry in slang_cfg.get("en_entries", []) or []:
        en = str(entry.get("en", "")).strip()
        if en and en.lower() in joined_low:
            hints.append(f"- [EN Idiom] {en} -> Spoken KH: {entry.get('natural_kh', '')} (NOT {entry.get('literal_bad', '')})")

    if tm is not None and hasattr(tm, "retrieve_for_batch"):
        for hit in tm.retrieve_for_batch(batch_sources, top_k=top_k):
            hints.append(f"- [TM] {hit.get('src_text', '')} -> {hit.get('natural_kh', '')}")

    return "\n".join(hints[:12]) if hints else "(no direct slang/TM hit for this batch)"


def _load_fewshot_block(max_examples: int = 12) -> str:
    _, body = load_prompt_template("fewshot_km.md")
    if body.strip():
        lines = [ln for ln in body.splitlines() if ln.strip() and not ln.strip().startswith(">")]
        # Trim comfortably so prompt stays fast
        return "\n".join(lines[: max_examples * 4])
    fs_json = _load_json_safe("config/few_shot_dubbing_examples.json")
    ex = fs_json.get("examples", [])[:max_examples]
    return "\n".join(
        f"- [{e.get('category', '')}] {e.get('zh', '')} => GOOD: {e.get('good_spoken', '')} (BAD: {e.get('bad_literal', '')})"
        for e in ex
        if isinstance(e, dict)
    )


def _target_graphemes_for_segment(seg: CleanSegment, cfg: Dict[str, Any]) -> int:
    dub_cfg = cfg.get("dubbing", {})
    voices = dub_cfg.get("voices", {}) or {}
    vkey = seg.voice_override or dub_cfg.get("default_voice", "km-KH-SreymomNeural")
    v_info = voices.get(vkey) or voices.get(dub_cfg.get("default_voice", ""), {}) or {"target_cps": 8.5}
    cps = float(v_info.get("target_cps", 8.5))
    dur_s = max(0.5, (seg.end_ms - seg.start_ms) / 1000.0)
    return max(3, int(round(dur_s * cps)))


def rewrite_to_spoken_khmer(
    segments: List[CleanSegment],
    understood: Dict[int, UnderstoodLine],
    bible: StoryBible,
    speaker_map: Dict[int, Tuple[str, str]],
    runner: StructuredLLMRunner,
    *,
    tm: Any = None,
    config: Optional[Dict[str, Any]] = None,
    story_analysis: Optional[Dict[str, Any]] = None,
    critic_feedback: Optional[Dict[int, Dict[str, Any]]] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    cancel_event: Any = None,
    batch_done_cb: Optional[Callable[[Dict[int, str]], None]] = None,
) -> Dict[int, RewrittenLine]:
    """
    Stage 3 entrypoint: Rewrite Stage 2 plain-English intent into vibrant, spoken Khmer.
    Accepts optional `critic_feedback` `{seg_id: {"fix_hint": ..., "auto_flags": [...]}}` when retrying!
    """
    cfg = config or load_v2_config()
    trans_cfg = cfg.get("translation", {})
    batch_size = max(1, min(20, int(trans_cfg.get("batch_size", 10))))
    model_name = str(trans_cfg.get("model_translate", "gemini-2.5-flash"))
    temperature = float(trans_cfg.get("temperature_rewrite", 0.65))

    p_ver, p_tmpl = load_prompt_template("rewrite_v2.md")
    pronoun_rules_block = _build_pronoun_rule_block()
    fewshot_block = _load_fewshot_block(max_examples=10)
    glossary_dict = bible.glossary_dict()

    rewritten: Dict[int, RewrittenLine] = {}
    total = len(segments)

    for start in range(0, total, batch_size):
        if cancel_event is not None and cancel_event.is_set():
            break
        batch = segments[start : start + batch_size]
        matched_block = _match_slang_and_tm(
            [s.text for s in batch],
            tm=tm,
            top_k=int(cfg.get("memory", {}).get("top_k", 4)),
        )

        payload_items: List[Dict[str, Any]] = []
        for s in batch:
            u = understood.get(s.id)
            sp, addr = speaker_map.get(s.id, (s.speaker, "LISTENER"))
            if u is not None:
                sp = u.speaker or sp
                addr = u.addressee or addr
            dur_s = round(max(0.5, (s.end_ms - s.start_ms) / 1000.0), 2)
            target_g = _target_graphemes_for_segment(s, cfg)
            entry: Dict[str, Any] = {
                "id": s.id,
                "lang": s.lang,
                "source_text": s.text,
                "speaker": sp,
                "addressee": addr,
                "relationship_hint": _lookup_relationship_hint(bible, sp, addr),
                "intent_en": u.intent_en if u else s.text,
                "figurative_note": u.figurative_note if u else "",
                "emotion": u.emotion if u else "neutral",
                "register": u.speech_register if u else "casual",
                "is_question": bool(u.is_question) if u else False,
                "needs_pause_after": bool(u.needs_pause_after) if u else False,
                "dur_s": dur_s,
                "target_graphemes": target_g,
            }
            if glossary_dict:
                relevant_g = {k: v for k, v in glossary_dict.items() if k in s.text}
                if relevant_g:
                    entry["locked_glossary"] = relevant_g
            if critic_feedback and s.id in critic_feedback:
                entry["previous_issues"] = critic_feedback[s.id]
            payload_items.append(entry)

        def _build_prompt(sub_items: List[Dict[str, Any]], _matched=matched_block) -> str:
            extra_ctx = ""
            if story_analysis:
                try:
                    from core.translators.five_experts import FiveExpertCouncil, StoryAnalystEngine
                    sub_ids = [int(it["id"]) for it in sub_items]
                    brief = StoryAnalystEngine.build_scene_context_brief(story_analysis, sub_ids)
                    extra_ctx = FiveExpertCouncil.get_council_prompt_directive(brief, glossary_dict)
                except Exception:
                    extra_ctx = ""
            rules_full = f"{extra_ctx}\n{pronoun_rules_block}".strip() if extra_ctx else pronoun_rules_block
            return p_tmpl.format(
                pronoun_and_style_rules=rules_full,
                matched_slang_and_tm=_matched,
                fewshot_examples=fewshot_block,
                rewrite_payload=json.dumps(sub_items, ensure_ascii=False, indent=2),
            )

        rows: List[RewrittenLine] = []
        try:
            rows = runner.generate_batch_with_split(
                stage="rewrite" if not critic_feedback else "rewrite_retry",
                items=payload_items,
                build_prompt_fn=_build_prompt,
                schema_cls=RewriteBatchOutput,
                list_field="items",
                model_name=model_name,
                prompt_version=p_ver,
                temperature=temperature,
                system_instruction="You are a master Cambodian dialogue director writing natural spoken Khmer. Output strict JSON only.",
            )
        except Exception:
            rows = []

        batch_kh_map: Dict[int, str] = {}
        for r in rows:
            cleaned_kh = sanitize_khmer_unicode(r.kh_spoken)
            if glossary_dict and getattr(runner, "mock_caller", None) is None:
                try:
                    from core.translators.five_experts import FiveExpertCouncil
                    cleaned_kh = FiveExpertCouncil.expert2_restore_and_enforce_glossary(cleaned_kh, {}, glossary_dict)
                except Exception:
                    pass
            r.kh_spoken = cleaned_kh
            rid = int(r.id)
            rewritten[rid] = r
            if cleaned_kh:
                batch_kh_map[rid] = cleaned_kh

        for s in batch:
            if s.id not in rewritten:
                # Check exact TM fallback before leaving empty
                fallback_kh = ""
                if tm is not None and hasattr(tm, "exact_lookup"):
                    hit = tm.exact_lookup(s.text)
                    if hit and hit.get("natural_kh"):
                        fallback_kh = sanitize_khmer_unicode(str(hit["natural_kh"]))
                rewritten[s.id] = RewrittenLine(
                    id=s.id,
                    kh_spoken=fallback_kh,
                    pronoun_choice="",
                    particles_used="",
                )
                if fallback_kh:
                    batch_kh_map[s.id] = fallback_kh

        if batch_done_cb and batch_kh_map and not critic_feedback:
            try:
                batch_done_cb(batch_kh_map)
            except Exception:
                pass

        if progress_cb and not critic_feedback:
            done_cnt = min(total, start + len(batch))
            pct = 40 + int((done_cnt / max(1, total)) * 25)
            progress_cb(pct, f"Stage 3 Rewriting natural spoken Khmer ({done_cnt}/{total})...")

        if getattr(runner, "fatal_error", ""):
            for rem in segments[start + len(batch) :]:
                if rem.id not in rewritten:
                    fallback_kh = ""
                    if tm is not None and hasattr(tm, "exact_lookup"):
                        hit = tm.exact_lookup(rem.text)
                        if hit and hit.get("natural_kh"):
                            fallback_kh = sanitize_khmer_unicode(str(hit["natural_kh"]))
                    rewritten[rem.id] = RewrittenLine(
                        id=rem.id,
                        kh_spoken=fallback_kh,
                        pronoun_choice="",
                        particles_used="",
                    )
            break

    return rewritten
