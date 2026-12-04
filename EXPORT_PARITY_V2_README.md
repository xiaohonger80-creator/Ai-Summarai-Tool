# Export & Preview Parity Engine (v2)

Replaces separate Qt preview / FFmpeg export geometry with one serializable **`RenderSpec`** JSON contract so **what you see and hear in Preview is what gets exported**, while protecting low-spec Windows laptops (`fast_lowend`).

## How Preview & Export Stay Identical

1. **Single Source of Truth (`RenderSpec`):** [core/export_v2/render_spec.py](file:///e:/Antigravity/Projests/B2Small/core/export_v2/render_spec.py) stores all video dimensions, crops, `bicubic` scaling, BT.709 color tags, subtitle styles (`font_size_pct`, `margin_v_pct`, `outline_pct`), masks, and audio gains in **relative percentages (`%`)**.
2. **One Subtitle Renderer (`ASS + libass + HarfBuzz`):** [core/export_v2/ass_builder.py](file:///e:/Antigravity/Projests/B2Small/core/export_v2/ass_builder.py) compiles `RenderSpec` into `.ass` with `PlayResX/PlayResY`, `ScaledBorderAndShadow: yes`, Khmer cluster wrapping, and `:fontsdir=assets/fonts`. Both **🎯 Exact Frame** Preview and Final Export run through FFmpeg's `ass` filter.
3. **One Audio Mix Graph:** [core/export_v2/audio_graph.py](file:///e:/Antigravity/Projests/B2Small/core/export_v2/audio_graph.py) builds one sample-accurate `filter_complex` (`48000 Hz`, stereo, `adelay`, chained `atempo`, `sidechaincompress` ducking, `amix=normalize=0`, single-pass `loudnorm`) used by both `render_preview_audio_mix` and final export.

## Bundling & Adding Khmer Fonts

- Place `.ttf` / `.otf` font files inside [assets/fonts](file:///e:/Antigravity/Projests/B2Small/assets/fonts) (ships with `NotoSansKhmer-Regular.ttf` and `KhmerOSBattambang-Regular.ttf`).
- Any font added there is automatically exposed to `libass` via `:fontsdir=` without requiring system-wide font installation.

## Profiles for Weak PCs (`config.yaml`)

Edit the `export:` section of [config.yaml](file:///e:/Antigravity/Projests/B2Small/config.yaml):
- `export.profile: auto` uses `psutil` CPU cores + RAM to choose automatically:
  - **`fast_lowend`** (`<= 4` cores or `<= 8 GB` RAM): caps height at `720p`, uses `libx264 -preset veryfast` (or detected working GPU encoder), `crf 24`, `-threads = cpu_count // 2`, `-filter_threads 1`, `-filter_complex_threads 1`, Windows `BELOW_NORMAL` priority, `128k` AAC.
  - **`balanced`**: caps at `1080p`, `faster`, `crf 22`.
  - **`quality`**: source resolution, `medium`, `crf 19`.
- Set `export.cool_mode: true` with `export.chunk_seconds: 180` to render long videos in keyframe-aligned chunks with inter-chunk cooldown pauses and automatic crash recovery (`chunk_state.json`).

## Debugging Mismatches & A/B Comparison

- Set `export.engine: "legacy"` vs `"v2"` in [config.yaml](file:///e:/Antigravity/Projests/B2Small/config.yaml) (or choose directly inside the Export Studio dropdown).
- Click **🎯 Exact** under the preview player to render the current timestamp directly with `ffmpeg + libass + HarfBuzz`.
- Leave **Auto Verify Parity (`SSIM >= 0.98`)** enabled in Export Studio (or call `verify_parity(spec, exported_mp4)`) to inspect `ffprobe` format, `SSIM`, `PSNR`, and duration delta in the **Export & Parity Verification Report**.

## Running Tests & Benchmark

```powershell
python tests/test_export_v2.py
python tests/test_export_v2.py --ab-bench
```
