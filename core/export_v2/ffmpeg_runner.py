# -*- coding: utf-8 -*-
"""
core/export_v2/ffmpeg_runner.py
Crash-safe FFmpeg subprocess runner with:
  - Structured `-progress pipe:1` parser (percent, fps, speed, ETA seconds)
  - Windows `BELOW_NORMAL_PRIORITY_CLASS` (or POSIX `nice(10)`) so UI stays responsive
  - Instant process-tree cancellation (`taskkill /F /T` on Windows)
  - Sanitized command & stderr tail logging + hardware->CPU retry support
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000 if os.name == "nt" else 0


def sanitize_log_text(text: str) -> str:
    """Redact user home folder name from logs so diagnostic output carries no private paths."""
    if not text:
        return ""
    home = str(Path.home())
    t = str(text)
    if home and len(home) > 3:
        t = t.replace(home, "<HOME>").replace(home.replace("\\", "/"), "<HOME>")
    return t


def parse_ffmpeg_progress_line(
    line: str,
    state: Dict[str, Any],
    total_duration_ms: int,
) -> Optional[Dict[str, Any]]:
    """
    Parse one key=value line emitted by `-progress pipe:1`.
    Updates `state` in place and returns a snapshot dict when `progress=continue|end`.
    """
    ln = str(line or "").strip()
    if "=" not in ln:
        return None
    k, v = ln.split("=", 1)
    k = k.strip()
    v = v.strip()

    if k in ("out_time_us", "out_time_ms"):
        try:
            raw_val = int(v)
            # Notice FFmpeg prints `out_time_us` in microseconds, and older/some builds alias `out_time_ms` as us too
            cur_ms = int(round(raw_val / 1000.0)) if k == "out_time_us" or raw_val > total_duration_ms * 50 else raw_val
            state["cur_ms"] = max(0, cur_ms)
        except Exception:
            pass
    elif k == "out_time":
        m = re.match(r"(\d+):(\d+):(\d+(?:\.\d+)?)", v)
        if m:
            state["cur_ms"] = int(round((int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) * 1000.0))
    elif k == "fps":
        try:
            state["fps"] = float(v)
        except Exception:
            pass
    elif k == "speed":
        m = re.match(r"([\d.]+)x", v)
        if m:
            try:
                state["speed"] = float(m.group(1))
            except Exception:
                pass
    elif k == "progress":
        tot = max(1, int(total_duration_ms or 1))
        cur_ms = int(state.get("cur_ms", 0))
        ratio = 1.0 if v == "end" else max(0.0, min(0.999, float(cur_ms) / float(tot)))
        spd = max(0.01, float(state.get("speed") or 0.0))
        rem_ms = max(0.0, float(tot - cur_ms))
        eta_sec = (rem_ms / 1000.0) / spd if state.get("speed") else None
        return {
            "ratio": ratio,
            "percent": int(round(ratio * 100.0)),
            "cur_ms": cur_ms,
            "total_ms": tot,
            "fps": float(state.get("fps") or 0.0),
            "speed": float(state.get("speed") or 0.0),
            "eta_sec": round(eta_sec, 1) if eta_sec is not None else None,
            "done": (v == "end"),
        }
    return None


def kill_process_tree(proc: Optional[subprocess.Popen]) -> None:
    """Terminate a process AND all its child processes cleanly on Windows/POSIX."""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        return

    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                creationflags=CREATE_NO_WINDOW,
            )
            return
        except Exception:
            pass
    try:
        proc.terminate()
        proc.wait(timeout=1.5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_ffmpeg_with_progress(
    cmd: List[str],
    *,
    total_duration_ms: int = 0,
    low_priority: bool = True,
    cancel_event: Any = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    timeout_sec: Optional[float] = None,
) -> Tuple[int, str, float]:
    """
    Execute an FFmpeg command containing `-progress pipe:1`, streaming progress telemetry
    from stdout while draining stderr tail safely in a daemon thread.
    Returns `(returncode, stderr_tail, elapsed_sec)`.
    """
    cflags = (CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS) if (low_priority and os.name == "nt") else CREATE_NO_WINDOW
    preexec = None
    if low_priority and os.name != "nt":
        def _set_nice():
            try:
                os.nice(10)
            except Exception:
                pass
        preexec = _set_nice

    t0 = time.monotonic()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=cflags,
        preexec_fn=preexec,
        text=True,
        encoding="utf-8",
        errors="ignore",
        bufsize=1,
    )

    err_tail: deque[str] = deque(maxlen=40)

    def _drain_stderr() -> None:
        try:
            if proc.stderr:
                for raw in proc.stderr:
                    s = raw.strip()
                    if s:
                        err_tail.append(s)
        except Exception:
            pass

    err_thread = threading.Thread(target=_drain_stderr, daemon=True)
    err_thread.start()

    state: Dict[str, Any] = {"cur_ms": 0, "fps": 0.0, "speed": 0.0}

    def _drain_stdout() -> None:
        try:
            if proc.stdout:
                for raw in proc.stdout:
                    snap = parse_ffmpeg_progress_line(raw, state, total_duration_ms)
                    if snap and progress_cb:
                        progress_cb(snap)
        except Exception:
            pass

    out_thread = threading.Thread(target=_drain_stdout, daemon=True)
    out_thread.start()

    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                kill_process_tree(proc)
                raise InterruptedError("⏹ Export cancelled by user / ការ Export ត្រូវបានបញ្ឈប់។")
            if timeout_sec and (time.monotonic() - t0) > timeout_sec:
                kill_process_tree(proc)
                raise TimeoutError(f"FFmpeg timed out after {int(timeout_sec)}s.")
            time.sleep(0.06)
        rc = proc.wait()
    finally:
        out_thread.join(timeout=1.5)
        err_thread.join(timeout=1.5)
        for pipe in (proc.stdout, proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except Exception:
                pass

    elapsed = round(time.monotonic() - t0, 3)
    tail_str = sanitize_log_text("\n".join(err_tail))
    return rc, tail_str, elapsed
