# -*- coding: utf-8 -*-
"""
core/translators/story_bible.py
Stage 1 — Whole-script single-call Story Bible builder + speaker/addressee assignment + disk lock.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.translators.gemini_structured import (
    StructuredLLMRunner,
    load_prompt_template,
    load_v2_config,
)
from core.translators.v2_schemas import (
    BibleCharacter,
    CleanSegment,
    GlossaryEntry,
    RelationshipRule,
    StoryBible,
)


def _format_full_script(segments: List[CleanSegment], max_chars: int = 120000) -> str:
    """Format the full script compactly (`id | speaker | text`) for one-pass LLM comprehension."""
    lines = [f"{s.id} | {s.speaker} | {s.text}" for s in segments]
    joined = "\n".join(lines)
    if len(joined) <= max_chars:
        return joined
    # If an extraordinarily long multi-hour script exceeds limit, keep head + tail + evenly sampled middle
    half = max(1, len(lines) // 4)
    head = lines[:half]
    tail = lines[-half:]
    mid_pool = lines[half:-half]
    step = max(1, len(mid_pool) // max(1, len(lines) // 3))
    mid = mid_pool[::step]
    return "\n".join(head + ["... [MID SCRIPT SAMPLED DUE TO EXTREME LENGTH] ..."] + mid + tail)


def save_story_bible(bible: StoryBible, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(bible.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def load_story_bible(path: str | Path) -> Optional[StoryBible]:
    p = Path(path)
    if not p.exists():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return StoryBible.model_validate(raw)
    except Exception:
        return None


def _default_fallback_bible(
    segments: List[CleanSegment],
    user_glossary: Optional[Dict[str, str]] = None,
) -> StoryBible:
    speakers = sorted({s.speaker for s in segments if s.speaker})
    chars = [BibleCharacter(name=sp, default_register="casual") for sp in speakers] or [
        BibleCharacter(name="SPEAKER_01", default_register="casual")
    ]
    rels: List[RelationshipRule] = []
    if len(speakers) >= 2:
        rels.append(
            RelationshipRule(
                speaker_a=speakers[0],
                speaker_b=speakers[1],
                relation_type="friends_peers",
                a_to_b_register="casual",
                b_to_a_register="casual",
                pronouns_a_to_b="ខ្ញុំ / ឯង",
                pronouns_b_to_a="ខ្ញុំ / ឯង",
            )
        )
    glossary_list = [GlossaryEntry(source=k, target=v) for k, v in (user_glossary or {}).items() if k and v]
    return StoryBible(genre="drama", setting="dialogue", era="modern", characters=chars, relationships=rels, glossary=glossary_list)


def build_story_bible(
    segments: List[CleanSegment],
    runner: StructuredLLMRunner,
    *,
    config: Optional[Dict[str, Any]] = None,
    user_glossary: Optional[Dict[str, str]] = None,
    tm_hints: str = "",
    bible_path: Optional[str | Path] = None,
    force_rebuild: bool = False,
) -> StoryBible:
    """
    Build or load the Story Bible across the whole script in ONE structured Gemini call.
    If `bible_path` already exists and `force_rebuild=False`, reuses the saved/human-edited Bible.
    """
    if bible_path and not force_rebuild:
        existing = load_story_bible(bible_path)
        if existing is not None:
            return existing

    cfg = config or load_v2_config()
    trans_cfg = cfg.get("translation", {})
    model_name = str(trans_cfg.get("model_bible", "gemini-2.5-flash"))
    temperature = float(trans_cfg.get("temperature_story_bible", 0.20))

    p_ver, p_tmpl = load_prompt_template("story_bible_v2.md")
    mem_parts: List[str] = []
    if user_glossary:
        mem_parts.append("Locked Glossary:\n" + "\n".join(f"- {k} -> {v}" for k, v in user_glossary.items()))
    if tm_hints:
        mem_parts.append("Past TM Examples:\n" + tm_hints)
    mem_block = "\n\n".join(mem_parts) if mem_parts else "(None provided)"

    full_script_str = _format_full_script(segments)
    prompt = p_tmpl.format(memory_and_glossary=mem_block, full_script=full_script_str)

    try:
        bible = runner.generate_structured(
            stage="story_bible",
            prompt=prompt,
            schema_cls=StoryBible,
            model_name=model_name,
            prompt_version=p_ver,
            temperature=temperature,
            system_instruction="You are a master film dramaturg and dubbing director. Output strict JSON only.",
        )
    except Exception:
        bible = _default_fallback_bible(segments, user_glossary=user_glossary)

    # Merge explicit user glossary overrides cleanly without duplicates
    if user_glossary:
        merged = bible.glossary_dict()
        merged.update({k.strip(): v.strip() for k, v in user_glossary.items() if k.strip() and v.strip()})
        bible.glossary = [GlossaryEntry(source=k, target=v) for k, v in merged.items()]

    if bible_path:
        save_story_bible(bible, bible_path)
    return bible


def resolve_line_speaker_addressee(
    segments: List[CleanSegment],
    bible: StoryBible,
) -> Dict[int, Tuple[str, str]]:
    """Map every `segment.id` -> `(speaker, addressee)` using Story Bible annotations + turn-taking heuristic."""
    annotated = {row.id: (row.speaker, row.addressee) for row in (bible.line_speakers or [])}
    out: Dict[int, Tuple[str, str]] = {}
    known_chars = [c.name for c in (bible.characters or []) if c.name]

    for idx, seg in enumerate(segments):
        if seg.id in annotated and annotated[seg.id][0]:
            sp, addr = annotated[seg.id]
            out[seg.id] = (sp, addr or "LISTENER")
            continue
        sp = seg.speaker or "SPEAKER_01"
        addr = "LISTENER"
        # Look at adjacent differing speaker as likely addressee
        for neighbor_idx in (idx - 1, idx + 1):
            if 0 <= neighbor_idx < len(segments):
                cand = segments[neighbor_idx].speaker
                if cand and cand != sp:
                    addr = cand
                    break
        if addr == "LISTENER" and len(known_chars) >= 2:
            for ch in known_chars:
                if ch != sp:
                    addr = ch
                    break
        out[seg.id] = (sp, addr)
    return out


def format_bible_summary(bible: StoryBible) -> str:
    """Compact prompt-ready Story Bible summary preserving all hierarchy & pronoun constraints."""
    lines: List[str] = [f"Genre: {bible.genre} | Era: {bible.era} | Setting: {bible.setting}"]
    if bible.characters:
        lines.append("Characters:")
        for c in bible.characters[:16]:
            lines.append(f"  - {c.name} ({c.gender}, {c.age_group}, {c.role}): {c.personality} [default={c.default_register}]")
    if bible.relationships:
        lines.append("Relationship Pronoun Matrix:")
        for r in bible.relationships[:20]:
            lines.append(
                f"  - {r.speaker_a} -> {r.speaker_b} [{r.relation_type}, {r.a_to_b_register}]: use '{r.pronouns_a_to_b}' | "
                f"{r.speaker_b} -> {r.speaker_a} [{r.b_to_a_register}]: use '{r.pronouns_b_to_a}'"
            )
    if bible.honorifics:
        lines.append("Honorifics:")
        for h in bible.honorifics[:20]:
            lines.append(f"  - {h.source_term} -> {h.khmer_rendering} ({h.context_note})")
    if bible.glossary:
        lines.append("Locked Glossary:")
        for g in bible.glossary[:40]:
            lines.append(f"  - {g.source} = {g.target}")
    return "\n".join(lines)
