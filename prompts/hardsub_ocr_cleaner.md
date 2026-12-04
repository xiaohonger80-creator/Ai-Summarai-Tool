# OCR / ASR Segment Clean & Merge Prompt

Clean noisy OCR or ASR subtitle errors, merge split lines belonging to a single complete sentence, preserve accurate start/end timestamps, and assign speaker/voice labels (`female`, `male`, `inner_thought`, `phone_call`, or `SPEAKER_XX`).

Input Segments JSON:
{segments_json}

Return ONLY valid JSON:
```json
{
  "cleaned_segments": [
    {
      "id": 1,
      "start_ms": 500,
      "end_ms": 2800,
      "zh_text": "Cleaned complete sentence",
      "speaker": "SPEAKER_01"
    }
  ]
}
```
