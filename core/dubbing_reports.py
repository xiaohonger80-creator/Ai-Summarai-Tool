# -*- coding: utf-8 -*-
"""
core/dubbing_reports.py
Exports:
  1. Detailed per-line Dubbing QA Reports (`dubbing_report.json` + UTF-8-SIG `dubbing_report.csv`)
  2. Interactive self-contained HTML5 Review Preview (`review_preview.html`) that lets
     a native speaker compare Original Video vs Dubbed Video/Audio clips across the timeline,
     inspect Critic Scores, STT Similarity, Fit Strategy, and spot `NEEDS REVIEW` / `TIMING REVIEW` lines.
"""

from __future__ import annotations

import csv
import html
import json
from pathlib import Path
from typing import Any, Dict, List, Optional


class DubbingReporter:
    """Generates JSON + CSV QA reports and interactive HTML preview for human review."""

    REPORT_FIELDS = [
        "id",
        "speaker",
        "start_ms",
        "end_ms",
        "target_start_ms",
        "target_end_ms",
        "final_start_ms",
        "final_end_ms",
        "zh_text",
        "kh_text",
        "critic_score",
        "critic_notes",
        "tts_text",
        "recognized_text",
        "stt_similarity",
        "retries",
        "stretch_ratio",
        "fit_strategy",
        "status",
    ]

    @classmethod
    def build_report_rows(cls, segments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for idx, s in enumerate(segments or [], start=1):
            s_ms = int(s.get("start_ms") if s.get("start_ms") is not None else round(float(s.get("start", 0.0)) * 1000))
            e_ms = int(s.get("end_ms") if s.get("end_ms") is not None else round(float(s.get("end", 0.0)) * 1000))
            ts_ms = int(s.get("target_start_ms") if s.get("target_start_ms") is not None else s_ms)
            te_ms = int(s.get("target_end_ms") if s.get("target_end_ms") is not None else e_ms)
            fs_ms = int(s.get("final_start_ms") if s.get("final_start_ms") is not None else ts_ms)
            fe_ms = int(s.get("final_end_ms") if s.get("final_end_ms") is not None else te_ms)
            kh_t = str(s.get("kh_text") or s.get("translated") or "").strip()
            st = str(s.get("review_status") or s.get("fit_status") or s.get("status") or "OK").strip()
            if st.lower() in ("voiced", "ready", "pending", "edited"):
                st = "OK"
            rows.append({
                "id": int(s.get("id") or idx),
                "speaker": str(s.get("speaker") or s.get("voice_override") or "default"),
                "start_ms": s_ms,
                "end_ms": e_ms,
                "target_start_ms": ts_ms,
                "target_end_ms": te_ms,
                "final_start_ms": fs_ms,
                "final_end_ms": fe_ms,
                "zh_text": str(s.get("zh_text") or s.get("text") or "").strip(),
                "kh_text": kh_t,
                "critic_score": float(s.get("critic_score") or 0.0),
                "critic_notes": str(s.get("critic_notes") or "").strip(),
                "tts_text": str(s.get("tts_text") or kh_t).strip(),
                "recognized_text": str(s.get("recognized_text") or "").strip(),
                "stt_similarity": float(s.get("stt_similarity") or 0.0),
                "retries": int(s.get("stt_retries") or s.get("retries") or 0),
                "stretch_ratio": float(s.get("stretch_ratio") or 1.0),
                "fit_strategy": str(s.get("fit_strategy") or "a_fit_as_is"),
                "status": st,
                "dub_audio": str(s.get("tts_audio_path") or s.get("dub_audio") or ""),
            })
        return rows

    @classmethod
    def write_reports(
        cls,
        segments: List[Dict[str, Any]],
        out_dir: str,
        original_video: str = "",
        dubbed_video: str = "",
    ) -> Dict[str, str]:
        """Writes `dubbing_report.json`, `dubbing_report.csv` (UTF-8-SIG), and `review_preview.html`."""
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        rows = cls.build_report_rows(segments)

        json_path = d / "dubbing_report.json"
        csv_path = d / "dubbing_report.csv"
        html_path = d / "review_preview.html"

        summary = {
            "total": len(rows),
            "ok": sum(1 for r in rows if r["status"] == "OK"),
            "rewritten": sum(1 for r in rows if r["status"] == "REWRITTEN"),
            "needs_review": sum(1 for r in rows if r["status"] == "NEEDS REVIEW"),
            "timing_review": sum(1 for r in rows if r["status"] == "TIMING REVIEW"),
        }
        json_path.write_text(
            json.dumps({"summary": summary, "lines": rows}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        with open(csv_path, "w", encoding="utf-8-sig", newline="") as cf:
            writer = csv.DictWriter(cf, fieldnames=cls.REPORT_FIELDS)
            writer.writeheader()
            for r in rows:
                writer.writerow({k: r.get(k, "") for k in cls.REPORT_FIELDS})

        html_path.write_text(
            cls._build_html_preview(rows, summary, original_video=original_video, dubbed_video=dubbed_video),
            encoding="utf-8",
        )

        return {
            "json": str(json_path.resolve()),
            "csv": str(csv_path.resolve()),
            "html": str(html_path.resolve()),
        }

    @staticmethod
    def _ms_fmt(ms: int) -> str:
        s = max(0, int(ms)) / 1000.0
        return f"{int(s // 60):02d}:{s % 60:05.2f}"

    @classmethod
    def _build_html_preview(
        cls,
        rows: List[Dict[str, Any]],
        summary: Dict[str, int],
        original_video: str = "",
        dubbed_video: str = "",
    ) -> str:
        def _to_file_url(p: str) -> str:
            if not p or not Path(p).exists():
                return ""
            return Path(p).resolve().as_uri()

        orig_uri = _to_file_url(original_video)
        dub_uri = _to_file_url(dubbed_video)

        row_html_parts: List[str] = []
        for r in rows:
            st = r["status"]
            cls_badge = "ok" if st == "OK" else ("rew" if st == "REWRITTEN" else ("warn" if st == "TIMING REVIEW" else "bad"))
            audio_uri = _to_file_url(r.get("dub_audio", ""))
            play_btn = (
                f'<button class="play-clip" onclick="playClip(\'{html.escape(audio_uri)}\', {r["target_start_ms"]/1000.0})">▶</button>'
                if audio_uri
                else "—"
            )
            row_html_parts.append(
                f"<tr class='row-{cls_badge}' onclick='seekVideo({r['target_start_ms']/1000.0})'>"
                f"<td>{r['id']}</td>"
                f"<td class='mono'>{cls._ms_fmt(r['target_start_ms'])} → {cls._ms_fmt(r['final_end_ms'])}</td>"
                f"<td>{html.escape(r['speaker'])}</td>"
                f"<td>{html.escape(r['zh_text'])}</td>"
                f"<td class='kh'>{html.escape(r['kh_text'])}</td>"
                f"<td>{r['critic_score']:.1f}</td>"
                f"<td>{r['stt_similarity']*100:.0f}%</td>"
                f"<td>{r['stretch_ratio']:.2f}x<br><small>{html.escape(r['fit_strategy'])}</small></td>"
                f"<td><span class='badge badge-{cls_badge}'>{html.escape(st)}</span></td>"
                f"<td>{play_btn}</td>"
                f"</tr>"
            )

        rows_joined = "\n".join(row_html_parts)
        return f"""<!DOCTYPE html>
<html lang="km">
<head>
<meta charset="utf-8" />
<title>Ai Summarai — Human Review & Timing Preview</title>
<style>
body {{ font-family: 'Noto Sans Khmer', 'Segoe UI', sans-serif; background:#0F1117; color:#E2E8F0; margin:0; padding:18px; }}
.header {{ display:flex; justify-content:space-between; align-items:center; border-bottom:1px solid #262C3A; padding-bottom:12px; margin-bottom:16px; }}
.stats span {{ margin-right:14px; font-weight:700; font-size:13px; }}
.players {{ display:grid; grid-template-columns:1fr 1fr; gap:16px; margin-bottom:16px; }}
.card {{ background:#161A23; border:1px solid #262C3A; border-radius:8px; padding:12px; }}
video {{ width:100%; max-height:320px; background:#000; border-radius:6px; }}
table {{ width:100%; border-collapse:collapse; font-size:13px; background:#161A23; }}
th, td {{ border-bottom:1px solid #232836; padding:8px 10px; text-align:left; vertical-align:top; }}
th {{ background:#1B202C; position:sticky; top:0; }}
tr:hover {{ background:#1E2534; cursor:pointer; }}
.row-bad {{ background:rgba(239,68,68,0.12); }}
.row-warn {{ background:rgba(245,158,11,0.12); }}
.badge {{ padding:3px 8px; border-radius:5px; font-size:11px; font-weight:800; white-space:nowrap; }}
.badge-ok {{ background:#064E3B; color:#34D399; }}
.badge-rew {{ background:#1E3A8A; color:#93C5FD; }}
.badge-warn {{ background:#78350F; color:#FCD34D; }}
.badge-bad {{ background:#7F1D1D; color:#FCA5A5; }}
.mono {{ font-family:Consolas, monospace; white-space:nowrap; font-size:12px; color:#93C5FD; }}
.kh {{ font-size:14px; color:#F8FAFC; }}
.play-clip {{ background:#2563EB; color:#FFF; border:none; border-radius:4px; padding:4px 9px; cursor:pointer; }}
</style>
</head>
<body>
<div class="header">
  <div>
    <h2 style="margin:0;">🎬 Ai Summarai — Dubbing QA &amp; Review Preview</h2>
    <div class="stats" style="margin-top:6px;">
      <span>Total: {summary['total']}</span>
      <span style="color:#34D399;">OK: {summary['ok']}</span>
      <span style="color:#93C5FD;">Rewritten: {summary['rewritten']}</span>
      <span style="color:#FCD34D;">Timing Review: {summary['timing_review']}</span>
      <span style="color:#FCA5A5;">Needs Review: {summary['needs_review']}</span>
    </div>
  </div>
  <div><button class="play-clip" onclick="syncPlayBoth()">▶ Play Original + Dub Together</button></div>
</div>
<div class="players">
  <div class="card"><strong>Original Movie Audio/Video</strong><br/><video id="vidOrig" controls src="{html.escape(orig_uri)}"></video></div>
  <div class="card"><strong>Khmer Dubbed Output</strong><br/><video id="vidDub" controls src="{html.escape(dub_uri)}"></video></div>
</div>
<audio id="clipAudio"></audio>
<table>
<thead><tr><th>#</th><th>Slot (Start → Final)</th><th>Speaker</th><th>Original ZH</th><th>Spoken KH</th><th>Critic</th><th>STT</th><th>Fit</th><th>Status</th><th>Clip</th></tr></thead>
<tbody>{rows_joined}</tbody>
</table>
<script>
function seekVideo(sec) {{
  ['vidOrig','vidDub'].forEach(id => {{
    var v = document.getElementById(id);
    if (v && v.src) {{ v.currentTime = sec; }}
  }});
}}
function playClip(uri, sec) {{
  event.stopPropagation();
  seekVideo(sec);
  var a = document.getElementById('clipAudio');
  a.src = uri;
  a.play();
}}
function syncPlayBoth() {{
  var vo = document.getElementById('vidOrig');
  var vd = document.getElementById('vidDub');
  if (vo && vo.src) {{ vo.muted = true; vo.play(); }}
  if (vd && vd.src) {{ vd.currentTime = vo ? vo.currentTime : 0; vd.play(); }}
}}
</script>
</body>
</html>"""
