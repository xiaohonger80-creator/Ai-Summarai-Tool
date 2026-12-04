# -*- coding: utf-8 -*-
"""
tests/test_translation_v2.py
Comprehensive test suite & 10-line mixed ZH/EN demo for the Khmer Dubbing Translation v2 pipeline:
  1. Stage 0 code-only clean & merge (ZH, EN, hyphenation, noise drop, overlap repair).
  2. Stage 4 deterministic Khmer code checks (grapheme clusters, CJK/Latin leftover,
     Thai/Lao foreign script, broken coeng/dotted circles, written style, duplicate, length).
  3. StructuredLLMRunner Pydantic repair retry, batch halving fallback & deterministic disk cache.
  4. Full 10-line ZH/EN Drama Script e2e (`Stages 0 -> 8`) verifying:
       - Story Bible runs once on whole script
       - Understand Intent outputs plain English
       - Critic runs ONLY on Stage-4-flagged lines and triggers Stage 3 retry cleanly
       - Stage 6 fits timing by true Khmer grapheme clusters & preserves pauses
       - Stage 8 exports `.km.srt` + `.km.json`
  5. Translation Memory save-on-edit loop + `legacy | v2` switcher + headless PySide6 dialog smoke test.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.translation_memory import TranslationMemory
from core.translators.auto_checks import count_khmer_graphemes, run_auto_checks_on_line, sanitize_khmer_unicode
from core.translators.clean_merge import clean_and_merge_segments, detect_source_language
from core.translators.gemini_structured import StructuredLLMRunner, load_v2_config
from core.translators.translation_v2_adapter import V2TranslationStrategy, resolve_translation_engine
from core.translators.v2_pipeline import KhmerDubbingPipelineV2
from core.translators.v2_schemas import (
    UnderstandBatchOutput,
    UnderstoodLine,
)


TEN_LINE_BILINGUAL_SCRIPT = [
    {"id": 1, "start_ms": 500, "end_ms": 2600, "zh_text": "你到底什么意思？少在这儿装蒜！", "speaker": "Lin Mei", "voice_override": "female"},
    {"id": 2, "start_ms": 2800, "end_ms": 5200, "zh_text": "别让我给你背黑锅！", "speaker": "Chen Hao", "voice_override": "male"},
    {"id": 3, "start_ms": 5400, "end_ms": 7900, "zh_text": "行啦行啦，算我怕了你了。", "speaker": "Lin Mei", "voice_override": "female"},
    {"id": 4, "start_ms": 8100, "end_ms": 10600, "zh_text": "张总，这份文件我已经核对过了，请您过目。", "speaker": "Chen Hao", "voice_override": "male"},
    {"id": 5, "start_ms": 10800, "end_ms": 13200, "zh_text": "妈，您别操心了，我自己能处理。", "speaker": "Lin Mei", "voice_override": "female"},
    {"id": 6, "start_ms": 13500, "end_ms": 16200, "text": "Oh, brilliant! That's just what we needed today.", "speaker": "Alex", "voice_override": "male"},
    {"id": 7, "start_ms": 16500, "end_ms": 19300, "text": "He messed it up again—I swear I could kill him!", "speaker": "Alex", "voice_override": "male"},
    {"id": 8, "start_ms": 19500, "end_ms": 22000, "text": "Cut it out, will you? You're pushing your luck.", "speaker": "Sarah", "voice_override": "female"},
    {"id": 9, "start_ms": 22200, "end_ms": 24800, "text": "Can you believe he just blew me off like that?", "speaker": "Sarah", "voice_override": "female"},
    {"id": 10, "start_ms": 25000, "end_ms": 27600, "text": "Pull yourself together, we're not done yet.", "speaker": "Alex", "voice_override": "male"},
]

GOLD_INTENTS = {
    1: ("What do you actually mean? Stop playing innocent here!", "装蒜 = pretend ignorance", "angry", "hostile", True, False),
    2: ("Do NOT try to pin your blame on me!", "背黑锅 = take the fall as scapegoat", "furious", "hostile", False, True),
    3: ("Alright alright, fine, you win—I give up.", "行啦行啦/算我怕了你 = playful surrender/coaxing", "teasing", "intimate", False, False),
    4: ("President Zhang, I have double-checked this file; please take a look.", "张总 + 过目 = polite boss review", "neutral", "respectful", False, False),
    5: ("Mom, stop worrying about me, I can handle this myself.", "妈/别操心 = reassuring warmth", "tender", "warm", False, False),
    6: ("Great, another disaster on top of everything else today.", "sarcastic exclamation, not genuine praise", "sarcastic", "casual", False, False),
    7: ("He ruined things again—I am furious beyond words!", "hyperbolic rage expression, NOT literal murder", "furious", "casual", False, True),
    8: ("Stop acting up right now! Don't test my patience.", "phrasal verb cut it out + pushing your luck", "angry", "casual", False, False),
    9: ("Can you believe he brushed me off coldly like that?", "blew me off = stood up / dismissed", "shocked", "casual", True, False),
    10: ("Calm down and refocus, we still have a chance.", "pull yourself together = regain composure", "urgent", "warm", False, True),
}

GOLD_KHMER = {
    1: "ឯងចង់និយាយស្អីហ្នឹង? កុំមកធ្វើពុតនៅទីនេះ!",
    2: "កុំមកទម្លាក់កំហុសលើខ្ញុំឲ្យសោះ!",
    3: "បានហើយៗ ខ្ញុំសុំចាញ់ឯងហើយណា!",
    4: "លោកប្រធានចាង ឯកសារនេះខ្ញុំពិនិត្យរួចហើយ សូមមើលបន្តិច។",
    5: "ម៉ាក់កុំបារម្ភអី កូនដោះស្រាយខ្លួនឯងបានណា!",
    6: "អីយ៉ា ល្អណាស់ហ្នឹង! ត្រូវការអារឿងស៊យចឹងមែនថ្ងៃនេះ។",
    7: "អាហ្នឹងធ្វើខូចការទៀតហើយ! ខឹងឡើងចង់ផ្ទុះហើយវ៉ើយ!",
    8: "ឈប់ធ្វើចឹងទៅណា! កុំបានចិត្តពេក!",
    9: "ជឿអត់? គាត់បោះដៃចោលខ្ញុំស្រស់ៗចឹងតែម្តង!",
    10: "តាំងស្មារតីឡើងវិញមក ពួកយើងមិនទាន់ចាញ់ទេណា!",
}


class MockDramaLLM:
    """Deterministic stateful mock exercising real prompt templates, Pydantic models & Critic loop."""

    def __init__(self, inject_bad_line2_once: bool = True):
        self.inject_bad_line2_once = inject_bad_line2_once
        self.calls: list[tuple[str, str]] = []
        self.critic_seen_ids: list[int] = []
        self.bad_injected = False

    def __call__(self, stage: str, prompt: str, model: str, schema_cls):
        self.calls.append((stage, model))
        if stage == "story_bible":
            return {
                "genre": "modern drama / comedy thriller",
                "setting": "office & apartment",
                "era": "modern",
                "characters": [
                    {"name": "Lin Mei", "gender": "female", "age_group": "young_adult", "role": "protagonist", "personality": "sharp", "default_register": "casual"},
                    {"name": "Chen Hao", "gender": "male", "age_group": "young_adult", "role": "colleague", "personality": "direct", "default_register": "casual"},
                    {"name": "Alex", "gender": "male", "age_group": "young_adult", "role": "partner", "personality": "expressive", "default_register": "casual"},
                    {"name": "Sarah", "gender": "female", "age_group": "young_adult", "role": "partner", "personality": "fiery", "default_register": "casual"},
                ],
                "relationships": [
                    {"speaker_a": "Lin Mei", "speaker_b": "Chen Hao", "relation_type": "friends_peers", "a_to_b_register": "casual", "b_to_a_register": "casual", "pronouns_a_to_b": "ខ្ញុំ / ឯង", "pronouns_b_to_a": "ខ្ញុំ / ឯង"},
                    {"speaker_a": "Alex", "speaker_b": "Sarah", "relation_type": "romance_couple", "a_to_b_register": "intimate", "b_to_a_register": "intimate", "pronouns_a_to_b": "បង / អូន", "pronouns_b_to_a": "អូន / បង"},
                ],
                "honorifics": [{"source_term": "张总", "khmer_rendering": "លោកប្រធានចាង", "context_note": "boss"}],
                "glossary": [{"source": "张总", "target": "លោកប្រធានចាង"}],
                "line_speakers": [],
            }

        if stage == "understand":
            import re
            ids = [int(x) for x in re.findall(r'"id":\s*(\d+)', prompt)]
            items = []
            for sid in ids:
                intent, fig, emo, reg, is_q, pause = GOLD_INTENTS[sid]
                items.append({
                    "id": sid,
                    "speaker": TEN_LINE_BILINGUAL_SCRIPT[sid - 1]["speaker"],
                    "addressee": "LISTENER",
                    "intent_en": intent,
                    "figurative_note": fig,
                    "emotion": emo,
                    "speech_register": reg,
                    "is_question": is_q,
                    "needs_pause_after": pause,
                })
            return {"items": items}

        if stage in ("rewrite", "rewrite_retry"):
            import re
            ids = [int(x) for x in re.findall(r'"id":\s*(\d+)', prompt)]
            items = []
            for sid in ids:
                if stage == "rewrite" and sid == 2 and self.inject_bad_line2_once and not self.bad_injected:
                    self.bad_injected = True
                    # Deliberately inject stiff + leftover Chinese bug so Stage 4 flags line 2 ONLY!
                    kh = "កុំឲ្យខ្ញុំស្ពាយ背黑锅តើអ្នកយល់ទេ!"
                else:
                    kh = GOLD_KHMER[sid]
                items.append({"id": sid, "kh_spoken": kh, "pronoun_choice": "auto", "particles_used": "ណា/ហ្នឹង"})
            return {"items": items}

        if stage == "critic":
            import re
            ids = [int(x) for x in re.findall(r'"id":\s*(\d+)', prompt)]
            self.critic_seen_ids.extend(ids)
            reviews = []
            for sid in ids:
                reviews.append({
                    "id": sid,
                    "score": 4,
                    "naturalness": 4,
                    "accuracy": 5,
                    "tone": 6,
                    "consistency": 5,
                    "issues": ["Leftover Chinese characters and stiff តើ question phrasing"],
                    "fix_hint": "Remove CJK tokens and replace with natural spoken idiom កុំមកទម្លាក់កំហុសលើខ្ញុំឲ្យសោះ!",
                    "suggested_kh": "",  # Force Stage 3 retry loop verification
                })
            return {"reviews": reviews}

        if stage == "dub_fit":
            import re
            ids = [int(x) for x in re.findall(r'"id":\s*(\d+)', prompt)]
            return {"items": [{"id": sid, "kh_dub_fit": GOLD_KHMER.get(sid, "បាទ ដឹងហើយ!"), "note": "fitted"} for sid in ids]}

        raise ValueError(f"Unexpected mock stage: {stage}")


class TestTranslationV2(unittest.TestCase):

    def test_01_stage0_clean_and_merge_zh_en(self):
        raw = [
            {"id": 1, "start_ms": 0, "end_ms": 700, "zh_text": "[Music]"},
            {"id": 2, "start_ms": 800, "end_ms": 1400, "text": "What are you", "speaker": "SPEAKER_01"},
            {"id": 3, "start_ms": 1600, "end_ms": 2400, "text": "do-\ning here?", "speaker": "SPEAKER_01"},
            {"id": 4, "start_ms": 2700, "end_ms": 3200, "zh_text": "别在这儿", "speaker": "SPEAKER_02"},
            {"id": 5, "start_ms": 3350, "end_ms": 4200, "zh_text": "装蒜！", "speaker": "SPEAKER_02"},
        ]
        cleaned = clean_and_merge_segments(raw)
        self.assertEqual(len(cleaned), 2, "Noise dropped & incomplete EN/ZH pairs merged cleanly")
        self.assertEqual(cleaned[0].lang, "en")
        self.assertEqual(cleaned[0].text, "What are you doing here?")
        self.assertEqual(cleaned[1].lang, "zh")
        self.assertEqual(cleaned[1].text, "别在这儿装蒜！")
        self.assertEqual(detect_source_language("Are you OK?"), "en")

    def test_02_stage4_khmer_graphemes_and_auto_checks(self):
        # True Khmer syllable/cluster counting vs UTF-16 len()
        self.assertEqual(count_khmer_graphemes("ខ្ញុំ"), 1)
        self.assertLess(count_khmer_graphemes("និយាយលេងមែនហ្នឹង!"), len("និយាយលេងមែនហ្នឹង!"))

        f_empty = run_auto_checks_on_line(kh_text="   ")
        self.assertTrue(any(f.code == "EMPTY_OR_NO_KHMER" for f in f_empty))

        f_cjk = run_auto_checks_on_line(kh_text="សួស្តី你好")
        self.assertTrue(any(f.code == "LEFTOVER_CJK" for f in f_cjk))

        f_lat = run_auto_checks_on_line(kh_text="គាត់និយាយ seriously ណាស់")
        self.assertTrue(any(f.code == "LEFTOVER_LATIN" for f in f_lat))

        f_thai = run_auto_checks_on_line(kh_text="សួស្តីครับ")
        self.assertTrue(any(f.code == "FOREIGN_SCRIPT" for f in f_thai))

        f_broken = run_auto_checks_on_line(kh_text="សួស្តី\u25ccខ្ញុ\u17d2")
        self.assertTrue(any(f.code == "BROKEN_KHMER_UNICODE" for f in f_broken))
        self.assertNotIn("\u25cc", sanitize_khmer_unicode("សួស្តី\u25cc"))

        f_stiff = run_auto_checks_on_line(kh_text="តើអ្នកកំពុងធ្វើអ្វីយ៉ាងដូចម្តេច?")
        self.assertTrue(any(f.code == "WRITTEN_STYLE" for f in f_stiff))

        f_dup = run_auto_checks_on_line(kh_text="មិនអីទេ", source_text="去死吧", prev_kh_text="មិនអីទេ", prev_source_text="没事")
        self.assertTrue(any(f.code == "DUPLICATE_NEIGHBOR" for f in f_dup))

        f_long = run_auto_checks_on_line(kh_text="ខ្ញុំមិនអាចយល់បានទេថាហេតុអ្វីបានជាអ្នកធ្វើបែបនេះដាក់ខ្ញុំរហូតចឹង", dur_s=1.0, target_cps=8.5, tolerance_pct=20)
        self.assertTrue(any(f.code == "TOO_LONG" for f in f_long))

        f_gl = run_auto_checks_on_line(kh_text="គាត់មកដល់ហើយ", source_text="张总来了", glossary={"张总": "លោកប្រធានចាង"})
        self.assertTrue(any(f.code == "GLOSSARY_MISMATCH" for f in f_gl))

    def test_03_structured_runner_retry_split_and_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_v2_config()
            cfg["translation"]["cache_dir"] = str(Path(tmp) / "cache")
            state = {"n": 0}

            def mock_retry_split(stage, prompt, model, schema_cls):
                state["n"] += 1
                # First attempt returns corrupt JSON; retry succeeds; 2-item batch splits if >1 item
                if state["n"] == 1:
                    return "{bad json"
                if '"id": 1' in prompt and '"id": 2' in prompt:
                    raise ValueError("Force batch halving check")
                if '"id": 1' in prompt:
                    return {"items": [{"id": 1, "intent_en": "Line 1 meaning"}]}
                return {"items": [{"id": 2, "intent_en": "Line 2 meaning"}]}

            runner = StructuredLLMRunner(config=cfg, mock_caller=mock_retry_split)
            rows = runner.generate_batch_with_split(
                stage="understand",
                items=[{"id": 1}, {"id": 2}],
                build_prompt_fn=lambda sub: json.dumps(sub),
                schema_cls=UnderstandBatchOutput,
                list_field="items",
                model_name="gemini-2.5-flash",
                prompt_version="2.0.0",
            )
            self.assertEqual(len(rows), 2)
            # Re-run single item -> hits disk cache!
            before_calls = runner.stats["llm_calls"]
            single = runner.generate_structured(
                stage="understand",
                prompt=json.dumps([{"id": 1}]),
                schema_cls=UnderstandBatchOutput,
                model_name="gemini-2.5-flash",
                prompt_version="2.0.0",
            )
            self.assertEqual(single.items[0].intent_en, "Line 1 meaning")
            self.assertEqual(runner.stats["llm_calls"], before_calls)
            self.assertEqual(runner.stats["cache_hits"], 1)

    def test_04_end_to_end_10_line_pipeline_and_flagged_only_critic(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_v2_config()
            cfg["translation"]["cache_dir"] = str(Path(tmp) / "cache")
            mock_llm = MockDramaLLM(inject_bad_line2_once=True)
            runner = StructuredLLMRunner(config=cfg, mock_caller=mock_llm)
            tm = TranslationMemory(db_path=Path(tmp) / "tm.db", json_path=Path(tmp) / "tm.json")

            pipe = KhmerDubbingPipelineV2(runner=runner, config=cfg, tm=tm, checkpoint_dir=tmp)
            out_dir = Path(tmp) / "exports"
            results = pipe.run(
                TEN_LINE_BILINGUAL_SCRIPT,
                export_dir=out_dir,
                export_stem="drama_ep1",
            )

            self.assertEqual(len(results), 10)
            # Stage 1 ran whole script once
            bible_calls = [c for c in mock_llm.calls if c[0] == "story_bible"]
            self.assertEqual(len(bible_calls), 1)
            # Critic ONLY received line 2 (flagged for leftover Chinese + stiff 'តើ') — NOT all 10 lines!
            self.assertEqual(mock_llm.critic_seen_ids, [2])
            # Retry fixed line 2 cleanly
            line2 = next(r for r in results if r.id == 2)
            self.assertNotIn("背黑锅", line2.kh_dub)
            self.assertNotIn("តើ", line2.kh_dub)
            self.assertGreaterEqual(line2.score, 8.0)
            self.assertFalse(line2.needs_review)
            self.assertTrue(line2.intent_en)
            self.assertGreater(line2.graphemes, 0)
            self.assertGreater(line2.cps, 0.0)
            # Stage 8 files written cleanly
            self.assertTrue((out_dir / "drama_ep1.km.srt").exists())
            self.assertTrue((out_dir / "drama_ep1.km.json").exists())

    def test_05_tm_feedback_and_legacy_vs_v2_adapter_and_qt_dialogs(self):
        with tempfile.TemporaryDirectory() as tmp:
            tm = TranslationMemory(db_path=Path(tmp) / "tm.db", json_path=Path(tmp) / "tm.json")
            self.assertTrue(tm.save_human_edit(
                src_text="少在这儿装蒜！",
                natural_kh="កុំមកធ្វើពុតនៅទីនេះ!",
                previous_kh="កុំធ្វើខ្ទឹមស",
                intent_en="Stop pretending ignorance",
                speaker_role="SPEAKER_01",
            ))
            hits = tm.retrieve_for_batch(["少在这儿装蒜"], top_k=3)
            self.assertGreaterEqual(len(hits), 1)
            self.assertEqual(hits[0]["natural_kh"], "កុំមកធ្វើពុតនៅទីនេះ!")

            self.assertEqual(resolve_translation_engine(), "v2")
            self.assertEqual(resolve_translation_engine(override="legacy"), "legacy")

            strat = V2TranslationStrategy(
                checkpoint_dir=tmp,
                mock_caller=MockDramaLLM(inject_bad_line2_once=False),
            )
            enriched = strat.translate(TEN_LINE_BILINGUAL_SCRIPT[:4])
            self.assertEqual(len(enriched), 4)
            self.assertTrue(all("kh_text" in row and "intent_en" in row and "cps" in row for row in enriched))

            # Headless PySide6 dialog instantiation check
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PySide6.QtWidgets import QApplication
            from ui.dialogs.story_bible_dialog import StoryBibleDialog
            from core.translators.story_bible import save_story_bible

            app = QApplication.instance() or QApplication([])
            sb_path = Path(tmp) / "story_bible_v2.json"
            save_story_bible(strat.story_bible, sb_path)
            dlg = StoryBibleDialog(sb_path)
            self.assertEqual(dlg.tbl_chars.rowCount(), 4)
            dlg.close()


def run_demo() -> None:
    """10-line A/B Demo comparing literal/legacy style vs v2 Intent -> Spoken Khmer output."""
    with tempfile.TemporaryDirectory() as tmp:
        cfg = load_v2_config()
        cfg["translation"]["cache_dir"] = str(Path(tmp) / "cache")
        mock_llm = MockDramaLLM(inject_bad_line2_once=True)
        runner = StructuredLLMRunner(config=cfg, mock_caller=mock_llm)
        pipe = KhmerDubbingPipelineV2(runner=runner, config=cfg, checkpoint_dir=tmp)
        results = pipe.run(TEN_LINE_BILINGUAL_SCRIPT, export_dir=tmp, export_stem="demo_10")
        print(f"=== Spoken Khmer Dubbing Pipeline v2 Demo ({len(results)} lines, Critic inspected IDs: {mock_llm.critic_seen_ids}) ===")
        for r in results:
            print(f"[{r.id:02d}] ({r.lang} | {r.speaker}->{r.addressee} | {r.emotion})")
            print(f"     SRC   : {r.source_text}")
            print(f"     INTENT: {r.intent_en}")
            print(f"     KH DUB: {r.kh_dub}  (graphemes={r.graphemes}/{r.target_graphemes}, cps={r.cps}, score={r.score})")


if __name__ == "__main__":
    if "--demo" in sys.argv:
        run_demo()
    else:
        unittest.main(verbosity=2)
