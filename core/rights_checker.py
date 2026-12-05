# -*- coding: utf-8 -*-
"""
core/rights_checker.py
Domain approval, metadata inspection without downloading, DRM/paywall blocking,
Creative Commons / ownership / written-permission rights evaluation,
ask-permission bilingual template generation, and <video>.rights.json + credit writer.
"""

from __future__ import annotations

import datetime as _dt
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse


SOURCES_CONFIG_PATH = Path("config/sources.json")

LICENCE_POLICIES: Dict[str, Dict[str, Any]] = {
    "own": {
        "label": "My Own Content",
        "download": True,
        "translate": "yes",
        "export_share": "yes",
        "requires_credit": False,
        "commercial_ok": True,
        "derivatives_ok": True,
        "share_alike": False,
        "notes": "Owned by you. Download, Khmer translation, and export are allowed.",
    },
    "public_domain": {
        "label": "Public Domain",
        "download": True,
        "translate": "yes",
        "export_share": "yes",
        "requires_credit": False,
        "commercial_ok": True,
        "derivatives_ok": True,
        "share_alike": False,
        "notes": "Public domain material. Download, translation, and export are allowed.",
    },
    "cc0": {
        "label": "CC0 (Public Domain Dedication)",
        "download": True,
        "translate": "yes",
        "export_share": "yes",
        "requires_credit": False,
        "commercial_ok": True,
        "derivatives_ok": True,
        "share_alike": False,
        "notes": "CC0 dedication. Free to download, translate, and share.",
    },
    "cc_by": {
        "label": "CC BY (Attribution)",
        "download": True,
        "translate": "yes",
        "export_share": "yes_with_credit",
        "requires_credit": True,
        "commercial_ok": True,
        "derivatives_ok": True,
        "share_alike": False,
        "notes": "Allowed with attribution credit to the original creator.",
    },
    "cc_by_sa": {
        "label": "CC BY-SA (Attribution-ShareAlike)",
        "download": True,
        "translate": "yes",
        "export_share": "yes_with_credit_same_licence",
        "requires_credit": True,
        "commercial_ok": True,
        "derivatives_ok": True,
        "share_alike": True,
        "notes": "Allowed with credit, and translated exports must keep the same CC BY-SA licence.",
    },
    "cc_by_nc": {
        "label": "CC BY-NC (NonCommercial)",
        "download": True,
        "translate": "yes",
        "export_share": "non_commercial_only_with_credit",
        "requires_credit": True,
        "commercial_ok": False,
        "derivatives_ok": True,
        "share_alike": False,
        "notes": "NC: Non-commercial use only, with credit to the original owner.",
    },
    "cc_by_nc_sa": {
        "label": "CC BY-NC-SA (NonCommercial-ShareAlike)",
        "download": True,
        "translate": "yes",
        "export_share": "non_commercial_only_with_credit_same_licence",
        "requires_credit": True,
        "commercial_ok": False,
        "derivatives_ok": True,
        "share_alike": True,
        "notes": "NC + SA: Non-commercial only, credit required, keep same CC BY-NC-SA licence.",
    },
    "cc_by_nd": {
        "label": "CC BY-ND (NoDerivatives)",
        "download": True,
        "translate": "private_use_only",
        "export_share": "no",
        "requires_credit": True,
        "commercial_ok": True,
        "derivatives_ok": False,
        "share_alike": False,
        "notes": "ND: Translated adaptations cannot be distributed or shared publicly (private study only).",
    },
    "cc_by_nc_nd": {
        "label": "CC BY-NC-ND (NonCommercial-NoDerivatives)",
        "download": True,
        "translate": "private_use_only",
        "export_share": "no",
        "requires_credit": True,
        "commercial_ok": False,
        "derivatives_ok": False,
        "share_alike": False,
        "notes": "NC + ND: Non-commercial and private use only; do not share translated exports.",
    },
    "written_permission": {
        "label": "Written Permission",
        "download": True,
        "translate": "as_permitted",
        "export_share": "as_permitted",
        "requires_credit": True,
        "commercial_ok": True,
        "derivatives_ok": True,
        "share_alike": False,
        "notes": "Permitted strictly within the scope of your attached written permission.",
    },
    "unknown": {
        "label": "Unknown / All Rights Reserved",
        "download": False,
        "translate": "no",
        "export_share": "no",
        "requires_credit": False,
        "commercial_ok": False,
        "derivatives_ok": False,
        "share_alike": False,
        "notes": "Licence is missing, unclear, or All Rights Reserved. Downloading and translating are blocked.",
    },
}

_DRM_MARKERS = (
    "drm",
    "widevine",
    "fairplay",
    "playready",
    "protected with drm",
    "is known to use drm",
    "paid content",
    "payment required",
    "available to rent",
    "buy or rent",
    "requires payment",
    "subscriber_only",
    "premium_only",
    "members-only",
    "join this channel",
)

_RESTRICTION_MARKERS = (
    "sign in",
    "login required",
    "log in",
    "private video",
    "needs_auth",
    "age-restricted",
    "confirm your age",
    "not available in your country",
    "uploader has not made this video available in your country",
    "geo-restricted",
    "region",
    "cookies are needed",
)


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def normalize_domain(url_or_domain: str) -> str:
    raw = (url_or_domain or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower().strip(".")
    for prefix in ("www.", "m.", "mobile."):
        if host.startswith(prefix) and len(host) > len(prefix) + 3:
            host = host[len(prefix):]
    return host


def is_domain_match(host: str, approved_domain: str) -> bool:
    h = normalize_domain(host)
    d = normalize_domain(approved_domain)
    if not h or not d or d == "local":
        return False
    return h == d or h.endswith("." + d)


def normalize_licence(raw_licence: str = "", license_url: str = "") -> str:
    """
    Strictly maps an explicit licence string or URL to a canonical code.
    Missing, vague, or proprietary strings (e.g. Standard YouTube License) map to 'unknown'.
    """
    txt = f"{raw_licence or ''} {license_url or ''}".strip().lower()
    if not txt:
        return "unknown"

    if any(k in txt for k in ("standard youtube", "all rights reserved", "copyrighted")):
        if "creative commons" not in txt and "public domain" not in txt and "cc0" not in txt:
            return "unknown"

    # Explicit Creative Commons / Public Domain URL & string patterns
    if "publicdomain/zero" in txt or re.search(r"\bcc\s*-?\s*0\b", txt) or "cc0 1.0" in txt:
        return "cc0"
    if (
        "public domain" in txt
        or "publicdomain/mark" in txt
        or "no known copyright" in txt
        or txt.strip() in ("pd", "pdm")
    ):
        return "public_domain"

    # Most specific CC variants first (NC-ND, NC-SA, BY-ND, BY-NC, BY-SA, BY)
    if re.search(r"by[\s\-_]*nc[\s\-_]*nd|/licenses/by-nc-nd", txt):
        return "cc_by_nc_nd"
    if re.search(r"by[\s\-_]*nc[\s\-_]*sa|/licenses/by-nc-sa", txt):
        return "cc_by_nc_sa"
    if re.search(r"by[\s\-_]*nd|/licenses/by-nd", txt):
        return "cc_by_nd"
    if re.search(r"by[\s\-_]*nc|/licenses/by-nc", txt):
        return "cc_by_nc"
    if re.search(r"by[\s\-_]*sa|/licenses/by-sa|attribution-sharealike", txt):
        return "cc_by_sa"
    if (
        re.search(r"\bcc[\s\-_]*by\b|/licenses/by/", txt)
        or "creative commons attribution license" in txt
        or txt.strip() == "attribution"
    ):
        return "cc_by"

    # Generic "creativecommons.org/licenses/" without subtype is ambiguous -> unknown
    return "unknown"


class SourcesRepository:
    """Reads and writes the editable config/sources.json source list."""

    def __init__(self, config_path: Path = SOURCES_CONFIG_PATH):
        self.config_path = Path(config_path)

    def load_data(self) -> Dict[str, Any]:
        if not self.config_path.exists():
            return {"version": 1, "sources": []}
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("sources"), list):
                return data
        except Exception as e:
            print(f"[Sources Load Warning] {e}")
        return {"version": 1, "sources": []}

    def load_sources(self) -> List[Dict[str, Any]]:
        return list(self.load_data().get("sources", []))

    def save_sources(self, sources: List[Dict[str, Any]]) -> None:
        data = self.load_data()
        data["sources"] = sources
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    def find_source_for_url(self, url: str) -> Optional[Dict[str, Any]]:
        low = (url or "").strip().lower()
        if not low:
            return None
        if low.startswith("file://") or Path(url).exists():
            for s in self.load_sources():
                if (s.get("domain") or "").lower() == "local":
                    return s
        host = normalize_domain(url)
        if not host:
            return None
        sources = self.load_sources()
        # Exact domain match first so studio.blender.org stays distinct from video.blender.org
        for s in sources:
            if normalize_domain(s.get("domain", "")) == host:
                return s
        for s in sources:
            dom = s.get("domain", "")
            if is_domain_match(host, dom):
                return s
        return None

    def is_approved_url(self, url: str) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        src = self.find_source_for_url(url)
        if not src:
            return False, "unapproved", None
        mode = str(src.get("mode") or "download").lower()
        return True, mode, src

    def add_custom_source(
        self,
        domain_or_url: str,
        name: str,
        categories: List[str],
        reason: str,
        terms_url: str = "",
        mode: str = "download",
    ) -> Dict[str, Any]:
        dom = normalize_domain(domain_or_url)
        if not dom:
            raise ValueError("Invalid domain or URL.")
        reason_clean = (reason or "").strip()
        if not reason_clean:
            raise ValueError("Please provide a reason before approving a new source.")
        if mode not in ("download", "view_only"):
            mode = "view_only"

        sources = self.load_sources()
        for existing in sources:
            if normalize_domain(existing.get("domain", "")) == dom:
                existing["name"] = name.strip() or existing.get("name") or dom
                existing["categories"] = categories or existing.get("categories") or ["General"]
                existing["note"] = reason_clean
                existing["mode"] = mode
                if terms_url.strip():
                    existing["terms_url"] = terms_url.strip()
                existing["user_added"] = True
                self.save_sources(sources)
                return existing

        entry = {
            "name": (name or dom).strip(),
            "domain": dom,
            "categories": categories or ["General"],
            "mode": mode,
            "search_adapter": None,
            "terms_url": terms_url.strip(),
            "note": f"User approved: {reason_clean}",
            "user_added": True,
            "user_reason": reason_clean,
            "last_tested": None,
        }
        sources.append(entry)
        self.save_sources(sources)
        return entry

    def mark_tested(self, url_or_domain: str, tested_iso: Optional[str] = None) -> None:
        src = self.find_source_for_url(url_or_domain)
        if not src:
            return
        target_dom = normalize_domain(src.get("domain", ""))
        sources = self.load_sources()
        for item in sources:
            if normalize_domain(item.get("domain", "")) == target_dom:
                item["last_tested"] = tested_iso or _now_iso()
                break
        self.save_sources(sources)


@dataclass
class RightsInspectionResult:
    url: str
    domain: str = ""
    approved_source: bool = False
    source_name: str = ""
    source_mode: str = "unapproved"  # download | view_only | unapproved
    terms_url: str = ""
    source_note: str = ""
    title: str = ""
    owner: str = ""
    duration_sec: int = 0
    thumbnail_url: str = ""
    raw_licence: str = ""
    licence_code: str = "unknown"
    licence_label: str = "Unknown / All Rights Reserved"
    available_qualities: List[str] = field(default_factory=lambda: ["best", "1080p", "720p", "audio"])
    available_subtitles: List[str] = field(default_factory=list)
    has_drm_or_paid: bool = False
    has_access_restriction: bool = False
    blocked_reason: str = ""
    allow_download: bool = False
    translate_policy: str = "no"
    export_policy: str = "no"
    requires_credit: bool = False
    policy_notes: str = ""
    user_confirmed_own: bool = False
    user_confirmed_permission: bool = False
    proof_note: str = ""
    proof_file: str = ""
    probe_error: str = ""
    checked_at: str = field(default_factory=_now_iso)

    def to_rights_record(self, downloaded_at: str = "") -> Dict[str, Any]:
        return {
            "source_url": self.url,
            "source_domain": self.domain,
            "source_name": self.source_name,
            "terms_url": self.terms_url,
            "title": self.title,
            "owner": self.owner,
            "duration_sec": self.duration_sec,
            "licence_code": self.licence_code,
            "licence_label": self.licence_label,
            "raw_licence": self.raw_licence,
            "user_confirmed": bool(self.user_confirmed_own or self.user_confirmed_permission),
            "user_confirmed_own": bool(self.user_confirmed_own),
            "user_confirmed_permission": bool(self.user_confirmed_permission),
            "proof_note": self.proof_note,
            "proof_file": self.proof_file,
            "checked_at": self.checked_at,
            "downloaded_at": downloaded_at or _now_iso(),
            "policy": {
                "download": self.allow_download,
                "translate": self.translate_policy,
                "export_share": self.export_policy,
                "requires_credit": self.requires_credit,
                "notes": self.policy_notes,
            },
        }


def _detect_drm_or_restriction(info: Optional[Dict[str, Any]], err_text: str = "") -> Tuple[bool, bool, str]:
    """Detects DRM, paywalls, logins, or regional/age blocks without attempting any bypass."""
    low_err = (err_text or "").lower()
    if any(m in low_err for m in _DRM_MARKERS):
        return True, False, "This content uses DRM protection or requires purchase/subscription. Download is blocked (watch on site only)."
    if any(m in low_err for m in _RESTRICTION_MARKERS):
        return False, True, "This video requires sign-in, age confirmation, or is region-restricted. Bypassing locks is not allowed."

    if info:
        if info.get("has_drm") or info.get("drm"):
            return True, False, "DRM-protected stream detected by metadata. Watch on official site only."
        avail = str(info.get("availability") or "").lower()
        if avail in ("subscriber_only", "premium_only"):
            return True, False, f"Paid/subscriber content ({avail}). Watch on official site only."
        if avail in ("needs_auth", "private"):
            return False, True, f"Restricted/private content ({avail}). Login/cookie bypass is disabled."
        for fmt in info.get("formats") or []:
            if not isinstance(fmt, dict):
                continue
            note = str(fmt.get("format_note") or "").lower()
            if fmt.get("has_drm") or "drm" in note:
                return True, False, "DRM-encrypted video format detected. Download is blocked."
    return False, False, ""


def apply_rights_decision(
    result: RightsInspectionResult,
    user_confirmed_own: bool = False,
    user_confirmed_permission: bool = False,
    proof_note: str = "",
    proof_file: str = "",
) -> RightsInspectionResult:
    """Applies the exact Section 4 Rights & Licence Matrix onto a RightsInspectionResult."""
    result.user_confirmed_own = bool(user_confirmed_own)
    result.user_confirmed_permission = bool(user_confirmed_permission)
    result.proof_note = (proof_note or "").strip()
    result.proof_file = (proof_file or "").strip()

    if not result.approved_source:
        result.allow_download = False
        result.translate_policy = "no"
        result.export_policy = "no"
        result.blocked_reason = (
            "Domain is not in config/sources.json. Approve the source with a reason first, "
            "or open in external browser."
        )
        return result

    if result.source_mode == "view_only":
        result.allow_download = False
        result.translate_policy = "no"
        result.export_policy = "no"
        result.blocked_reason = (
            f"{result.source_name or result.domain} is marked View Only. Watch inside the Browser — "
            "downloading is disabled."
        )
        return result

    if result.has_drm_or_paid or result.has_access_restriction:
        result.allow_download = False
        result.translate_policy = "no"
        result.export_policy = "no"
        return result

    effective_code = result.licence_code
    if result.user_confirmed_own:
        effective_code = "own"
    elif result.user_confirmed_permission:
        has_proof = bool(result.proof_note or (result.proof_file and Path(result.proof_file).exists()))
        if not has_proof:
            result.allow_download = False
            result.translate_policy = "no"
            result.export_policy = "no"
            result.blocked_reason = (
                "Written permission ticked, but you must type a permission note or attach a proof file."
            )
            return result
        effective_code = "written_permission"

    policy = LICENCE_POLICIES.get(effective_code, LICENCE_POLICIES["unknown"])
    result.licence_code = effective_code
    result.licence_label = policy["label"]
    result.allow_download = bool(policy["download"])
    result.translate_policy = str(policy["translate"])
    result.export_policy = str(policy["export_share"])
    result.requires_credit = bool(policy["requires_credit"])
    result.policy_notes = str(policy["notes"])

    if not result.allow_download:
        result.blocked_reason = (
            "Licence is Unknown / All Rights Reserved. Download and translation are blocked unless "
            "you confirm this is your own video, obtain written permission, or find a Creative Commons copy."
        )
    else:
        result.blocked_reason = ""
    return result


def inspect_url_without_download(
    url: str,
    sources_repo: Optional[SourcesRepository] = None,
    probe_metadata: bool = True,
) -> RightsInspectionResult:
    """
    Runs Section 4 steps 1-4 WITHOUT downloading video files or loading browser cookies:
      1. Approved domain check (config/sources.json)
      2. yt-dlp extract_info(url, download=False)
      3. DRM / paywall / login / restriction check
      4. Strict licence classification (missing -> 'unknown')
    """
    repo = sources_repo or SourcesRepository()
    clean_url = (url or "").strip()
    dom = normalize_domain(clean_url)
    approved, mode, src_entry = repo.is_approved_url(clean_url)

    res = RightsInspectionResult(
        url=clean_url,
        domain=dom or (src_entry.get("domain", "") if src_entry else ""),
        approved_source=approved,
        source_name=src_entry.get("name", dom) if src_entry else dom,
        source_mode=mode,
        terms_url=src_entry.get("terms_url", "") if src_entry else "",
        source_note=src_entry.get("note", "") if src_entry else "",
    )

    if not approved:
        return apply_rights_decision(res)
    if mode == "view_only":
        return apply_rights_decision(res)
    if not probe_metadata:
        return apply_rights_decision(res)

    try:
        import yt_dlp
    except ImportError:
        res.probe_error = "yt-dlp is not installed (run: pip install yt-dlp)."
        return apply_rights_decision(res)

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "extract_flat": False,
        "socket_timeout": 15,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(clean_url, download=False)
        if not isinstance(info, dict):
            res.probe_error = "No metadata returned for this URL."
            return apply_rights_decision(res)

        drm, restr, msg = _detect_drm_or_restriction(info)
        res.has_drm_or_paid = drm
        res.has_access_restriction = restr
        if msg:
            res.blocked_reason = msg

        res.title = str(info.get("title") or info.get("id") or "").strip()
        res.owner = str(info.get("uploader") or info.get("channel") or info.get("creator") or "").strip()
        res.duration_sec = int(info.get("duration") or 0)
        res.thumbnail_url = str(info.get("thumbnail") or "").strip()

        raw_lic = str(info.get("license") or "").strip()
        lic_url = str(info.get("license_url") or "").strip()
        res.raw_licence = raw_lic or lic_url
        res.licence_code = normalize_licence(raw_lic, lic_url)

        subs = info.get("subtitles") or {}
        if isinstance(subs, dict):
            res.available_subtitles = sorted(str(k) for k in subs.keys() if k and k != "live_chat")
    except Exception as e:
        err_s = str(e)
        res.probe_error = err_s
        drm, restr, msg = _detect_drm_or_restriction(None, err_s)
        res.has_drm_or_paid = drm
        res.has_access_restriction = restr
        if msg:
            res.blocked_reason = msg

    return apply_rights_decision(res)


def build_ask_permission_message(url: str, title: str = "", owner: str = "") -> str:
    """Builds a polite English + Khmer permission request that the user can copy and send themselves."""
    creator_en = owner.strip() if owner.strip() else "Creator"
    creator_kh = owner.strip() if owner.strip() else "ម្ចាស់វីដេអូ"
    vid_title = title.strip() if title.strip() else url
    return (
        f"=== English ===\n"
        f"Hello {creator_en},\n\n"
        f"I really enjoyed your video: \"{vid_title}\" ({url}).\n"
        f"May I have your written permission to translate and dub this video into Khmer for audiences in Cambodia? "
        f"I will clearly credit you ({creator_en}) and link back to your original video. "
        f"If you approve, could you please share your original video file or reply confirming permission (and whether commercial use or only non-commercial use is allowed)?\n\n"
        f"Thank you very much!\n\n"
        f"=== ភាសាខ្មែរ (Khmer) ===\n"
        f"សួស្តី {creator_kh}!\n\n"
        f"ខ្ញុំពិតជាពេញចិត្តវីដេអូរបស់អ្នក៖ «{vid_title}» ({url})។\n"
        f"តើខ្ញុំអាចសុំការអនុញ្ញាតជាលាយលក្ខណ៍អក្សរពីអ្នក ដើម្បីទាញយក និងបកប្រែ/បញ្ចូលសំឡេងជាភាសាខ្មែរសម្រាប់ទស្សនិកជននៅកម្ពុជាបានទេ? "
        f"ខ្ញុំនឹងដាក់ឈ្មោះគោរពកម្មសិទ្ធិ ({creator_kh}) និងភ្ជាប់ Link វីដេអូដើមរបស់អ្នកជានិច្ច។ "
        f"ប្រសិនបើអ្នកយល់ព្រម សូមផ្ញើឯកសារវីដេអូដើម ឬឆ្លើយតបបញ្ជាក់ការអនុញ្ញាតឲ្យខ្ញុំផង។\n\n"
        f"សូមអរគុណច្រើន!"
    )


def get_rights_sidecar_path(video_path: str | Path) -> Path:
    p = Path(video_path)
    return Path(f"{p}.rights.json")


def save_rights_sidecar(video_path: str | Path, rights_record: Dict[str, Any]) -> Path:
    sidecar = get_rights_sidecar_path(video_path)
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    with open(sidecar, "w", encoding="utf-8") as f:
        json.dump(rights_record, f, indent=2, ensure_ascii=False)
    return sidecar


def load_rights_sidecar(video_path: str | Path) -> Optional[Dict[str, Any]]:
    sidecar = get_rights_sidecar_path(video_path)
    if not sidecar.exists():
        return None
    try:
        with open(sidecar, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def write_credit_file(export_path: str | Path, rights_record: Dict[str, Any]) -> Optional[Path]:
    """
    Writes `<export_stem>_credit.txt` next to an exported SRT or MP4 cleanly in UTF-8
    recording creator attribution, source URL, and Creative Commons / permission notice.
    """
    if not rights_record:
        return None
    out_p = Path(export_path)
    credit_p = out_p.with_name(f"{out_p.stem}_credit.txt")
    lic_code = rights_record.get("licence_code", "unknown")
    policy = LICENCE_POLICIES.get(lic_code, LICENCE_POLICIES["unknown"])
    owner = rights_record.get("owner") or "Original Creator"
    title = rights_record.get("title") or out_p.stem
    url = rights_record.get("source_url") or ""
    terms = rights_record.get("terms_url") or ""

    lines = [
        f"Title / ចំណងជើង: {title}",
        f"Creator / ម្ចាស់ដើម: {owner}",
        f"Source URL / ប្រភពដើម: {url}",
        f"Licence / អាជ្ញាប័ណ្ណ: {rights_record.get('licence_label') or policy['label']} ({lic_code})",
        f"Export / Sharing Policy: {policy['export_share']}",
        f"Note: {policy['notes']}",
    ]
    if policy.get("share_alike"):
        lines.append("ShareAlike Requirement (SA): Derivative Khmer translation/video MUST be shared under the exact same licence.")
    if not policy.get("commercial_ok"):
        lines.append("NonCommercial Requirement (NC): Do NOT monetize or use commercially.")
    if rights_record.get("proof_note"):
        lines.append(f"Permission Note: {rights_record['proof_note']}")
    if terms:
        lines.append(f"Platform Terms: {terms}")
    lines.append(f"Attribution Line: Khmer translation adapted from \"{title}\" by {owner} ({url}) — {policy['label']}.")

    credit_p.parent.mkdir(parents=True, exist_ok=True)
    credit_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return credit_p
