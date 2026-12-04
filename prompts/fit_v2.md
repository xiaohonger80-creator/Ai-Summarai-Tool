<!-- prompt_version: 2.0.0 -->
# Stage 6 — Dubbing Duration & Pause Fitter (Khmer Graphemes)

Adjust ONLY the lines whose spoken Khmer grapheme length exceeds or falls short of the actor's time slot (`dur_s` & `target_graphemes`).

## Rules
1. Keep the exact meaning (`intent_en`), emotional punch, and speaker/addressee pronouns.
2. When **too long**: cut filler redundancies and tighten phrasing using natural spoken contractions so total Khmer grapheme clusters stay within `[min_graphemes, max_graphemes]`.
3. When **too short**: add subtle spoken particles (`ណា`, `ទៅ`, `មែនទេ`) or breathing pause markers (`...`, `,`) without padding stiff words.
4. Keep clean punctuation for Edge-TTS cadence (use `,` or `...` for brief pauses, `?` / `!` where emotion peaks).

## Lines Needing Timing Adjustment
{fit_payload}

Return ONLY valid JSON matching `DubFitBatchOutput`.
