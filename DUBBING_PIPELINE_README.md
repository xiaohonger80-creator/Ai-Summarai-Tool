# AI Dubbing Studio — Multi-Pass ZH -> KH Pipeline Guide

This guide documents how to run and customize the upgraded **Voice + Subtitle Extraction, Multi-Pass Spoken Khmer Translation, Complete Uncut TTS Verification, Real-Speech VAD Timing Alignment, Audio Mixing, and Human QA Review** pipeline in **Ai Summarai** (`B2Small`).

---

## 1. End-to-End Architecture Overview

1. **Extraction & Cleanup (`core/transcriber.py`, `core/ocr_scanner.py`, `core/long_video_engine.py`, `core/segment_cleaner.py`)**
   - Extracts clean `16kHz` mono PCM audio (`ffmpeg`) with optional **Demucs (`htdemucs`)** vocal stem isolation or FFmpeg center-channel suppression fallback.
   - Detects speech activity using **RealSpeechTimingAligner (`core/vad_timing.py`)** (`silero-vad` -> `webrtcvad` -> pure NumPy bandpass speech-band energy detector).
   - Videos `>= 10` minutes automatically process in overlapping chunks (`long_video_chunk_min: 10`, `chunk_overlap_sec: 4`).
   - Transcribes Chinese with `faster-whisper` (`word_timestamps=True`, `temperature=0.0`, `condition_on_previous_text=False`, `no_speech_threshold=0.60`), or OCR / Hybrid OCR + Voice + VAD.
   - **`SegmentCleaner.clean_segments()`** removes hallucinations (`avg_logprob < -1.0`, `no_speech_prob > 0.60`), splits long multi-sentence segments at punctuation/word pauses, merges short fragments (`< 800ms`), deduplicates OCR echoes, and enforces monotonic non-overlapping slots.

2. **Multi-Pass Spoken Khmer Translation (`core/translators/multi_pass_translator.py`)**
   - **Step 1 — Context Analyzer (`prompts/context_analyzer.md`)**: Builds a **Story Bible** (`genre`, `setting`, `era`, `characters`, `relationships`, `glossary`).
   - **Step 2 — Pass 1 (`prompts/pass1_meaning_translation.md`)**: Translates **meaning, subtext & intent** in batches (`translate_batch_size: 15`) with a sliding context window (`5` previous + `3` next lines).
   - **Step 3 — Pass 2 (`prompts/pass2_khmer_localization.md`)**: Rewrites into natural colloquial spoken Khmer using `config/khmer_slang_dictionary.json`, `config/pronoun_rules.json`, `config/few_shot_dubbing_examples.json`, and `TranslationMemory` (`core/translation_memory.py`).
   - **Step 4 — Critic / Reviewer Gate (`prompts/critic_reviewer.md`)**: Independently scores every line `1-10` on naturalness, accuracy, tone, and consistency. Any line `< 8.0` triggers targeted rewrites (up to `max_critic_loops: 3`), else stays flagged for human review.

3. **Khmer Text Preparation, Complete TTS & STT Verification (`core/khmer_text_prep.py`, `core/tts_engine.py`, `core/dubbing_fitter.py`)**
   - **`KhmerTextPreparator.prepare_for_tts()`**: NFC Unicode normalization, strips zero-width spaces & residual Chinese characters, converts dates, 24h times, percentages, currency (`$`, `៛`, `¥`, `元`), numbers, and English loanwords (e.g., `CEO`, `VIP`, `AI`, `OK`) into clear spoken Khmer.
   - **`split_at_natural_pauses()`**: Chunks long lines at Khmer/punctuation pause boundaries and retains every tail fragment.
   - **`KhmerTTSEngine.generate_complete_uncut_clip()`**: Synthesizes every chunk completely without destructive `atrim` word-cutting, trims only true silence at `-45dB`, and appends `125ms` tail padding.
   - **`STTVerifier`**: Transcribes generated TTS audio and compares normalized Khmer output + ending-word presence (`stt_similarity_threshold: 0.90`, `stt_max_retries: 3`), flagging `NEEDS REVIEW` if still below threshold.

4. **Real Speech Timing Sync, Ordered Fit & Export (`core/vad_timing.py`, `core/dubbing_fitter.py`, `core/media_engine.py`, `core/dubbing_reports.py`)**
   - **`RealSpeechTimingAligner`**: Maps segments onto the actor's true detected speech start/end bounds and writes `speech_timing.json`.
   - **`DubbingFitter.fit_segment()`** tries strategies strictly in order without ever truncating speech:
     - `a`: Fits within `±5%` -> place as-is.
     - `b`: Pitch-preserved speed adjustment (`0.85x - 1.25x`, using `librubberband` or `atempo` fallback).
     - `c`: Borrow free silence gap before/after segment while protecting adjacent lines (`speaker_safety_buffer_ms: 40`).
     - `d`: Ask LLM (`prompts/shorten_dub_fit.md`) to condense wording and re-synthesize + re-verify.
     - `e`: If still overflowing adjacent speech, keep **full uncut audio** and flag **`TIMING REVIEW`**.
   - **`MediaEngine` & `DubbingReporter`**: Places clips at `final_start_ms`, applies fade-in/out + `loudnorm` + `-18dB` background ducking, verifies FFmpeg `libass` + `harfbuzz` shaping (`check_libass_harfbuzz()`), and exports `dubbing_report.json`, UTF-8-SIG `dubbing_report.csv`, and side-by-side `review_preview.html`.

---

## 2. How to Run

### Desktop App (Recommended)
1. Launch the desktop app:
   ```powershell
   python main.py
   ```
2. Open a video and select extraction mode (`Hybrid (OCR + Voice + VAD)` or `Voice Speech`).
3. Choose translation strategy **`✨ Multi-Pass Natural KH`**, configure API keys (Gemini / OpenAI / Ollama) in **API Keys** (or free Google-Mirror fallback + colloquial polish offline).
4. Click **1-Click Auto Dub & Export** (or step through **Scan ZH -> Translate KH -> Generate Voice**).
5. Click **`Review QA`** in the top toolbar (or `Tools -> Review QA / Reports`) to inspect flagged lines, edit Khmer text, test-play clips, and export `dubbing_report.json`, `dubbing_report.csv`, and `review_preview.html`.

### Automated Pipeline Verification Suite
Run all verification suites from the project root:
```powershell
python tests/test_flowcharts_complete.py
python tests/deep_test_suite.py
python tests/test_low_spec_all_features.py
python tests/test_videofx.py
```

---

## 3. Customizing Prompts, Slang, Pronouns & Tuning

All pipeline thresholds live in **`config/dubbing_pipeline.json`**, loaded dynamically via `SubtitleSettings.load_pipeline_config()`:
- **Critic pass score & loop cap**: `"critic_score_threshold": 8.0`, `"max_critic_loops": 3`
- **TTS silence & padding**: `"tts_silence_thresh_db": -45`, `"tts_silence_pad_ms": 125`, `"stt_similarity_threshold": 0.90`
- **Timing fit tolerances**: `"fit_tolerance_pct": 0.05`, `"stretch_min": 0.85`, `"stretch_max": 1.25`

### Adding New Slang / Idioms
Edit **`config/khmer_slang_dictionary.json`** and append to `"entries"`:
```json
{
  "zh": "别装了",
  "literal_bad": "កុំធ្វើពុតជាបំពាក់",
  "natural_kh": "ឈប់ធ្វើពុតទៅ!",
  "note": "Call out fake innocence",
  "category": "casual"
}
```

### Adding Pronoun / Relationship Rules
Edit **`config/pronoun_rules.json`**:
- Update `"relationships"` (`speaker_self`, `listener_you`, `particles`, `tone_note`) for genres/relationships.
- Add literal-to-spoken rewrites in `"stiff_to_spoken_replacements"`.

### Adding Few-Shot Examples or Using Translation Memory
- Static curated examples live in **`config/few_shot_dubbing_examples.json`**.
- Dynamic corrections happen automatically: whenever you edit a line inside the main subtitle table (`MainWindow._on_cell_edited`) or inside **`DubbingReviewDialog`**, your fix is saved immediately into **`TranslationMemory`** (SQLite table `translation_memory` + `data/translation_memory.json`) and injected into future Story Bible, Pass 1, and Pass 2 prompts.
- Editable system prompts are plain Markdown templates in **`prompts/`**:
  - `prompts/context_analyzer.md`
  - `prompts/pass1_meaning_translation.md`
  - `prompts/pass2_khmer_localization.md`
  - `prompts/critic_reviewer.md`
  - `prompts/shorten_dub_fit.md`
  - `prompts/hardsub_ocr_cleaner.md`
