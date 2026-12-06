# PROMPT FOR GEMINI: Make my Dubbing Tool about 5x faster on mid and low-end PCs

Copy everything below the line into Gemini (Gemini CLI or Gemini Code Assist), inside my Dubbing Tool project. Attach the image "Dubbing fast flowchart.png".

---

You are a senior Python performance engineer. Make my existing **video dubbing tool** (video → speech-to-text → translate to Khmer → Khmer voice → mix → render) about **5 times faster from start to finish**, and make it run well on **mid-range and low-end Windows PCs** without filling the CPU to 100%. Follow the attached flowchart.

## 0. How to work
1. Read the whole project first. Report in simple words: each step of the pipeline, which library and model each step uses, and how files move between steps.
2. **Measure before changing anything.** Build `tools/benchmark.py` that runs the full pipeline on the same 5-minute test video and records: time per step, total time, peak RAM, average CPU %, GPU use. Save results to `benchmark/before.json`. Show me the table.
3. Tell me which steps take the most time. Fix the slowest step first.
4. Show your plan and wait for my OK. Then work in the stages in section 8, and run the benchmark after each stage.
5. "5x" is a target, not a promise. Report the real number. Never fake or estimate speed results. If a stage makes quality worse, say so.
6. Use only functions that really exist. Read the current documentation of every library before using it. If unsure, say so.
7. Do not change parts that already work unless the benchmark shows they are slow.

## 1. Rules that cannot be changed
- Never change or overwrite my original video. Results are new files.
- Keep API keys in a local settings file that I fill in myself. Never log or commit them.
- Every speed setting has an off switch, so I can go back to the old way.
- Khmer text and Khmer file names must work (UTF-8 everywhere).
- The screen must never freeze. All heavy work runs in background workers with progress and Cancel.

## 2. Hardware check and speed profiles
At start, detect: CPU cores, RAM, GPU (NVIDIA / AMD / Intel), VRAM, NPU, Windows version. Pick a profile automatically, and let me change it:

| Profile | Typical PC | Speech-to-text | Translate | Khmer voice | Music separation |
|---|---|---|---|---|---|
| Low | 8 GB RAM, no GPU | faster-whisper `base` or `small`, int8, CPU | Cloud API | Cloud TTS | Off |
| Medium | 16 GB RAM, Intel or AMD integrated GPU | `small` or `large-v3-turbo` int8, try OpenVINO | Cloud API, or small local model (~3B, 4-bit) | Cloud TTS | Light model, optional |
| Good | NVIDIA GPU 6 GB+ | `large-v3-turbo` float16 on GPU | Cloud or local | Cloud or local | On |

Notes:
- Check the current faster-whisper and model list before coding. Names change.
- Speech-to-text quality for Khmer is weaker in small models. Add a test: run 3 model sizes on my test video and show me word errors side by side, so I choose the smallest that is good enough.
- For Chinese source videos, also test FunASR SenseVoiceSmall. It may be much faster. Measure it.
- GPU and NPU on Windows: use ONNX Runtime execution providers where a model is ONNX. DirectML is now "legacy" in Windows ML; prefer the vendor providers (OpenVINO for Intel, etc.) where available, and fall back to CPU. Check the current Windows ML / ONNX Runtime docs.
- Cloud steps use almost no local CPU, so they are the fastest choice for low-end PCs. Show a note that the cloud needs internet and sends audio or text to that service.

## 3. Speed techniques (apply in this order, measure each)
1. **Audio only**: extract audio once with FFmpeg as 16 kHz mono WAV. Never decode the video again for speech steps.
2. **Skip silence**: use Silero VAD (or faster-whisper's `vad_filter`) so the model only hears speech.
3. **Lighter model + int8** quantization on CPU (`compute_type="int8"`). Use `beam_size=1` in fast mode, 5 in quality mode.
4. **Batch translation**: send 10–20 lines per request, as JSON with `id`, `start`, `end`, `text`. Match results back by `id` so timing never shifts. Retry only failed batches.
5. **Pipeline in parallel**: while speech-to-text works on part 2, translation works on part 1, and TTS works on lines already translated. Use a producer-consumer queue. Limit parallel cloud calls (e.g. 4) and respect rate limits.
6. **Cache**: hash of (audio part + settings) → saved result. Never redo a step that is finished. **Resume** after a crash or Cancel.
7. **One heavy model in memory at a time**. Free it before the next (`del`, `gc.collect()`, and `torch.cuda.empty_cache()` if torch is used).
8. **Do not fill the CPU**: set thread counts (`cpu_threads`, `OMP_NUM_THREADS`) to about cores − 1, set the process to below-normal priority, so the PC stays usable.
9. **Fit timing**: change Khmer voice speed with FFmpeg `atempo` (only within a safe range, e.g. 0.9–1.3). Flag lines that still do not fit, for me to shorten. Do not cut words silently.
10. **Mix**: ducking with FFmpeg `sidechaincompress`. Music separation is optional and off on Low.
11. **Render fast**: if the picture is not changed, **copy the video stream** (`-c:v copy`) and only replace the audio. If burned-in subtitles are needed, use the GPU encoder (`h264_nvenc`, `h264_qsv` or `h264_amf`) when present, else `libx264 -preset veryfast`. Test each encoder at start; fall back if it fails.
12. **Fast preview**: let me hear one sentence or 30 seconds before running the full video.

## 4. Settings screen
- Profile drop-down: Auto / Low / Medium / Good / Custom.
- Mode: Fast / Balanced / Best quality.
- Max CPU use slider (25–90%).
- Show for each step: model, device (CPU, GPU, NPU, Cloud), and last measured time.
- English / Khmer switch and the tool's existing themes.

## 5. Progress screen
- One bar per step, plus total, time left, and a speed number ("x times real-time").
- Pause, Cancel, Resume.
- Log of errors in plain words.

## 6. Quality checks (speed must not break these)
- Subtitle and voice timing match the original lines.
- Khmer text displays correctly (check one exported frame).
- No missing lines: count lines before and after each step.
- Compare the final video with the old pipeline's result for the same test video.

## 7. Model downloads
- Download models only when first needed, show size and progress, keep them in the app data folder.
- Show each model's licence in an "About models" screen. Warn when a licence does not allow commercial use.

## 8. Build stages (run the benchmark after each, stop and show me)
1. Benchmark tool + hardware check + profiles.
2. Audio-only extraction, VAD, light ASR model with int8.
3. Batch translation and cache/resume.
4. Parallel pipeline (ASR → translate → TTS).
5. Fast render (stream copy, GPU encoder).
6. Settings and progress screens.
7. Final benchmark on a Low, Medium and Good profile if possible. Report the table "before vs after" for each step.

## 9. Report at the end
- Table: step, time before, time after, x faster, RAM, CPU %.
- Which PCs / profiles were really tested, and which were not.
- Any quality loss you saw, and which setting caused it.
