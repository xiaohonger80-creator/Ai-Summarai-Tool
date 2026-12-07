# -*- coding: utf-8 -*-
"""
core/source_locator.py
Finds a project's original source video after the user moved or renamed its folder
(e.g. `E:/Chinese MV/3-TikTok/x.mp4` -> `E:/Chinese MV/3-TikTok/2/x.mp4`), so Export / Preview /
Make Dubbing never hand FFmpeg a stale path ("Error opening input: No such file or directory").
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable, List, Optional

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".m4v", ".ts"}


def _norm_name(name: str) -> str:
    """Case-insensitive file-name key that ignores repeated / odd whitespace."""
    return re.sub(r"\s+", " ", str(name or "")).strip().casefold()


def _walk_limited(root: Path, max_depth: int, budget: List[int]) -> Iterable[Path]:
    """Yield files under root up to max_depth, stopping after `budget[0]` directories."""
    try:
        root_depth = len(root.resolve().parts)
    except Exception:
        return
    for dirpath, dirnames, filenames in os.walk(str(root)):
        budget[0] -= 1
        if budget[0] <= 0:
            return
        depth = len(Path(dirpath).resolve().parts) - root_depth
        if depth >= max_depth:
            dirnames[:] = []
        # Skip heavy / irrelevant system folders quickly
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(("$", ".")) and d.lower() not in ("system volume information", "windows", "node_modules")
        ]
        for fn in filenames:
            yield Path(dirpath) / fn


def locate_moved_video(
    original_path: str,
    extra_roots: Optional[Iterable[str]] = None,
    max_depth: int = 4,
    max_dirs: int = 4000,
) -> str:
    """
    Return a valid path for `original_path`:
      1. the original path if it still exists;
      2. a file with the same name found under the original folder, its parent, or extra roots;
      3. "" if nothing was found.
    """
    raw = str(original_path or "").strip()
    if not raw:
        return ""
    src = Path(raw)
    if src.exists() and src.is_file():
        return str(src)

    want = _norm_name(src.name)
    if not want:
        return ""

    roots: List[Path] = []
    seen = set()

    def _add_root(p: Optional[Path]):
        if not p:
            return
        try:
            if p.exists() and p.is_dir():
                key = str(p.resolve()).casefold()
                if key not in seen:
                    seen.add(key)
                    roots.append(p)
        except Exception:
            pass

    # Walk up until we reach an existing folder (handles renamed parent folders too)
    parent = src.parent
    hops = 0
    while parent and not parent.exists() and hops < 4 and parent != parent.parent:
        parent = parent.parent
        hops += 1
    _add_root(parent)
    if parent is not None and parent.parent != parent:
        _add_root(parent.parent)
    for r in (extra_roots or []):
        if r:
            _add_root(Path(r))

    budget = [max_dirs]
    for root in roots:
        for fp in _walk_limited(root, max_depth, budget):
            if fp.suffix.lower() not in VIDEO_EXTS:
                continue
            if _norm_name(fp.name) == want:
                try:
                    if fp.is_file() and fp.stat().st_size > 0:
                        return str(fp)
                except Exception:
                    continue
        if budget[0] <= 0:
            break
    return ""
