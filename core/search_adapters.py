# -*- coding: utf-8 -*-
"""
core/search_adapters.py
Official API-only search adapters for approved sources:
  - Blender Video PeerTube REST API (/api/v1/search/videos)
  - Internet Archive Advanced Search API (archive.org/advancedsearch.php)
  - Wikimedia Commons MediaWiki API (commons.wikimedia.org/w/api.php)
  - YouTube Data API v3 (type=video&videoLicense=creativeCommon, user API key)
  - Official View-Only Streaming Directory from config/sources.json (no scraping, no download)
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
import requests

from core.rights_checker import (
    LICENCE_POLICIES,
    SourcesRepository,
    normalize_licence,
)

USER_AGENT = "AiSummaraiStudio/1.0 (+https://github.com/xiaohonger80-creator/Ai-Summarai-Tool)"

CATEGORY_HINTS: Dict[str, str] = {
    "Drama": "drama OR short film",
    "Anime": "anime OR animation",
    "3D Movie": "3d animation OR cgi short",
    "AI Drama": "ai short film OR generative film",
}


def _strip_html(raw: str) -> str:
    txt = html.unescape(raw or "")
    return re.sub(r"<[^>]+>", " ", txt).strip()


def _parse_iso_duration(iso_dur: str) -> int:
    m = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", (iso_dur or "").strip())
    if not m:
        return 0
    h, mins, s = m.groups()
    return int(h or 0) * 3600 + int(mins or 0) * 60 + int(s or 0)


def _parse_runtime_str(raw: Any) -> int:
    if isinstance(raw, (int, float)):
        return int(raw)
    s = str(raw or "").strip()
    if not s:
        return 0
    parts = s.split(":")
    try:
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(float(parts[2]))
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(float(parts[1]))
        return int(float(s))
    except Exception:
        return 0


def _sanitize_error(err: Exception) -> str:
    return re.sub(r"key=[^&\s\"']+", "key=***", str(err))


@dataclass
class SearchResult:
    title: str
    url: str
    source_name: str
    source_domain: str
    owner: str
    duration_sec: int
    thumbnail_url: str
    licence_code: str
    licence_label: str
    category: str
    mode: str  # "download" | "view_only"
    description: str = ""
    raw_licence: str = ""

    def formatted_duration(self) -> str:
        if self.duration_sec <= 0:
            return "--:--"
        h, rem = divmod(self.duration_sec, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def matches_licence_filter(licence_code: str, lic_filter: str) -> bool:
    f = (lic_filter or "all").strip().lower()
    if f in ("", "all"):
        return True
    if f == "pd_cc0":
        return licence_code in ("public_domain", "cc0", "own")
    if f == "cc_by_sa":
        return licence_code in ("public_domain", "cc0", "own", "cc_by", "cc_by_sa")
    if f == "nc_allowed":
        return licence_code in (
            "public_domain", "cc0", "own", "cc_by", "cc_by_sa", "cc_by_nc", "cc_by_nc_sa"
        )
    return licence_code == f


class BlenderPeerTubeAdapter:
    """Official PeerTube REST API search adapter for video.blender.org."""

    BASE_URL = "https://video.blender.org"
    SEARCH_URL = f"{BASE_URL}/api/v1/search/videos"
    PEERTUBE_LICENCE_MAP = {
        1: ("CC BY", "cc_by"),
        2: ("CC BY-SA", "cc_by_sa"),
        3: ("CC BY-ND", "cc_by_nd"),
        4: ("CC BY-NC", "cc_by_nc"),
        5: ("CC BY-NC-SA", "cc_by_nc_sa"),
        6: ("CC BY-NC-ND", "cc_by_nc_nd"),
        7: ("Public Domain", "public_domain"),
    }

    @classmethod
    def search(cls, query: str, category: str = "All", limit: int = 12, timeout: int = 12) -> List[SearchResult]:
        q = (query or "").strip() or ("animation" if category == "All" else category)
        params = {"search": q, "count": min(25, max(1, limit)), "sort": "-publishedAt"}
        resp = requests.get(cls.SEARCH_URL, params=params, headers={"User-Agent": USER_AGENT}, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        results: List[SearchResult] = []
        for item in data.get("data", []):
            lic_obj = item.get("licence") or item.get("license")
            raw_lic = ""
            code = "unknown"
            if isinstance(lic_obj, dict):
                raw_lic = str(lic_obj.get("label") or "")
                code = normalize_licence(raw_lic)
                if code == "unknown" and isinstance(lic_obj.get("id"), int):
                    mapped = cls.PEERTUBE_LICENCE_MAP.get(lic_obj["id"])
                    if mapped:
                        raw_lic, code = mapped
            elif isinstance(lic_obj, int):
                mapped = cls.PEERTUBE_LICENCE_MAP.get(lic_obj)
                if mapped:
                    raw_lic, code = mapped

            thumb_rel = str(item.get("thumbnailPath") or item.get("previewPath") or "").strip()
            thumb_url = f"{cls.BASE_URL}{thumb_rel}" if thumb_rel.startswith("/") else thumb_rel
            vid_url = str(item.get("url") or "").strip()
            if not vid_url and item.get("uuid"):
                vid_url = f"{cls.BASE_URL}/w/{item['uuid']}"
            ch = item.get("channel") or {}
            owner = str(ch.get("displayName") or ch.get("name") or "Blender Foundation")
            pol = LICENCE_POLICIES.get(code, LICENCE_POLICIES["unknown"])
            results.append(
                SearchResult(
                    title=str(item.get("name") or "Blender Video"),
                    url=vid_url,
                    source_name="Blender Video (PeerTube)",
                    source_domain="video.blender.org",
                    owner=owner,
                    duration_sec=int(item.get("duration") or 0),
                    thumbnail_url=thumb_url,
                    licence_code=code,
                    licence_label=pol["label"],
                    category=category if category != "All" else "3D Movie",
                    mode="download",
                    description=str(item.get("description") or "")[:180],
                    raw_licence=raw_lic,
                )
            )
        return results


class InternetArchiveAdapter:
    """Official Internet Archive advancedsearch.php API adapter."""

    ENDPOINT = "https://archive.org/advancedsearch.php"

    @classmethod
    def search(
        cls,
        query: str,
        category: str = "All",
        lic_filter: str = "all",
        limit: int = 12,
        timeout: int = 14,
    ) -> List[SearchResult]:
        clauses = ["mediatype:movies"]
        q_clean = (query or "").strip()
        if q_clean:
            clauses.append(f"({q_clean})")
        elif category in CATEGORY_HINTS:
            clauses.append(f"({CATEGORY_HINTS[category]})")
        else:
            clauses.append("(short film OR animation OR classic)")

        lf = (lic_filter or "all").lower()
        if lf == "pd_cc0":
            clauses.append("(licenseurl:*publicdomain* OR licenseurl:*zero*)")
        elif lf in ("cc_by_sa", "nc_allowed"):
            clauses.append("(licenseurl:*creativecommons* OR licenseurl:*publicdomain*)")

        params = {
            "q": " AND ".join(clauses),
            "fl[]": ["identifier", "title", "creator", "date", "licenseurl", "runtime", "description"],
            "rows": min(25, max(1, limit)),
            "page": 1,
            "output": "json",
        }
        resp = requests.get(cls.ENDPOINT, params=params, headers={"User-Agent": USER_AGENT}, timeout=timeout)
        resp.raise_for_status()
        docs = (resp.json().get("response") or {}).get("docs") or []

        results: List[SearchResult] = []
        for doc in docs:
            ident = str(doc.get("identifier") or "").strip()
            if not ident:
                continue
            lic_url = doc.get("licenseurl") or ""
            if isinstance(lic_url, list):
                lic_url = lic_url[0] if lic_url else ""
            code = normalize_licence("", str(lic_url))
            pol = LICENCE_POLICIES.get(code, LICENCE_POLICIES["unknown"])
            creator = doc.get("creator") or "Internet Archive Contributor"
            if isinstance(creator, list):
                creator = ", ".join(str(c) for c in creator[:2])
            title = doc.get("title") or ident
            if isinstance(title, list):
                title = title[0]
            desc = doc.get("description") or ""
            if isinstance(desc, list):
                desc = desc[0]
            results.append(
                SearchResult(
                    title=str(title),
                    url=f"https://archive.org/details/{ident}",
                    source_name="Internet Archive",
                    source_domain="archive.org",
                    owner=str(creator),
                    duration_sec=_parse_runtime_str(doc.get("runtime")),
                    thumbnail_url=f"https://archive.org/services/img/{ident}",
                    licence_code=code,
                    licence_label=pol["label"],
                    category=category if category != "All" else "Drama",
                    mode="download",
                    description=_strip_html(str(desc))[:180],
                    raw_licence=str(lic_url),
                )
            )
        return results


class WikimediaCommonsAdapter:
    """Official Wikimedia Commons MediaWiki API adapter (namespace 6 Video files)."""

    ENDPOINT = "https://commons.wikimedia.org/w/api.php"
    VIDEO_EXTS = (".webm", ".ogv", ".mp4", ".mov")

    @classmethod
    def search(cls, query: str, category: str = "All", limit: int = 12, timeout: int = 12) -> List[SearchResult]:
        q_clean = (query or "").strip()
        if not q_clean:
            q_clean = "animation" if category in ("Anime", "3D Movie") else "short film"
        params = {
            "action": "query",
            "format": "json",
            "formatversion": 2,
            "generator": "search",
            "gsrnamespace": 6,
            "gsrlimit": min(25, max(5, limit * 2)),
            "gsrsearch": f"{q_clean} filetype:video",
            "prop": "imageinfo",
            "iiprop": "url|extmetadata|mediatype",
            "iiurlwidth": 320,
            "iiextmetadatafilter": "LicenseShortName|Artist|UsageTerms",
        }
        resp = requests.get(cls.ENDPOINT, params=params, headers={"User-Agent": USER_AGENT}, timeout=timeout)
        resp.raise_for_status()
        pages = (resp.json().get("query") or {}).get("pages") or []

        results: List[SearchResult] = []
        for page in pages:
            title_raw = str(page.get("title") or "")
            infos = page.get("imageinfo") or []
            if not infos:
                continue
            ii = infos[0]
            file_url = str(ii.get("url") or "")
            mediatype = str(ii.get("mediatype") or "").upper()
            if mediatype != "VIDEO" and not file_url.lower().endswith(cls.VIDEO_EXTS):
                continue

            extmeta = ii.get("extmetadata") or {}
            lic_short = str((extmeta.get("LicenseShortName") or {}).get("value") or "").strip()
            usage_terms = str((extmeta.get("UsageTerms") or {}).get("value") or "").strip()
            artist_raw = str((extmeta.get("Artist") or {}).get("value") or "Wikimedia Contributor")
            code = normalize_licence(lic_short, usage_terms)
            pol = LICENCE_POLICIES.get(code, LICENCE_POLICIES["unknown"])

            page_url = str(ii.get("descriptionurl") or file_url)
            thumb_url = str(ii.get("thumburl") or "")
            clean_title = title_raw[5:] if title_raw.startswith("File:") else title_raw
            results.append(
                SearchResult(
                    title=clean_title,
                    url=page_url,
                    source_name="Wikimedia Commons",
                    source_domain="commons.wikimedia.org",
                    owner=_strip_html(artist_raw) or "Wikimedia Contributor",
                    duration_sec=0,
                    thumbnail_url=thumb_url,
                    licence_code=code,
                    licence_label=pol["label"],
                    category=category if category != "All" else "3D Movie",
                    mode="download",
                    description=usage_terms[:160],
                    raw_licence=lic_short or usage_terms,
                )
            )
            if len(results) >= limit:
                break
        return results


class YouTubeCreativeCommonsAdapter:
    """
    Official YouTube Data API v3 search adapter strictly filtering:
      type=video & videoLicense=creativeCommon
    Uses the user's own API key from local settings. Never logs the key.
    """

    SEARCH_URL = "https://youtube.googleapis.com/youtube/v3/search"
    VIDEOS_URL = "https://youtube.googleapis.com/youtube/v3/videos"

    @classmethod
    def search(
        cls,
        query: str,
        api_key: str,
        category: str = "All",
        limit: int = 10,
        timeout: int = 12,
    ) -> List[SearchResult]:
        key_clean = (api_key or "").strip()
        if not key_clean:
            raise ValueError(
                "YouTube Data API v3 key is empty. Add your own key in Download Center -> API Key Settings "
                "(daily quota applies)."
            )

        q_clean = (query or "").strip()
        if category != "All" and category not in q_clean:
            q_clean = f"{q_clean} {category}".strip()
        if not q_clean:
            q_clean = "Creative Commons short film"

        try:
            s_params = {
                "part": "snippet",
                "type": "video",
                "videoLicense": "creativeCommon",
                "maxResults": min(20, max(1, limit)),
                "q": q_clean,
                "fields": "items(id/videoId,snippet/title,snippet/channelTitle,snippet/description,snippet/thumbnails/medium/url)",
                "key": key_clean,
            }
            resp = requests.get(cls.SEARCH_URL, params=s_params, timeout=timeout)
            resp.raise_for_status()
            items = resp.json().get("items") or []

            vid_ids = [it.get("id", {}).get("videoId") for it in items if it.get("id", {}).get("videoId")]
            meta_by_id: Dict[str, Dict[str, Any]] = {}
            if vid_ids:
                v_params = {
                    "part": "contentDetails,status",
                    "id": ",".join(vid_ids[:20]),
                    "fields": "items(id,contentDetails/duration,status/license)",
                    "key": key_clean,
                }
                v_resp = requests.get(cls.VIDEOS_URL, params=v_params, timeout=timeout)
                if v_resp.status_code == 200:
                    for v_it in v_resp.json().get("items") or []:
                        meta_by_id[str(v_it.get("id") or "")] = v_it

            results: List[SearchResult] = []
            for it in items:
                vid = str((it.get("id") or {}).get("videoId") or "").strip()
                if not vid:
                    continue
                snip = it.get("snippet") or {}
                detail = meta_by_id.get(vid, {})
                st_lic = str((detail.get("status") or {}).get("license") or "creativeCommon")
                # Only treat as CC BY when confirmed creativeCommon; otherwise fallback unknown
                code = "cc_by" if st_lic == "creativeCommon" else "unknown"
                pol = LICENCE_POLICIES.get(code, LICENCE_POLICIES["unknown"])
                dur_sec = _parse_iso_duration(str((detail.get("contentDetails") or {}).get("duration") or ""))
                thumb = str((((snip.get("thumbnails") or {}).get("medium") or {}).get("url")) or "")
                results.append(
                    SearchResult(
                        title=str(snip.get("title") or vid),
                        url=f"https://www.youtube.com/watch?v={vid}",
                        source_name="YouTube (Creative Commons)",
                        source_domain="youtube.com",
                        owner=str(snip.get("channelTitle") or "YouTube Creator"),
                        duration_sec=dur_sec,
                        thumbnail_url=thumb,
                        licence_code=code,
                        licence_label=pol["label"],
                        category=category if category != "All" else "Drama",
                        mode="download",
                        description=str(snip.get("description") or "")[:180],
                        raw_licence="Creative Commons Attribution license (creativeCommon)",
                    )
                )
            return results
        except Exception as e:
            raise RuntimeError(_sanitize_error(e)) from None


def search_sources(
    query: str,
    source_filter: str = "all",
    lic_filter: str = "all",
    category: str = "All",
    youtube_api_key: str = "",
    sources_repo: Optional[SourcesRepository] = None,
    limit_per_source: int = 10,
) -> Tuple[List[SearchResult], List[str]]:
    """
    Executes multi-source API search across open repositories & official view-only portal list.
    Never scrapes sites without public search APIs.
    Returns: (filtered SearchResult list, user-friendly warnings list)
    """
    repo = sources_repo or SourcesRepository()
    sf = (source_filter or "all").strip().lower()
    warnings: List[str] = []
    out: List[SearchResult] = []

    if sf in ("all", "blender", "video.blender.org"):
        try:
            out.extend(BlenderPeerTubeAdapter.search(query=query, category=category, limit=limit_per_source))
        except Exception as e:
            warnings.append(f"Blender Video: {_sanitize_error(e)}")

    if sf in ("all", "archive", "archive.org"):
        try:
            out.extend(InternetArchiveAdapter.search(query=query, category=category, lic_filter=lic_filter, limit=limit_per_source))
        except Exception as e:
            warnings.append(f"Internet Archive: {_sanitize_error(e)}")

    if sf in ("all", "wikimedia", "commons.wikimedia.org"):
        try:
            out.extend(WikimediaCommonsAdapter.search(query=query, category=category, limit=limit_per_source))
        except Exception as e:
            warnings.append(f"Wikimedia Commons: {_sanitize_error(e)}")

    if sf in ("youtube_cc", "youtube.com") or (sf == "all" and (youtube_api_key or "").strip()):
        try:
            out.extend(
                YouTubeCreativeCommonsAdapter.search(
                    query=query,
                    api_key=youtube_api_key,
                    category=category,
                    limit=limit_per_source,
                )
            )
        except Exception as e:
            warnings.append(f"YouTube CC: {_sanitize_error(e)}")

    # Official view-only Drama/Anime/3D/AI-Drama portals (directory entries, NEVER scraped)
    if sf in ("all", "view_only"):
        q_low = (query or "").strip().lower()
        for src in repo.load_sources():
            if src.get("mode") != "view_only":
                continue
            cats = src.get("categories") or []
            if category != "All" and category not in cats:
                continue
            name = str(src.get("name") or "")
            dom = str(src.get("domain") or "")
            note = str(src.get("note") or "")
            if q_low and q_low not in name.lower() and q_low not in dom.lower() and not any(q_low in c.lower() for c in cats):
                continue
            out.append(
                SearchResult(
                    title=f"{name}",
                    url=f"https://{dom}",
                    source_name=name,
                    source_domain=dom,
                    owner="Official Streaming Portal",
                    duration_sec=0,
                    thumbnail_url="",
                    licence_code="unknown",
                    licence_label="Watch Only (Official Site)",
                    category=", ".join(cats) or category,
                    mode="view_only",
                    description=note,
                    raw_licence="Official Streaming Terms",
                )
            )

    if lic_filter and lic_filter.lower() != "all":
        out = [r for r in out if r.mode == "view_only" or matches_licence_filter(r.licence_code, lic_filter)]

    return out, warnings
