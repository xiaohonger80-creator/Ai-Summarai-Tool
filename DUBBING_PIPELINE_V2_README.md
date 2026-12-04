# Spoken Khmer Dubbing Translation Pipeline (v2)

Upgrades the Chinese & English -> Natural Spoken Khmer translation pipeline (`translation.engine: v2`) while preserving the `legacy` path for side-by-side A/B comparison.

## Architecture (Stages 0 – 8)

0. **Clean & Merge** ([clean_merge.py](file:///e:/Antigravity/Projests/B2Small/core/translators/clean_merge.py)) — Code-only ZH/EN language auto-detection, OCR/ASR cleanup, incomplete fragment merging, no LLM call.
1. **Whole-Script Story Bible** ([story_bible.py](file:///e:/Antigravity/Projests/B2Small/core/translators/story_bible.py)) — Single structured call reading the full script to lock character roles, bidirectional pronouns (`a_to_b`, `b_to_a`), honorifics (`哥/姐/师父/Mr./Sir`), and glossary terms (`story_bible_v2.json`). Editable in the PySide6 UI via **📖 Story Bible**.
2. **Understand Intent + TM** ([understand.py](file:///e:/Antigravity/Projests/B2Small/core/translators/understand.py)) — Converts ZH idioms (`成语`, `啊/吧/啦`, internet slang) and EN idioms (phrasal verbs, sarcasm, hyperbolic anger) into plain English `intent_en` using `prev 5 / next 3` sliding context and Translation Memory hits.
3. **Spoken Khmer Rewrite** ([rewrite.py](file:///e:/Antigravity/Projests/B2Small/core/translators/rewrite.py)) — Higher creativity (`temperature_rewrite: 0.65`), using `pronoun_rules.json`, bilingual `khmer_slang_dictionary.json`, and curated examples in [prompts/fewshot_km.md](file:///e:/Antigravity/Projests/B2Small/prompts/fewshot_km.md).
4. **Code Auto-Checks (Pre-Critic)** ([auto_checks.py](file:///e:/Antigravity/Projests/B2Small/core/translators/auto_checks.py)) — Zero-LLM validator catching empty lines, leftover CJK/Latin words, Thai/Lao lookalikes, broken Khmer Unicode clusters (`\u17d2`, `\u25cc`, ZWSP), formal textbook words (`តើ`, `យ៉ាងដូចម្តេច`, `ដូច្នេះ`), neighbor duplicates, and Khmer grapheme length bounds (`\X`).
5. **Flagged-Only Critic** ([critic.py](file:///e:/Antigravity/Projests/B2Small/core/translators/critic.py)) — Sends **only Stage-4-flagged lines** to `model_critic` (`max_loops: 2` back to Stage 3).
6. **Dubbing Fit (Grapheme CPS)** ([dub_fit.py](file:///e:/Antigravity/Projests/B2Small/core/translators/dub_fit.py)) — Measures true Khmer grapheme clusters/sec against calibrated Edge-TTS voice speeds (`config.yaml` -> `dubbing.voices`), adds pause (`...`) / emphasis markers, and calls `model_fit` only for out-of-tolerance lines.
7. **PySide6 Review + TM Learning** ([review_dialog.py](file:///e:/Antigravity/Projests/B2Small/ui/dialogs/review_dialog.py), [main_window.py](file:///e:/Antigravity/Projests/B2Small/ui/main_window.py)) — Runs asynchronously inside `QThread` workers with Cancel/Resume and Khmer UI fonts (`Kantumruy Pro`, `Noto Sans Khmer`). Any native Khmer edit automatically saves into [TranslationMemory](file:///e:/Antigravity/Projests/B2Small/core/translation_memory.py) for future runs.
8. **Export** — Generates `.km.srt` + full metadata `.km.json` (`intent_en`, `speaker`, `addressee`, `graphemes`, `cps`, `score`, `flags`).

## Switching `legacy | v2`

In [config.yaml](file:///e:/Antigravity/Projests/B2Small/config.yaml):
```yaml
translation:
  engine: "v2"   # change to "legacy" to compare old multi-pass output
```
You can also switch live inside the desktop toolbar (`✨ Spoken Khmer v2` vs `🧪 Legacy Multi-Pass (A/B Compare)`).

## Prompt Maintenance & Native Khmer Review

- Prompt templates live in `prompts/*.md` with `<!-- prompt_version: X.Y.Z -->` headers. Increment `prompt_version` whenever you refine a prompt so the disk cache automatically invalidates stale generations.
- [prompts/fewshot_km.md](file:///e:/Antigravity/Projests/B2Small/prompts/fewshot_km.md) includes 17 starter ZH & EN spoken Khmer pairs — have a native Khmer speaker review and expand these with real examples from your drama genres; every edit made during **Review QA** also compounds quality automatically via SQLite `TranslationMemory`.

## Running Tests & 10-Line Demo

```powershell
python tests/test_translation_v2.py
python tests/test_translation_v2.py --demo
```
