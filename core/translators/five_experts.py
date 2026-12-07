# -*- coding: utf-8 -*-
"""
core/translators/five_experts.py
Built-In Whole-Story Analyst & 5 Chinese-to-Khmer Translation Experts Council:
  - StoryAnalystEngine: Reads the ENTIRE scanned script (00:00 -> end), groups into connected scenes,
    merges 100% of existing SQLite Glossary terms, builds Whole-Story Plot Summary + Scene-by-Scene Continuity
    ("ផ្គុំសាច់រឿងចូលគ្នា"), and locks `story_bible_v2.json` + `story_analysis_v2.json` BEFORE translation.
  - FiveExpertCouncil:
      1. Expert 1 — អ្នកជំនាញភាសាចិន និងសំណួនវោហារ (Chinese Idioms, Subtext & Honorifics)
      2. Expert 2 — អ្នកជំនាញ Glossary និងប្រធានបទរឿង (Glossary & Plot Alignment Specialist)
      3. Expert 3 — អ្នកជំនាញភាសាខ្មែរនិយាយធម្មជាតិ (Spoken Khmer Co-Dubbing Director)
      4. Expert 4 — អ្នកជំនាញតម្រូវចង្វាក់ និងពេលវេលា Dubbing (Dubbing Pacing & Grapheme Fitter)
      5. Expert 5 — អ្នកត្រួតពិនិត្យគុណភាព និងផ្គុំសាច់រឿង (QA Critic & Continuity Guardian)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.free_ai_providers import FreeAIRouter
from core.translators.auto_checks import count_khmer_graphemes, sanitize_khmer_unicode
from core.translators.story_bible import load_story_bible, save_story_bible
from core.translators.v2_schemas import (
    BibleCharacter,
    GlossaryEntry,
    HonorificRule,
    RelationshipRule,
    SceneTone,
    StoryBible,
)

FOUR_WALL_EXPERTS_VERSION = "1.0"

BUILT_IN_STORY_ANALYST: Dict[str, str] = {
    "id": "story_analyst",
    "role_kh": "🧠 អ្នកវិភាគ និងផ្គុំសាច់រឿង (Story Analyst & Plot Assembler)",
    "role_en": "Story Analyst & Plot Assembler",
    "focus": "Reads all lines 00:00→End, stitches scenes into one unified storyline, locks characters/relationships, pulls Glossary.",
}

FIVE_ZH_KH_EXPERTS: List[Dict[str, str]] = [
    {
        "id": "expert_1_sinologist",
        "num": "1",
        "role_kh": "1. អ្នកជំនាញភាសាចិន និងសំណួនវោហារ (Chinese Subtext & Idioms)",
        "role_en": "Chinese Idioms, Slang & Honorifics Master",
        "focus": "Decodes Chengyu idioms, implied meaning, phone/thought cues, and royal/modern titles.",
    },
    {
        "id": "expert_2_glossary",
        "num": "2",
        "role_kh": "2. អ្នកជំនាញ Glossary និងប្រធានបទរឿង (Glossary & Topic Lock)",
        "role_en": "Glossary & Plot Alignment Specialist",
        "focus": "Enforces existing SQLite Glossary & Story Bible names so dialogue stays 100% on-topic.",
    },
    {
        "id": "expert_3_khmer_director",
        "num": "3",
        "role_kh": "3. អ្នកជំនាញភាសាខ្មែរនិយាយធម្មជាតិ (Spoken Khmer Director)",
        "role_en": "Natural Spoken Khmer Co-Dubbing Director",
        "focus": "Crafts lifelike conversational Khmer pronouns (បង/អូន/កូន/ម៉ាក់) and warm particles.",
    },
    {
        "id": "expert_4_dub_pacing",
        "num": "4",
        "role_kh": "4. អ្នកជំនាញតម្រូវចង្វាក់ និងពេលវេលា (Dubbing Rhythm Fitter)",
        "role_en": "Dubbing Pacing & Lip-Sync Rhythm Specialist",
        "focus": "Matches Khmer syllable/grapheme density smoothly to the actor's speech slot.",
    },
    {
        "id": "expert_5_qa_critic",
        "num": "5. អ្នកត្រួតពិនិត្យគុណភាព និងផ្គុំសាច់រឿង (QA Critic & Continuity)",
        "role_en": "QA Critic & Scene Continuity Reviewer",
        "focus": "Audits Unicode purity, Glossary fidelity, pronoun logic, and zero off-topic drift.",
    },
]

# High-frequency Chinese drama idioms & titles unpacked by Expert 1 before NMT fallback
_COMMON_ZH_SUBTEXT_HINTS: List[Tuple[str, str]] = [
    ("怎么了", "មានរឿងអីហ្នឹង?"),
    ("什么意思", "ឯងចង់មានន័យថាម៉េច?"),
    ("不可能", "ទៅមិនរួចទេ!"),
    ("开什么玩笑", "លេងសើចស្អីហ្នឹង!"),
    ("闭嘴", "បិទមាត់ទៅ!"),
    ("滚", "ចេញទៅឲ្យឆ្ងាយ!"),
    ("别走", "កុំទាន់ទៅអី!"),
    ("对不起", "សុំទោស"),
    ("没关系", "មិនអីទេ"),
    ("知道了", "ខ្ញុំដឹងហើយ"),
    ("装蒜", "ធ្វើពុត"),
    ("你找死", "ឯងចង់ងាប់មែនទេ?"),
    ("放开我", "លែងខ្ញុំទៅ!"),
    ("皇上", "ព្រះអង្គម្ចាស់"),
    ("王爷", "ព្រះអង្គម្ចាស់"),
    ("小姐", "អ្នកនាង"),
    ("少爷", "លោកប្រុស"),
    ("总裁", "លោកអគ្គនាយក"),
]


def _fmt_mmss(ms: int) -> str:
    sec = max(0, int(ms or 0) // 1000)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _clean_glossary_items(db_glossary: Optional[List[Dict[str, Any]]]) -> Dict[str, str]:
    """Normalize DB glossary rows sorted longest source term first."""
    pairs: List[Tuple[str, str]] = []
    for g in (db_glossary or []):
        if not isinstance(g, dict):
            continue
        src = str(g.get("src_term") or g.get("zh_term") or g.get("source") or "").strip()
        dst = str(g.get("kh_term") or g.get("target") or "").strip()
        if src and dst:
            pairs.append((src, dst))
    pairs.sort(key=lambda kv: len(kv[0]), reverse=True)
    out: Dict[str, str] = {}
    for k, v in pairs:
        out.setdefault(k, v)
    return out


class StoryAnalystEngine:
    """
    Whole-script Story Analyst & Plot Assembler:
      1. Splits complete script (line 1 -> line N) into chronological scenes.
      2. Combines ALL DB Glossary terms + character turns + dialogue excerpts.
      3. Runs Built-In Free AI (Ollama -> Pollinations -> Local Stitcher fallback) to assemble
         a coherent Plot Summary & Scene-by-Scene Continuity Map BEFORE translation starts.
      4. Saves `story_analysis_v2.json` and updates/locks `story_bible_v2.json`.
    """

    @staticmethod
    def segment_into_scenes(
        segments: List[Dict[str, Any]],
        gap_threshold_ms: int = 2200,
        max_lines_per_scene: int = 20,
    ) -> List[Dict[str, Any]]:
        if not segments:
            return []
        ordered = sorted(
            [dict(s) for s in segments],
            key=lambda x: int(x.get("start_ms") or round(float(x.get("start", 0.0)) * 1000)),
        )
        scenes: List[List[Dict[str, Any]]] = []
        cur_group: List[Dict[str, Any]] = []

        for seg in ordered:
            s_ms = int(seg.get("start_ms") or round(float(seg.get("start", 0.0)) * 1000))
            if not cur_group:
                cur_group.append(seg)
                continue
            prev_e = int(cur_group[-1].get("end_ms") or round(float(cur_group[-1].get("end", 0.0)) * 1000))
            if (s_ms - prev_e >= gap_threshold_ms) or (len(cur_group) >= max_lines_per_scene):
                scenes.append(cur_group)
                cur_group = [seg]
            else:
                cur_group.append(seg)
        if cur_group:
            scenes.append(cur_group)

        out: List[Dict[str, Any]] = []
        for idx, grp in enumerate(scenes, start=1):
            s0 = int(grp[0].get("start_ms") or 0)
            e1 = max(int(grp[-1].get("end_ms") or s0 + 500), s0 + 500)
            seg_ids = [int(x.get("id") or (i + 1)) for i, x in enumerate(grp)]
            speakers = sorted({
                str(x.get("speaker") or x.get("voice_override") or "").strip()
                for x in grp
                if str(x.get("speaker") or x.get("voice_override") or "").strip()
            })
            sample_txt = " | ".join(
                str(x.get("zh_text") or x.get("text") or "").strip()
                for x in grp[:6]
                if str(x.get("zh_text") or x.get("text") or "").strip()
            )[:320]
            out.append({
                "scene_id": idx,
                "start_ms": s0,
                "end_ms": e1,
                "time_range": f"{_fmt_mmss(s0)}-{_fmt_mmss(e1)}",
                "seg_ids": seg_ids,
                "speakers": speakers,
                "excerpt": sample_txt,
                "line_count": len(grp),
            })
        return out

    @classmethod
    def _heuristic_analysis(
        cls,
        segments: List[Dict[str, Any]],
        scenes: List[Dict[str, Any]],
        db_glossary_map: Dict[str, str],
        existing_bible: Optional[StoryBible],
    ) -> Dict[str, Any]:
        """Fast 100% offline fallback Plot Assembler using scene breaks, speaker cues, and DB Glossary."""
        char_map: Dict[str, BibleCharacter] = {}
        if existing_bible:
            for c in existing_bible.characters or []:
                if c.name:
                    char_map[c.name] = c

        detected_prefixes: Dict[str, str] = {}
        corpus_lines: List[str] = []
        for idx, seg in enumerate(segments):
            zh = str(seg.get("zh_text") or seg.get("text") or "").strip()
            if not zh:
                continue
            corpus_lines.append(zh)
            v_ov = str(seg.get("voice_override") or "").lower().strip()
            gender = "male" if v_ov == "male" else ("female" if v_ov == "female" else "unknown")
            m_sp = re.match(r"^([\u4e00-\u9fffA-Za-z0-9_\-]{1,10})\s*[:：]", zh)
            if m_sp:
                sp_nm = m_sp.group(1).strip()
                if sp_nm not in detected_prefixes or detected_prefixes[sp_nm] == "unknown":
                    detected_prefixes[sp_nm] = gender
            elif v_ov in ("female", "male"):
                role_key = "SPEAKER_FEMALE" if v_ov == "female" else "SPEAKER_MALE"
                detected_prefixes.setdefault(role_key, v_ov)

        for nm, gd in detected_prefixes.items():
            if nm not in char_map:
                char_map[nm] = BibleCharacter(
                    name=nm,
                    gender=gd if gd in ("male", "female", "unknown") else "unknown",
                    default_register="casual",
                )

        corpus_all = " ".join(corpus_lines)
        era = "historical" if any(k in corpus_all for k in ("皇上", "王爷", "臣妾", "本宫", "陛下", "娘娘", "公子")) else "modern"
        genre = existing_bible.genre if (existing_bible and existing_bible.genre) else (
            "Historical Palace Drama" if era == "historical" else "Modern Chinese Drama"
        )

        # Match relevant glossary terms first, plus keep locked custom DB glossary terms
        locked_glossary = dict(db_glossary_map)
        if existing_bible:
            for k, v in existing_bible.glossary_dict().items():
                locked_glossary.setdefault(k, v)

        scene_arcs: List[Dict[str, Any]] = []
        for idx, sc in enumerate(scenes):
            sc_num = sc["scene_id"]
            prev_ref = f"បន្តពីឈុតទី{sc_num - 1}" if idx > 0 else "ឈុតបើកឆាកដើម"
            next_ref = f"ភ្ជាប់ទៅឈុតទី{sc_num + 1}" if idx + 1 < len(scenes) else "ឈុតបិទបញ្ចប់ភាគ"
            ex_txt = sc["excerpt"]
            if any(k in ex_txt for k in ("滚", "找死", "混蛋", "闭嘴", "敢", "恨")):
                sc_emo = "angry_conflict"
            elif any(k in ex_txt for k in ("爱", "喜欢", "想你", "结婚", "宝贝", "亲爱的")):
                sc_emo = "romantic"
            elif any(k in ex_txt for k in ("哭", "对不起", "死了", "别走", "求你", "心痛")):
                sc_emo = "sad_emotional"
            elif any(k in ex_txt for k in ("怎么可能", "天哪", "不可能", "竟然", "居然")):
                sc_emo = "dramatic_shock"
            else:
                sc_emo = "narrative_tension"
            scene_arcs.append({
                "scene_id": sc_num,
                "time_range": sc["time_range"],
                "topic": f"ឈុតទី {sc_num} ({sc['line_count']} ជួរ)",
                "emotion": sc_emo,
                "plot_summary_kh": f"{prev_ref} — ការសន្ទនាបន្តសាច់រឿង ({sc['time_range']})។",
                "plot_summary_en": sc["excerpt"][:180],
                "continuity_link": f"{prev_ref} -> {next_ref}",
                "seg_ids": sc["seg_ids"],
                "speakers": sc["speakers"],
            })

        matched_g_names = [f"{k}={v}" for k, v in list(locked_glossary.items())[:8] if k in corpus_all]
        terms_note = (f" ពាក្យសំខាន់ៗក្នុង Glossary: {', '.join(matched_g_names)}។") if matched_g_names else ""
        story_arc_kh = (
            f"សាច់រឿងប្រភេទ {genre} ({era}) មានចំនួន {len(scenes)} ឈុត ({len(segments)} ជួរ) "
            f"ផ្គុំតភ្ជាប់គ្នាពីដើមដល់ចប់ ដោយរក្សាសព្វនាមតួអង្គ និងប្រធានបទរឿងជាប់ជានិច្ច។{terms_note}"
        )
        story_arc_en = (
            f"{genre} ({era}) structured across {len(scenes)} connected scenes ({len(segments)} dialogue lines) "
            f"with locked character relationships and glossary."
        )

        return {
            "genre": genre,
            "era": era,
            "setting": existing_bible.setting if existing_bible else ("Royal Court / Period" if era == "historical" else "Drama Dialogue"),
            "central_conflict": existing_bible.setting if (existing_bible and existing_bible.setting) else story_arc_en,
            "story_arc_kh": story_arc_kh,
            "story_arc_en": story_arc_en,
            "movie_description_kh": story_arc_kh,
            "movie_description_en": story_arc_en,
            "scene_arcs": scene_arcs,
            "characters": [c.model_dump() for c in char_map.values()],
            "relationships": [r.model_dump() for r in (existing_bible.relationships if existing_bible else [])],
            "honorifics": [h.model_dump() for h in (existing_bible.honorifics if existing_bible else [])],
            "glossary": locked_glossary,
            "engine": "built_in_5_story_descriptors",
        }

    @classmethod
    def analyze_full_story(
        cls,
        segments: List[Dict[str, Any]],
        *,
        db_glossary: Optional[List[Dict[str, Any]]] = None,
        bible_path: Optional[str | Path] = None,
        analysis_path: Optional[str | Path] = None,
        api_url: str = "",
        api_key: str = "",
        model: str = "",
        force_rebuild: bool = False,
        tm_hints: str = "",
    ) -> Dict[str, Any]:
        """
        Analyze scanned dialogue from beginning to end BEFORE translation:
          - Merges DB Glossary (`len(src) DESC`)
          - Stitches scenes into a unified Plot Arc (`scene_arcs`)
          - Saves `story_analysis_v2.json` AND updates `story_bible_v2.json` cleanly.
        """
        if not segments:
            return {"genre": "drama", "era": "modern", "story_arc_kh": "", "story_arc_en": "", "scene_arcs": [], "glossary": {}}

        a_path = Path(analysis_path) if analysis_path else None
        b_path = Path(bible_path) if bible_path else (a_path.parent / "story_bible_v2.json" if a_path else None)

        db_gmap = _clean_glossary_items(db_glossary)
        existing_bible = load_story_bible(b_path) if b_path else None

        if a_path and a_path.exists() and not force_rebuild:
            try:
                cached = json.loads(a_path.read_text(encoding="utf-8"))
                if isinstance(cached, dict) and cached.get("scene_arcs"):
                    merged_g = dict(cached.get("glossary") or {})
                    merged_g.update(db_gmap)
                    cached["glossary"] = merged_g
                    a_path.write_text(json.dumps(cached, ensure_ascii=False, indent=2), encoding="utf-8")
                    return cached
            except Exception:
                pass

        scenes = cls.segment_into_scenes(segments)
        base_analysis = cls._heuristic_analysis(segments, scenes, db_gmap, existing_bible)

        # Build compact full-arc script representation across ALL scenes from beginning to end
        ordered = sorted(segments, key=lambda x: int(x.get("start_ms") or 0))
        scene_digest_lines = [
            f"Scene {sc['scene_id']} ({sc['time_range']}, lines={sc['line_count']}): {sc['excerpt']}"
            for sc in scenes[:30]
        ]
        sample_step = max(1, len(ordered) // 90)
        sampled_script = "\n".join(
            f"{s.get('id', i + 1)} [{s.get('voice_override') or s.get('speaker') or 'SPEAKER'}]: "
            f"{str(s.get('zh_text') or s.get('text') or '').strip()}"
            for i, s in enumerate(ordered[::sample_step][:90])
            if str(s.get('zh_text') or s.get('text') or '').strip()
        )
        gloss_block = "\n".join(f"- {k} = {v}" for k, v in list(db_gmap.items())[:80]) or "(No user glossary yet)"

        llm_ok = False
        low_u = (api_url or "").lower()
        low_m = (model or "").lower()
        allow_llm = (low_m != "google-free" and low_u != "google-free")
        if allow_llm and sampled_script:
            prompt = (
                "You are a team of 5 Experienced Movie Story-Descriptor Specialists for a Chinese-to-Khmer Dubbing Studio:\n"
                "  [Descriptor 1 - Genre, Era & World]: Identify movie genre, historical/modern era, setting & tone.\n"
                "  [Descriptor 2 - Character & Pronouns]: Identify every character (female/male) and Khmer pronoun pairs.\n"
                "  [Descriptor 3 - Scene-by-Scene Movie Describer]: Describe the complete movie plot 00:00->End and stitch every scene.\n"
                "  [Descriptor 4 - Emotion & Climax Director]: Tag central conflict and emotion per scene (romantic, shock, angry, sad, tension).\n"
                "  [Descriptor 5 - Glossary & Topic Guardian]: Lock ALL existing DB Glossary terms + story terms so translation never drifts off-topic.\n\n"
                f"Existing Mandatory DB Glossary (MUST preserve & keep matching the story):\n{gloss_block}\n\n"
                f"{('Past Translation Memory:\n' + tm_hints + '\n\n') if tm_hints else ''}"
                f"Scene Timeline Breakdown:\n" + "\n".join(scene_digest_lines) + "\n\n"
                f"Full-Arc Dialogue Sample:\n{sampled_script}\n\n"
                "Return STRICT JSON ONLY with keys:\n"
                "{\n"
                '  "genre": "string",\n'
                '  "era": "modern|historical|fantasy|republic",\n'
                '  "setting": "short setting description",\n'
                '  "central_conflict": "1-sentence core conflict",\n'
                '  "story_arc_kh": "3-5 sentences in natural Khmer describing the ENTIRE movie from opening to ending so translators stay on-topic",\n'
                '  "story_arc_en": "2-3 sentences English movie description connecting beginning -> climax -> end",\n'
                '  "scene_arcs": [{"scene_id": 1, "topic": "short scene topic", "emotion": "romantic|dramatic_shock|angry_conflict|sad_emotional|narrative_tension", "plot_summary_kh": "Khmer description connected to prev/next scenes", "continuity_link": "how it leads to next scene"}],\n'
                '  "characters": [{"name": "char name", "gender": "female|male|unknown", "role": "role", "default_register": "casual|warm|intimate|formal|cold|aggressive"}],\n'
                '  "relationships": [{"speaker_a": "A", "speaker_b": "B", "relation_type": "romance_couple|friends_peers|family_parent_child|siblings|boss_subordinate|hostile_stranger_rivals|period_royalty|inner_thought", "pronouns_a_to_b": "បង/អូន", "pronouns_b_to_a": "អូន/បង"}],\n'
                '  "honorifics": [{"source_term": "哥", "khmer_rendering": "បង", "context_note": "older male"}],\n'
                '  "story_glossary": {"ChineseTerm": "Consistent Khmer Rendering matching this story"}\n'
                "}"
            )
            try:
                raw_txt, prov_tag = FreeAIRouter.chat_completion(
                    prompt=prompt,
                    system_prompt="You are a master Chinese drama story analyst. Output valid JSON only.",
                    base_url=api_url or "built-in-smart",
                    api_key=api_key,
                    model=model or "built-in-smart",
                    json_mode=True,
                    temperature=0.20,
                    max_tokens=2200,
                    timeout=24,
                    allow_zero_key_free=True,
                )
                parsed = FreeAIRouter.extract_json_from_text(raw_txt)
                if isinstance(parsed, dict) and (parsed.get("story_arc_kh") or parsed.get("scene_arcs")):
                    llm_ok = True
                    base_analysis["engine"] = prov_tag or "built_in_free_ai"
                    for k in ("genre", "setting", "central_conflict", "story_arc_kh", "story_arc_en"):
                        if str(parsed.get(k) or "").strip():
                            base_analysis[k] = str(parsed[k]).strip()
                    era_val = str(parsed.get("era") or "").strip().lower()
                    if era_val in ("modern", "historical", "fantasy", "republic"):
                        base_analysis["era"] = era_val

                    # Merge LLM scene summaries onto real segment-backed scenes
                    llm_scenes = {
                        int(sc["scene_id"]): sc
                        for sc in (parsed.get("scene_arcs") or [])
                        if isinstance(sc, dict) and str(sc.get("scene_id", "")).isdigit()
                    }
                    for sc in base_analysis["scene_arcs"]:
                        lsc = llm_scenes.get(int(sc["scene_id"]))
                        if lsc:
                            if str(lsc.get("topic") or "").strip():
                                sc["topic"] = str(lsc["topic"]).strip()
                            if str(lsc.get("emotion") or "").strip():
                                sc["emotion"] = str(lsc["emotion"]).strip()
                            if str(lsc.get("plot_summary_kh") or "").strip():
                                sc["plot_summary_kh"] = str(lsc["plot_summary_kh"]).strip()
                            if str(lsc.get("continuity_link") or "").strip():
                                sc["continuity_link"] = str(lsc["continuity_link"]).strip()
                    base_analysis["movie_description_kh"] = base_analysis.get("story_arc_kh", "")
                    base_analysis["movie_description_en"] = base_analysis.get("story_arc_en", "")

                    if isinstance(parsed.get("characters"), list) and parsed["characters"]:
                        base_analysis["characters"] = parsed["characters"]
                    if isinstance(parsed.get("relationships"), list) and parsed["relationships"]:
                        base_analysis["relationships"] = parsed["relationships"]
                    if isinstance(parsed.get("honorifics"), list) and parsed["honorifics"]:
                        base_analysis["honorifics"] = parsed["honorifics"]
                    if isinstance(parsed.get("story_glossary"), dict):
                        merged_gl = dict(parsed["story_glossary"])
                        merged_gl.update(db_gmap)  # DB glossary always takes strict precedence
                        base_analysis["glossary"] = merged_gl
            except Exception:
                pass

        # Save story_analysis_v2.json
        if a_path:
            try:
                a_path.parent.mkdir(parents=True, exist_ok=True)
                a_path.write_text(json.dumps(base_analysis, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass

        # Synchronize into story_bible_v2.json cleanly
        if b_path:
            try:
                chars: List[BibleCharacter] = []
                for c in (base_analysis.get("characters") or []):
                    if isinstance(c, dict) and str(c.get("name") or "").strip():
                        gd = str(c.get("gender") or "unknown").strip().lower()
                        if gd not in ("male", "female", "unknown"):
                            gd = "unknown"
                        reg = str(c.get("default_register") or "casual").strip().lower()
                        if reg not in ("intimate", "casual", "warm", "formal", "cold", "aggressive"):
                            reg = "casual"
                        chars.append(BibleCharacter(
                            name=str(c["name"]).strip(),
                            gender=gd,
                            role=str(c.get("role") or ""),
                            personality=str(c.get("personality") or ""),
                            default_register=reg,
                        ))
                rels: List[RelationshipRule] = []
                valid_rt = {
                    "romance_couple", "friends_peers", "family_parent_child", "siblings",
                    "boss_subordinate", "hostile_stranger_rivals", "period_royalty", "inner_thought",
                }
                for r in (base_analysis.get("relationships") or []):
                    if isinstance(r, dict) and r.get("speaker_a") and r.get("speaker_b"):
                        rt = str(r.get("relation_type") or "friends_peers")
                        rels.append(RelationshipRule(
                            speaker_a=str(r["speaker_a"]).strip(),
                            speaker_b=str(r["speaker_b"]).strip(),
                            relation_type=rt if rt in valid_rt else "friends_peers",
                            pronouns_a_to_b=str(r.get("pronouns_a_to_b") or ""),
                            pronouns_b_to_a=str(r.get("pronouns_b_to_a") or ""),
                        ))
                hons = [
                    HonorificRule(
                        source_term=str(h["source_term"]).strip(),
                        khmer_rendering=str(h["khmer_rendering"]).strip(),
                        context_note=str(h.get("context_note") or ""),
                    )
                    for h in (base_analysis.get("honorifics") or [])
                    if isinstance(h, dict) and h.get("source_term") and h.get("khmer_rendering")
                ]
                scene_tones = [
                    SceneTone(
                        start_id=min(sc["seg_ids"]),
                        end_id=max(sc["seg_ids"]),
                        tone=f"{sc.get('topic', '')}: {sc.get('plot_summary_kh', '')}"[:180],
                    )
                    for sc in (base_analysis.get("scene_arcs") or [])
                    if sc.get("seg_ids")
                ]
                gloss_list = [
                    GlossaryEntry(source=str(k).strip(), target=str(v).strip())
                    for k, v in (base_analysis.get("glossary") or {}).items()
                    if str(k).strip() and str(v).strip()
                ]
                setting_full = str(base_analysis.get("story_arc_kh") or base_analysis.get("setting") or "").strip()[:320]
                merged_bible = StoryBible(
                    genre=str(base_analysis.get("genre") or "drama"),
                    setting=setting_full,
                    era=base_analysis.get("era") if base_analysis.get("era") in ("modern", "historical", "fantasy", "republic") else "modern",
                    characters=chars or (existing_bible.characters if existing_bible else []),
                    relationships=rels or (existing_bible.relationships if existing_bible else []),
                    honorifics=hons or (existing_bible.honorifics if existing_bible else []),
                    scene_tones=scene_tones or (existing_bible.scene_tones if existing_bible else []),
                    glossary=gloss_list or (existing_bible.glossary if existing_bible else []),
                    line_speakers=existing_bible.line_speakers if existing_bible else [],
                )
                save_story_bible(merged_bible, b_path)
            except Exception:
                pass

        return base_analysis

    @staticmethod
    def build_scene_context_brief(analysis: Optional[Dict[str, Any]], seg_ids: Optional[List[int]] = None) -> str:
        """Return cohesive Story Arc + Current & Neighbor Scene context so lines never stray off-topic."""
        if not isinstance(analysis, dict) or not analysis:
            return ""
        parts: List[str] = []
        arc_kh = str(analysis.get("story_arc_kh") or "").strip()
        arc_en = str(analysis.get("story_arc_en") or "").strip()
        if arc_kh or arc_en:
            parts.append(f"WHOLE STORY PLOT (DO NOT STRAY OFF-TOPIC): {arc_en or arc_kh}")
            if arc_kh and arc_en:
                parts.append(f"Khmer Plot Arc: {arc_kh}")
        scenes = analysis.get("scene_arcs") or []
        if scenes and seg_ids:
            id_set = set(int(x) for x in seg_ids)
            for idx, sc in enumerate(scenes):
                sc_ids = set(int(x) for x in (sc.get("seg_ids") or []))
                if id_set & sc_ids:
                    if idx > 0:
                        prev_sc = scenes[idx - 1]
                        parts.append(f"Previous Scene ({prev_sc.get('time_range', '')}): {prev_sc.get('plot_summary_kh', '')}")
                    parts.append(
                        f"CURRENT SCENE {sc.get('scene_id', idx + 1)} ({sc.get('time_range', '')}) [{sc.get('topic', '')}]: "
                        f"{sc.get('plot_summary_kh', '')} | {sc.get('continuity_link', '')}"
                    )
                    if idx + 1 < len(scenes):
                        nxt_sc = scenes[idx + 1]
                        parts.append(f"Next Scene ({nxt_sc.get('time_range', '')}): {nxt_sc.get('topic', '')}")
                    break
        gl_map = analysis.get("glossary") or {}
        if isinstance(gl_map, dict) and gl_map:
            top_terms = ", ".join(f"{k}={v}" for k, v in list(gl_map.items())[:12])
            parts.append(f"LOCKED STORY GLOSSARY: {top_terms}")
        return "\n".join(parts)


class FiveExpertCouncil:
    """
    Coordinates the 5 Built-In ZH->KH Experts across both Built-In LLMs and Offline/Mirror fallbacks.
    """

    @staticmethod
    def get_council_prompt_directive(story_brief: str = "", glossary_map: Optional[Dict[str, str]] = None) -> str:
        """Structured 5-Expert collaboration prompt injected into translation stages."""
        g_lines = "\n".join(f"- {k} => {v}" for k, v in list((glossary_map or {}).items())[:50])
        return (
            "5 BUILT-IN CHINESE-TO-KHMER TRANSLATION EXPERTS COUNCIL (COLLABORATIVE WORKFLOW):\n"
            "  [Expert 1 - Chinese Subtext & Idioms]: Decode idioms, tone, implied intent, honorifics & relationships accurately.\n"
            "  [Expert 2 - Glossary & Topic Lock]: Enforce ALL Glossary terms below strictly & stay 100% aligned with the Story Plot.\n"
            "  [Expert 3 - Natural Spoken Khmer Director]: Translate into warm, lifelike conversational Khmer (បង/អូន/ឯង/ណ៎ា/ចឹង), NEVER robotic textbook Khmer.\n"
            "  [Expert 4 - Dubbing Rhythm Fitter]: Match spoken Khmer syllable length neatly to slot duration without dropping meaning.\n"
            "  [Expert 5 - QA & Continuity Critic]: Ensure 100% pure Khmer script (ZERO Chinese characters), consistent pronouns & scene continuity.\n"
            + (f"\nSTORY ANALYST PLOT & SCENE CONTEXT:\n{story_brief}\n" if story_brief else "")
            + (f"\nLOCKED GLOSSARY (MUST USE EXACT KHMER TERMS):\n{g_lines}\n" if g_lines else "")
        )

    @staticmethod
    def expert1_unpack_subtext(zh_text: str) -> Dict[str, Any]:
        """Expert 1: Extract speaker cue, question/exclamation tone & idiom hints from Chinese text."""
        t = str(zh_text or "").strip()
        speaker_cue = ""
        m_sp = re.match(r"^([\u4e00-\u9fffA-Za-z0-9_\-]{1,10})\s*[:：]\s*(.+)$", t)
        if m_sp:
            speaker_cue = m_sp.group(1).strip()
            t = m_sp.group(2).strip()
        idiom_hints = [f"{k}={v}" for k, v in _COMMON_ZH_SUBTEXT_HINTS if k in t]
        return {
            "clean_zh": t,
            "speaker_cue": speaker_cue,
            "idiom_hints": idiom_hints,
            "is_question": t.endswith(("?", "？", "吗", "呢", "嘛")),
            "is_exclamation": t.endswith(("!", "！")),
        }

    @staticmethod
    def expert2_protect_glossary_tokens(zh_text: str, glossary_map: Dict[str, str]) -> Tuple[str, Dict[str, str]]:
        """
        Expert 2 (Pre-NMT Shield): Protect longer multi-character Chinese Glossary terms BEFORE NMT mirror calls
        using numeric bracket tokens `[[7701]]` that translators preserve safely without breaking Chinese syntax.
        """
        if not zh_text or not glossary_map:
            return zh_text, {}
        protected = str(zh_text)
        token_map: Dict[str, str] = {}
        idx = 0
        for src in sorted(glossary_map.keys(), key=len, reverse=True):
            dst = glossary_map[src]
            if src and dst and src in protected and re.search(r"[\u4e00-\u9fff]", src):
                tok = f"99{idx + 10:02d}"
                protected = protected.replace(src, f" {tok} ")
                token_map[tok] = dst
                idx += 1
        return re.sub(r"\s+", " ", protected).strip(), token_map

    @staticmethod
    def expert2_restore_and_enforce_glossary(kh_text: str, token_map: Dict[str, str], glossary_map: Dict[str, str]) -> str:
        """Expert 2 (Post-Translation Lock): Restore shielded tokens & enforce exact glossary terms (`len(src) DESC`)."""
        out = str(kh_text or "")
        for tok, dst in token_map.items():
            out = re.sub(rf"\s*{re.escape(tok)}\s*", f" {dst} ", out)
        for src in sorted((glossary_map or {}).keys(), key=len, reverse=True):
            dst = glossary_map[src]
            if src and dst and src in out:
                out = out.replace(src, f" {dst} ")
        return re.sub(r"\s+", " ", out).strip()

    @staticmethod
    def expert4_fit_spoken_duration(kh_text: str, dur_s: float) -> str:
        """Expert 4: Trim redundant fillers softly only when line exceeds comfortable spoken rate."""
        t = str(kh_text or "").strip()
        if not t or dur_s <= 0:
            return t
        max_g = max(8, int(round(dur_s * 12.0)))
        if count_khmer_graphemes(t) <= max_g:
            return t
        # Trim redundant polite fillers gently without breaking sentence meaning
        for filler in ("ណាស់ណា", "ពិតជាខ្លាំងណាស់", "ខ្លាំងណាស់", "ពិតមែនហើយ", "ទៅណា", "ចុះណា"):
            if filler in t:
                cand = re.sub(rf"\s*{re.escape(filler)}\s*", " ", t).strip()
                if count_khmer_graphemes(cand) >= max(5, max_g // 2):
                    t = cand
                if count_khmer_graphemes(t) <= max_g:
                    break
        return re.sub(r"\s+", " ", t).strip()

    @staticmethod
    def expert5_audit_line(
        zh_text: str,
        kh_text: str,
        glossary_map: Optional[Dict[str, str]] = None,
        dur_s: float = 2.0,
    ) -> Tuple[str, float, str]:
        """Expert 5: Final clean Unicode + Chinese purge + Glossary check + score."""
        from core.translator import strip_chinese_from_khmer, normalize_dub_khmer_text

        clean = sanitize_khmer_unicode(normalize_dub_khmer_text(strip_chinese_from_khmer(kh_text)))
        issues: List[str] = []
        score = 8.8
        if not clean or not re.search(r"[\u1780-\u17FF]", clean):
            return "", 2.0, "Missing Khmer translation"
        if re.search(r"[\u4e00-\u9fff]", clean):
            score -= 4.0
            issues.append("Residual Chinese leaked")
        if glossary_map:
            for src, dst in glossary_map.items():
                if src in (zh_text or "") and dst not in clean:
                    score -= 1.0
                    issues.append(f"Glossary missing '{dst}' for '{src}'")
        if dur_s > 0.5 and count_khmer_graphemes(clean) > int(round(dur_s * 14.5)) + 6:
            score -= 0.7
            issues.append("Slightly long for dubbing slot")
        if clean.startswith("តើ"):
            score -= 0.8
            issues.append("Stiff opening 'តើ'")
        notes = "; ".join(issues) if issues else "5-Expert QA OK"
        return clean, round(max(1.0, min(10.0, score)), 2), notes
