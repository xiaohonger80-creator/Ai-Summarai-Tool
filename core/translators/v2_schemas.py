# -*- coding: utf-8 -*-
"""
core/translators/v2_schemas.py
Strict Pydantic v2 schemas for every stage of the v2 Chinese/English -> Spoken Khmer dubbing pipeline.
Also exports JSON Schema snapshots to `prompts/schemas/*.json`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class CleanSegment(BaseModel):
    id: int
    start_ms: int
    end_ms: int
    text: str
    lang: Literal["zh", "en", "mixed"] = "zh"
    speaker: str = "SPEAKER_01"
    voice_override: str = "female"
    bbox_json: str = ""
    words: List[Any] = Field(default_factory=list)
    source_ids: List[int] = Field(default_factory=list)


class GlossaryEntry(BaseModel):
    source: str = Field(..., description="Original character name, title, or fixed term in ZH or EN")
    target: str = Field(..., description="Consistent spoken Khmer phonetic or natural rendering")


class HonorificRule(BaseModel):
    source_term: str = Field(..., description="Source honorific or kinship term (e.g. 哥, 师父, 老板, Sir, Chief)")
    khmer_rendering: str = Field(..., description="Spoken Khmer equivalent (e.g. បង, លោកគ្រូ, មេ, លោក)")
    context_note: str = Field(default="", description="When to apply or override based on addressee")


class BibleCharacter(BaseModel):
    name: str = Field(..., description="Canonical character label or name (e.g. SPEAKER_01, Lin Mei)")
    gender: Literal["male", "female", "unknown"] = "unknown"
    age_group: Literal["child", "young_adult", "middle_aged", "elder"] = "young_adult"
    role: str = Field(default="", description="Dramatic role (e.g. CEO, sister, detective, villain)")
    personality: str = Field(default="", description="Voice & attitude traits (e.g. sarcastic, gentle, sharp)")
    default_register: Literal["intimate", "casual", "warm", "formal", "cold", "aggressive"] = "casual"


class RelationshipRule(BaseModel):
    speaker_a: str = Field(..., description="Character A name/label")
    speaker_b: str = Field(..., description="Character B name/label")
    relation_type: Literal[
        "romance_couple",
        "friends_peers",
        "family_parent_child",
        "siblings",
        "boss_subordinate",
        "hostile_stranger_rivals",
        "period_royalty",
        "inner_thought",
    ] = "friends_peers"
    a_to_b_register: Literal["intimate", "casual", "warm", "respectful", "hostile", "royalty"] = "casual"
    b_to_a_register: Literal["intimate", "casual", "warm", "respectful", "hostile", "royalty"] = "casual"
    pronouns_a_to_b: str = Field(default="", description="How A addresses self/B in Khmer (e.g. ខ្ញុំ/បង)")
    pronouns_b_to_a: str = Field(default="", description="How B addresses self/A in Khmer (e.g. បង/អូន)")


class SceneTone(BaseModel):
    start_id: int
    end_id: int
    tone: str = Field(..., description="Mood/pacing of this scene range (e.g. tense argument, comedic teasing)")


class SegmentSpeakerAssignment(BaseModel):
    id: int
    speaker: str = Field(default="SPEAKER_01")
    addressee: str = Field(default="LISTENER")


class StoryBible(BaseModel):
    genre: str = Field(default="modern drama")
    setting: str = Field(default="")
    era: Literal["modern", "historical", "fantasy", "republic"] = "modern"
    characters: List[BibleCharacter] = Field(default_factory=list)
    relationships: List[RelationshipRule] = Field(default_factory=list)
    honorifics: List[HonorificRule] = Field(default_factory=list)
    scene_tones: List[SceneTone] = Field(default_factory=list)
    glossary: List[GlossaryEntry] = Field(default_factory=list)
    line_speakers: List[SegmentSpeakerAssignment] = Field(default_factory=list)

    def glossary_dict(self) -> Dict[str, str]:
        return {g.source.strip(): g.target.strip() for g in self.glossary if g.source.strip() and g.target.strip()}


class UnderstoodLine(BaseModel):
    id: int
    speaker: str = Field(default="SPEAKER_01")
    addressee: str = Field(default="LISTENER")
    intent_en: str = Field(..., description="Plain, vivid English explanation of true meaning & subtext (no word-for-word calque)")
    figurative_note: str = Field(default="", description="Idioms/slang/sarcasm/particles unpacked (or 'literal' if straightforward)")
    emotion: Literal[
        "neutral", "angry", "furious", "teasing", "tender", "sad", "shocked", "scared", "sarcastic", "urgent", "pleading"
    ] = "neutral"
    speech_register: Literal["intimate", "casual", "warm", "respectful", "hostile", "royalty", "self_talk"] = "casual"
    is_question: bool = False
    needs_pause_after: bool = False


class UnderstandBatchOutput(BaseModel):
    items: List[UnderstoodLine] = Field(default_factory=list)


class RewrittenLine(BaseModel):
    id: int
    kh_spoken: str = Field(..., description="Natural spoken Cambodian dialogue matching intent, register, and emotion")
    pronoun_choice: str = Field(default="", description="Pronoun pair used (e.g. អូន->បង, ខ្ញុំ->លោក)")
    particles_used: str = Field(default="", description="End particles / conversational markers used")


class RewriteBatchOutput(BaseModel):
    items: List[RewrittenLine] = Field(default_factory=list)


class AutoCheckFlag(BaseModel):
    code: str
    severity: Literal["error", "warn"] = "warn"
    message: str


class CriticReviewLine(BaseModel):
    id: int
    score: int = Field(..., ge=1, le=10)
    naturalness: int = Field(default=8, ge=1, le=10)
    accuracy: int = Field(default=8, ge=1, le=10)
    tone: int = Field(default=8, ge=1, le=10)
    consistency: int = Field(default=8, ge=1, le=10)
    issues: List[str] = Field(default_factory=list)
    fix_hint: str = Field(default="")
    suggested_kh: str = Field(default="", description="Improved spoken Khmer if score < 8")


class CriticBatchOutput(BaseModel):
    reviews: List[CriticReviewLine] = Field(default_factory=list)


class DubFitLine(BaseModel):
    id: int
    kh_dub_fit: str = Field(..., description="Duration-fitted spoken Khmer preserving meaning, pauses (...), and emotion")
    note: str = Field(default="")


class DubFitBatchOutput(BaseModel):
    items: List[DubFitLine] = Field(default_factory=list)


class DubbedSegmentV2(BaseModel):
    id: int
    start_ms: int
    end_ms: int
    dur_s: float
    lang: str = "zh"
    source_text: str
    speaker: str = "SPEAKER_01"
    addressee: str = "LISTENER"
    intent_en: str = ""
    figurative_note: str = ""
    emotion: str = "neutral"
    register_tone: str = "casual"
    kh_text: str = ""
    kh_dub: str = ""
    graphemes: int = 0
    target_graphemes: int = 0
    cps: float = 0.0
    score: float = 9.0
    flags: List[str] = Field(default_factory=list)
    edited_by_human: bool = False
    needs_review: bool = False
    voice_override: str = "female"
    bbox_json: str = ""


SCHEMA_REGISTRY = {
    "story_bible": StoryBible,
    "understand": UnderstandBatchOutput,
    "rewrite": RewriteBatchOutput,
    "critic": CriticBatchOutput,
    "dub_fit": DubFitBatchOutput,
}


def export_json_schemas(out_dir: str | Path = "prompts/schemas") -> List[Path]:
    """Write JSON Schema snapshots of all stage Pydantic models to `prompts/schemas/*.json`."""
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    written: List[Path] = []
    for name, model_cls in SCHEMA_REGISTRY.items():
        p = dest / f"{name}.json"
        p.write_text(json.dumps(model_cls.model_json_schema(), indent=2, ensure_ascii=False), encoding="utf-8")
        written.append(p)
    return written
