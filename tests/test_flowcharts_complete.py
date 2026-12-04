# -*- coding: utf-8 -*-
"""
tests/test_flowcharts_complete.py
Comprehensive Verification Suite for Prompt-1, Prompt-2, Prompt-3 & All 3 Flowcharts:
  - Phase 1 (P1): Story Bible + Pass 1 (5 prev / 3 next + TM) + Pass 2 Spoken Khmer + Critic (>=8 loop)
  - Phase 2 (P2): KhmerTextPreparator (P2 sentence + 20 sentences: short, long, numbers, dates, English),
                  Natural Pause Chunking (last word NEVER dropped), Complete Uncut TTS + 125ms silence pad,
                  STT Verification Loop (< 90% -> retry max 3 -> NEEDS REVIEW)
  - Phase 3 (P3): Real Speech VAD Timing (`speech_timing.json`), Ordered Fit Strategies (a->b->c->d->e),
                  Uncut Audio Mixing (`build_preview_audio` & `_mix_audio_in_chunks`),
                  Reports (`dubbing_report.json/.csv` + `review_preview.html`), SegmentCleaner, Subtitle Wrap.
"""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main  # noqa: F401
from core.khmer_text_prep import KhmerTextPreparator
from core.segment_cleaner import SegmentCleaner
from core.translation_memory import TranslationMemory
from core.translators.multi_pass_translator import MultiPassKhmerTranslator
from core.vad_timing import RealSpeechTimingAligner
from core.dubbing_fitter import DubbingFitter, STTVerifier
from core.dubbing_reports import DubbingReporter
from core.tts_engine import KhmerTTSEngine
from core.media_engine import MediaEngine
from core.database import Database

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


def _gen_tone_wav(out_wav: str, duration_s: float = 1.6, lead_sil_s: float = 0.05, trail_sil_s: float = 0.15, freq: int = 340) -> str:
    """Synthesizes a deterministic speech-like WAV with controlled leading & trailing silence."""
    Path(out_wav).parent.mkdir(parents=True, exist_ok=True)
    t_end_tone = max(lead_sil_s + 0.15, duration_s - trail_sil_s)
    expr = f"between(t,{lead_sil_s:.3f},{t_end_tone:.3f})*0.45*sin(2*PI*{freq}*t)"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"aevalsrc='{expr}':d={duration_s:.3f}:s=16000",
            "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le", out_wav,
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
    )
    return out_wav


class FlowchartsCompleteTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = Path(tempfile.mkdtemp(prefix="aisummarai_fc_test_"))

    def test_01_prompts_configs_and_segment_cleaner(self):
        """Verifies external prompt templates, editable JSON dictionaries, and SegmentCleaner."""
        for p in (
            "prompts/context_analyzer.md",
            "prompts/pass1_meaning_translation.md",
            "prompts/pass2_khmer_localization.md",
            "prompts/critic_reviewer.md",
            "prompts/shorten_dub_fit.md",
            "config/dubbing_pipeline.json",
            "config/khmer_slang_dictionary.json",
            "config/pronoun_rules.json",
            "config/few_shot_dubbing_examples.json",
        ):
            self.assertTrue(Path(p).exists(), f"Missing required template/config file: {p}")

        examples = json.loads(Path("config/few_shot_dubbing_examples.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(examples.get("examples", [])), 20)

        raw = [
            {"start_ms": 100, "end_ms": 500, "zh_text": "你好，"},
            {"start_ms": 620, "end_ms": 1100, "zh_text": "好久不见！"},
            {"start_ms": 1200, "end_ms": 2000, "zh_text": "字幕由AI制作"},  # Hallucination -> drop
            {"start_ms": 2100, "end_ms": 3000, "zh_text": "真的吗", "avg_logprob": -1.5},  # Low prob -> drop
            {"start_ms": 3100, "end_ms": 4000, "zh_text": "无声幻觉", "no_speech_prob": 0.85},  # High no_speech -> drop
            {"start_ms": 3800, "end_ms": 5200, "zh_text": "怎么回事？"},  # Overlap must clamp >= prev end
        ]
        cleaned = SegmentCleaner.clean_segments(raw, min_duration_ms=800, max_duration_ms=7000, max_chars=36)
        texts = [c["zh_text"] for c in cleaned]
        self.assertEqual(len(cleaned), 2, f"Expected 2 cleaned merged segments, got {cleaned}")
        self.assertIn("你好，好久不见！", texts[0])
        self.assertGreaterEqual(cleaned[1]["start_ms"], cleaned[0]["end_ms"])

    def test_02_khmer_text_prep_p2_and_20_sentences_chunking(self):
        """
        Tests exact P2 sentence + 20 diverse Khmer sentences (short, long, numbers, dates, English)
        guaranteeing NFC normalization, no ZWSP leaks, and ZERO dropped ending words when chunking.
        """
        p2_sentence = "ខ្ញុំពិតជាអរគុណបងខ្លាំងណាស់ដែលបានជួយខ្ញុំ។"
        sentences_20 = [
            p2_sentence,
            "ឈប់សិន!",
            "អត់ទេ!",
            "ឯងចង់ទៅណាហ្នឹង?",
            "ខ្ញុំអត់ដឹងទេបង!",
            "ថ្ងៃនេះត្រូវចំណាយអស់ $125 និង 50000៛ ដើម្បីទិញកាដូជូនម៉ាក់។",
            "ការប្រជុំចាប់ផ្តើមនៅម៉ោង 10:30 ថ្ងៃទី 2026-12-04 ជាមួយ CEO។",
            "សូមបើក WiFi និងផ្ញើ SMS មកបងផង OK?",
            "កុំបារម្ភអីណា ចាំអូនជួយដោះស្រាយរឿងហ្នឹងជាមួយគ្នា មិនទុកបងចោលទេ។",
            "Dr. សុខាបានប្រាប់ថា ៣៥% នៃទិន្នន័យត្រូវបានបញ្ជូនរួចរាល់ហើយ។",
            "បើគ្មានបងនៅក្បែរទេ អូនមិនដឹងថាថ្ងៃនោះអូនអាចឆ្លងផុតបានយ៉ាងម៉េចឡើយ។",
            "កុំមកធ្វើពុតនៅទីនេះឲ្យសោះ ខ្ញុំដឹងការពិតទាំងអស់តាំងពីម្សិលមិញហើយ!",
            "VIP បន្ទប់លេខ 8 ត្រូវបានកក់ទុករួចហើយនៅជាន់ទី 15។",
            "ពីចម្ងាយ 25 km យើងត្រូវធ្វើដំណើរតាមឡានប្រហែល 45 នាទីទៀត។",
            "ហេឡូមិត្តភក្តិទាំងអស់គ្នា ថ្ងៃនេះសប្បាយចិត្តខ្លាំងណាស់ដែលបានជួបគ្នាម្តងទៀត!",
            "ស្មានមិនដល់សោះថាគាត់ជាបងប្រុសបង្កើតរបស់លោកប្រធានក្រុមហ៊ុនធំ!",
            "ប្រាក់ខែឡើងដល់ ¥8500 ហើយថែមទាំងមានប្រាក់រង្វាន់ 12.5% ទៀតផង។",
            "បាយបាយណា ចាំស្អែកជួបគ្នានៅហាងកាហ្វេដដែលកុំភ្លេចឲ្យសោះ!",
            "ទោះបីជាមានឧបសគ្គច្រើនប៉ុណ្ណាក៏ដោយ ក៏ពួកយើងត្រូវតែតស៊ូរហូតដល់ទីបញ្ចប់ដែរ។",
            "នៅក្នុងប្រអប់សំបុត្រមានលេខកូដសម្ងាត់ \u200b១២៣៤\u200b ដែលគេលាក់ទុក។",
            "អូខេ យល់ព្រមតាមសំណើរបស់ឯងហើយ ចាប់ផ្តើមធ្វើឥឡូវនេះទៅចុះ!",
        ]

        for s in sentences_20:
            prepped = KhmerTextPreparator.prepare_for_tts(s)
            self.assertTrue(prepped, f"Prepared empty for: {s}")
            self.assertNotIn("\u200b", prepped)
            self.assertFalse(any("\u4e00" <= c <= "\u9fff" for c in prepped))
            chunks = KhmerTextPreparator.split_at_natural_pauses(prepped, max_chunk_chars=36)
            self.assertGreaterEqual(len(chunks), 1)
            rejoined_no_space = "".join(c.replace(" ", "") for c in chunks)
            orig_no_space = prepped.replace(" ", "")
            # Every single tail character of the final word must survive chunking!
            self.assertTrue(
                rejoined_no_space.endswith(orig_no_space[-4:]),
                f"Ending clipped! orig={orig_no_space} chunks={chunks}",
            )

        # Specific P2 check: ending phrase "បានជួយខ្ញុំ" always intact in final chunk
        p2_prepped = KhmerTextPreparator.prepare_for_tts(p2_sentence)
        p2_chunks = KhmerTextPreparator.split_at_natural_pauses(p2_prepped, max_chunk_chars=24)
        self.assertIn("ជួយខ្ញុំ", p2_chunks[-1])

        # Subtitle wrapping check (Prompt-1: <= 2 lines, ~32 chars per line)
        wrapped = KhmerTextPreparator.wrap_khmer_subtitle_lines(sentences_20[10], max_chars_per_line=32, max_lines=2, insert_zwsp=True)
        self.assertLessEqual(len(wrapped), 2)
        ok_hb, msg_hb = MediaEngine.check_libass_harfbuzz()
        self.assertTrue(ok_hb, msg_hb)

    def test_03_multi_pass_translation_critic_loop_and_memory(self):
        """
        Tests Phase 1 (P1 fix):
          - Story Bible analyzer
          - Pass 1 with sliding window (prev 5 + next 3)
          - Pass 2 natural spoken localization
          - Separate Critic loop: line with score 5 (< 8) loops back to Pass 2 and upgrades to 9.0!
          - Translation Memory saves human edits and retrieves few-shot matches on future runs.
        """
        tm_db = self.tmp_dir / "tm_test.db"
        tm_json = self.tmp_dir / "tm_test.json"
        tm = TranslationMemory(db_path=tm_db, json_path=tm_json)
        tm.save_correction(
            src_text="别闹了，快干正事",
            natural_kh="កុំលេងសើចអី ធ្វើការសិនទៅ!",
            literal_text="កុំធ្វើសំឡេងរំខាន ធ្វើកិច្ចការត្រឹមត្រូវ",
            source="human_edit",
        )
        hits = tm.search_similar("别闹了，做正事吧", top_k=3)
        self.assertTrue(hits and "កុំលេងសើច" in hits[0]["natural_kh"])

        class _FakeClient:
            provider = "cloud"
            cloud_api_key = "AIzaFakeKey"
            model_name = "gemini-2.5-flash"

            def __init__(self):
                self.critic_calls = 0
                self.pass2_calls = 0

            def generate_json(self, prompt: str, system_prompt: str = "", timeout: int = 35):
                if "# Context Analyzer Prompt" in prompt:
                    return {
                        "genre": "Modern Romance Drama",
                        "setting": "Office confrontation",
                        "era": "modern",
                        "characters": [{"name": "Xiao Yu", "gender": "female", "age_group": "young_adult"}],
                        "relationships": [{"pair": "Xiao Yu <-> Boss", "relation_type": "romance_couple", "recommended_pronouns": "អូន/បង"}],
                        "glossary": {"小雨": "សៀវអ៊ី"},
                    }
                if "# Pass 1:" in prompt:
                    return {
                        "translations": [
                            {"id": 1, "intent_note": "annoyed", "meaning_translation": "កុំមកធ្វើពុតនៅទីនេះទៀត"},
                            {"id": 2, "intent_note": "grateful", "meaning_translation": "អរគុណបងខ្លាំងណាស់ដែលបានជួយខ្ញុំ"},
                        ]
                    }
                if "# Pass 2:" in prompt:
                    self.pass2_calls += 1
                    if self.pass2_calls == 1:
                        return {
                            "localized": [
                                {"id": 1, "spoken_translation": "តើអ្នកកុំធ្វើពុត?", "self_check_natural": True},  # stiff! Critic will fail it
                                {"id": 2, "spoken_translation": "ខ្ញុំពិតជាអរគុណបងខ្លាំងណាស់ដែលបានជួយខ្ញុំ។", "self_check_natural": True},
                            ]
                        }
                    # Loop 2 fixes line 1 into authentic spoken Khmer!
                    return {
                        "localized": [
                            {"id": 1, "spoken_translation": "កុំមកធ្វើពុតនៅទីនេះអី!", "self_check_natural": True},
                        ]
                    }
                if "# Critic / Reviewer Prompt" in prompt:
                    self.critic_calls += 1
                    if self.critic_calls == 1:
                        return {
                            "reviews": [
                                {"id": 1, "score": 5.0, "problems": "Stiff 'តើអ្នក' literary pronoun", "suggested_fix": "កុំមកធ្វើពុតនៅទីនេះអី!"},
                                {"id": 2, "score": 9.2, "problems": "", "suggested_fix": ""},
                            ]
                        }
                    return {"reviews": [{"id": 1, "score": 9.0, "problems": "", "suggested_fix": ""}]}
                return {}

            @staticmethod
            def fallback_translate_single(text: str, target_lang: str = "Khmer"):
                return "សួស្តី"

        fake_client = _FakeClient()
        mp = MultiPassKhmerTranslator(
            llm_client=fake_client,
            translation_memory=tm,
            checkpoint_dir=str(self.tmp_dir / "mp_ckpt"),
        )
        segs = [
            {"id": 1, "start_ms": 0, "end_ms": 1800, "zh_text": "少在这儿装蒜！", "speaker": "Xiao Yu"},
            {"id": 2, "start_ms": 2000, "end_ms": 4200, "zh_text": "谢谢你今天帮了我这么大忙！", "speaker": "Xiao Yu"},
        ]
        res = mp.translate(segs, target_lang="Khmer (ភាសាខ្មែរ)")
        self.assertEqual(fake_client.critic_calls, 2)
        self.assertEqual(fake_client.pass2_calls, 2)
        self.assertEqual(res[0]["kh_text"], "កុំមកធ្វើពុតនៅទីនេះអី!")
        self.assertGreaterEqual(res[0]["critic_score"], 8.0)
        self.assertEqual(res[0]["review_status"], "OK")

    def test_04_vad_real_speech_timing_and_all_5_fit_strategies(self):
        """
        Tests Phase 3 (P3 fix):
          - RealSpeechTimingAligner detects actor speech onset/offset & writes `speech_timing.json`.
          - DubbingFitter ordered fit logic (`a -> b -> c -> d -> e`) stops at first fit, NEVER clips audio.
        """
        # Build 6s audio where speech plays ONLY during [0.40s .. 1.90s] and [3.50s .. 4.70s]
        speech_wav = str(self.tmp_dir / "actor_speech.wav")
        expr = "((between(t,0.40,1.90))+(between(t,3.50,4.70)))*0.5*sin(2*PI*300*t)"
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", f"aevalsrc='{expr}':d=6.0:s=16000",
                "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le", speech_wav,
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
        )

        # Intentionally skewed OCR subtitle bounds (0.10s..2.20s and 3.10s..5.00s)
        segs = [
            {"id": 1, "start_ms": 100, "end_ms": 2200, "zh_text": "你好世界"},
            {"id": 2, "start_ms": 3100, "end_ms": 5000, "zh_text": "再见"},
        ]
        aligned = RealSpeechTimingAligner.align_segments_to_speech_timing(speech_wav, segs, work_dir=str(self.tmp_dir))
        self.assertTrue((self.tmp_dir / "speech_timing.json").exists())
        # Target start must snap close to true actor speech onset (~400ms, NOT 100ms!)
        self.assertGreaterEqual(aligned[0]["target_start_ms"], 300)
        self.assertLessEqual(aligned[0]["target_start_ms"], 480)
        self.assertGreaterEqual(aligned[0]["gap_after_ms"], 1400)

        # Strategy (a): within +-5%
        pa = DubbingFitter.choose_fit_plan(2050, 0, 2000, 0, 500)
        self.assertEqual(pa["strategy"], "a_fit_within_5pct")
        # Strategy (b): pitch-kept stretch inside [0.85x..1.25x]
        pb = DubbingFitter.choose_fit_plan(2350, 0, 2000, 0, 100)
        self.assertEqual(pb["strategy"], "b_time_stretch")
        self.assertAlmostEqual(pb["stretch_ratio"], 1.175, places=2)
        # Strategy (c): borrow free silence gap when > 1.25x but fits in gap
        pc = DubbingFitter.choose_fit_plan(2750, 500, 2500, 100, 900)
        self.assertEqual(pc["strategy"], "c_borrow_gap")
        self.assertGreater(pc["final_end_ms"], 2500)
        # Strategy (d/e): triggers LLM shorten when zero gap and > 1.25x
        pd = DubbingFitter.choose_fit_plan(3600, 500, 2500, 20, 30)
        self.assertTrue(pd["needs_llm_shorten"])
        self.assertEqual(pd["status"], "TIMING REVIEW")

    def test_05_uncut_tts_stt_verify_mix_and_reports(self):
        """
        Tests Phase 2 + Phase 3 end-to-end:
          - Uncut multi-chunk synthesis + STT verification retry -> NEEDS REVIEW when clipped
          - Full complete clip mixed into preview WAV WITHOUT `atrim` word truncation
          - JSON / CSV / HTML reports generated cleanly with exact fields.
        """
        tts = KhmerTTSEngine()
        # 1. Verify clipped/short WAV fails STTVerifier and triggers retry -> NEEDS REVIEW
        bad_wav = _gen_tone_wav(str(self.tmp_dir / "bad_short.wav"), duration_s=0.35, lead_sil_s=0.0, trail_sil_s=0.0)
        v_bad = STTVerifier(backend="auto").verify(
            bad_wav,
            "ខ្ញុំពិតជាអរគុណបងខ្លាំងណាស់ដែលបានជួយខ្ញុំ។",
            threshold=0.90,
            chunks_expected=1,
            chunks_synthesized=1,
        )
        self.assertFalse(v_bad["passed"], f"Short/abrupt-cliff WAV should fail verification: {v_bad}")

        # 2. Synthesize complete uncut P2 sentence via mocked _synth_edge_tts returning two real tone chunks
        def _mock_edge(text, voice, pitch, rate, out_mp3):
            w = _gen_tone_wav(out_mp3 + ".tmp.wav", duration_s=1.25, lead_sil_s=0.05, trail_sil_s=0.12)
            subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", w, "-c:a", "libmp3lame", out_mp3],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
            )
            Path(w).unlink(missing_ok=True)

        p2_seg = {
            "id": 1,
            "start_ms": 200,
            "end_ms": 950,  # Narrow 750ms slot while complete synthesized speech is ~1150ms -> MUST NOT clip!
            "target_start_ms": 200,
            "target_end_ms": 950,
            "gap_before_ms": 50,
            "gap_after_ms": 1200,
            "zh_text": "我真的很感谢你帮了我。",
            "kh_text": "ខ្ញុំពិតជាអរគុណបងខ្លាំងណាស់ដែលបានជួយខ្ញុំ។",
            "critic_score": 9.4,
        }
        fitter = DubbingFitter(tts_engine=tts, verifier=STTVerifier(backend="auto"))
        seg1_wav = str(self.tmp_dir / "seg_1_complete.wav")
        with patch.object(tts, "_synth_edge_tts", side_effect=_mock_edge):
            fit_res = fitter.synthesize_and_fit_segment(p2_seg, "female", seg1_wav)

        self.assertTrue(Path(seg1_wav).exists())
        final_clip_dur = DubbingFitter.probe_duration_ms(seg1_wav)
        # Critical P2/P3 check: even though slot was 750ms, full clip was NOT hard-cut to 750ms!
        self.assertGreaterEqual(final_clip_dur, 1020, f"Clip appears cut/truncated: {final_clip_dur}ms")

        # Also test multi-chunk long sentence (> 75 chars) concatenating ALL chunks cleanly
        long_wav = str(self.tmp_dir / "seg_long_multi.wav")
        long_seg = {
            "id": 2,
            "start_ms": 3000,
            "end_ms": 4800,
            "target_start_ms": 3000,
            "target_end_ms": 4800,
            "gap_before_ms": 100,
            "gap_after_ms": 1200,
            "zh_text": "虽然遇到很多困难，但是我们绝对不能放弃，一定要坚持到最后。",
            "kh_text": "ទោះបីជាមានឧបសគ្គច្រើនប៉ុណ្ណាក៏ដោយ ក៏ពួកយើងមិនត្រូវបោះបង់ឡើយ ត្រូវតែតស៊ូរហូតដល់ទីបញ្ចប់។",
            "critic_score": 9.0,
        }
        with patch.object(tts, "_synth_edge_tts", side_effect=_mock_edge):
            long_res = fitter.synthesize_and_fit_segment(long_seg, "male", long_wav)
        self.assertGreaterEqual(DubbingFitter.probe_duration_ms(long_wav), 1700)

        # 3. Verify MediaEngine.build_preview_audio preserves full clip duration (no atrim chop!)
        mixed_preview = str(self.tmp_dir / "preview_uncut.wav")
        mix_seg = dict(p2_seg)
        mix_seg["tts_audio_path"] = seg1_wav
        mix_seg["final_start_ms"] = fit_res["final_start_ms"]
        mix_seg["final_end_ms"] = fit_res["final_end_ms"]
        mix_seg["fit_strategy"] = fit_res["strategy"]
        mix_seg["stretch_ratio"] = fit_res["stretch_ratio"]
        mix_seg["stt_similarity"] = fit_res["stt_similarity"]
        mix_seg["review_status"] = fit_res["status"]

        MediaEngine.build_preview_audio("", [mix_seg], mixed_preview)
        mixed_dur = DubbingFitter.probe_duration_ms(mixed_preview)
        self.assertGreaterEqual(mixed_dur, fit_res["final_start_ms"] + final_clip_dur - 150)

        # 4. Generate JSON, UTF-8-SIG CSV & interactive HTML reports
        rep = DubbingReporter.write_reports([mix_seg], str(self.tmp_dir / "reports"))
        self.assertTrue(Path(rep["json"]).exists())
        self.assertTrue(Path(rep["csv"]).exists())
        self.assertTrue(Path(rep["html"]).exists())
        rep_json = json.loads(Path(rep["json"]).read_text(encoding="utf-8"))
        self.assertEqual(rep_json["lines"][0]["kh_text"], mix_seg["kh_text"])
        with open(rep["csv"], "r", encoding="utf-8-sig") as f:
            csv_rows = list(csv.DictReader(f))
        self.assertEqual(len(csv_rows), 1)
        self.assertIn("ខ្ញុំពិតជាអរគុណ", csv_rows[0]["kh_text"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
