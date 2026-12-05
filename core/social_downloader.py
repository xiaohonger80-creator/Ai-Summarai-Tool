# -*- coding: utf-8 -*-
"""
core/social_downloader.py - Fast Multi-Site Social & Video Downloader (yt-dlp)
Supports 100+ popular platforms (and 1,700+ built-in yt-dlp extractors) including:
TikTok, Douyin, YouTube/Shorts, Facebook, Instagram, X/Twitter, Bilibili, Xiaohongshu,
Kuaishou, Weibo, Vimeo, Dailymotion, Twitch, Kick, Rumble, Odysee, PeerTube, Niconico,
AcFun, Naver, VK, OK.ru, Reddit, Threads, Blender, Internet Archive, Wikimedia, TED,
plus direct .mp4 / .m3u8 streams. Forces MP4 compatibility for smooth low-spec playback.
"""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse


SUPPORTED_SITES_BY_CATEGORY: Dict[str, List[tuple[str, str]]] = {
    "📱 Short Video & Social (វីដេអូខ្លី & បណ្ដាញសង្គម)": [
        ("TikTok", "tiktok.com"),
        ("Douyin (抖音)", "douyin.com"),
        ("YouTube / Shorts", "youtube.com"),
        ("YouTube Short URL", "youtu.be"),
        ("Facebook / Reels", "facebook.com"),
        ("FB Watch", "fb.watch"),
        ("Instagram / Reels", "instagram.com"),
        ("X (Twitter)", "x.com"),
        ("Twitter", "twitter.com"),
        ("Threads", "threads.net"),
        ("Xiaohongshu (小红书 / REDnote)", "xiaohongshu.com"),
        ("Xiaohongshu Short (xhslink)", "xhslink.com"),
        ("Kuaishou (快手)", "kuaishou.com"),
        ("Weibo (微博)", "weibo.com"),
        ("Likee", "likee.video"),
        ("Snapchat", "snapchat.com"),
        ("Reddit", "reddit.com"),
        ("Reddit Video", "v.redd.it"),
        ("Pinterest", "pinterest.com"),
        ("Tumblr", "tumblr.com"),
        ("LinkedIn", "linkedin.com"),
        ("Bluesky", "bsky.app"),
        ("Mastodon", "mastodon.social"),
        ("ShareChat", "sharechat.com"),
        ("Moj", "mojapp.in"),
        ("Josh", "joshapp.in"),
        ("9GAG", "9gag.com"),
        ("Imgur", "imgur.com"),
        ("Coub", "coub.com"),
        ("Triller", "triller.co"),
    ],
    "🎬 Drama, Anime, 3D & Video Platforms (រឿងភាគ / Anime / 3D / AI)": [
        ("Bilibili (哔哩哔哩)", "bilibili.com"),
        ("Bilibili Short (b23.tv)", "b23.tv"),
        ("Bilibili TV Global", "bilibili.tv"),
        ("Vimeo", "vimeo.com"),
        ("Dailymotion", "dailymotion.com"),
        ("AcFun (A站)", "acfun.cn"),
        ("NicoNico (ニコニコ)", "nicovideo.jp"),
        ("Rumble", "rumble.com"),
        ("Odysee (LBRY)", "odysee.com"),
        ("BitChute", "bitchute.com"),
        ("Blender Video (3D Open Movies)", "video.blender.org"),
        ("Blender Studio", "studio.blender.org"),
        ("Internet Archive Movies", "archive.org"),
        ("Wikimedia Commons Video", "commons.wikimedia.org"),
        ("PeerTube", "peertube.tv"),
        ("Framatube (PeerTube)", "framatube.org"),
        ("TILvids (PeerTube)", "tilvids.com"),
        ("MakerTube", "makertube.net"),
        ("Youku (优酷)", "youku.com"),
        ("Tudou (土豆)", "tudou.com"),
        ("iQIYI International", "iq.com"),
        ("iQIYI China", "iqiyi.com"),
        ("Tencent Video / QQ", "v.qq.com"),
        ("WeTV", "wetv.vip"),
        ("MangoTV", "mgtv.com"),
        ("Viu", "viu.com"),
        ("Rakuten Viki", "viki.com"),
        ("Naver TV", "tv.naver.com"),
        ("KakaoTV", "tv.kakao.com"),
        ("VK Video", "vk.com"),
        ("OK.ru Video", "ok.ru"),
        ("Rutube", "rutube.ru"),
        ("Sohu TV", "tv.sohu.com"),
        ("Migu Video", "miguvideo.com"),
        ("Newgrounds Animation", "newgrounds.com"),
        ("DeviantArt", "deviantart.com"),
        ("ArtStation", "artstation.com"),
        ("Pixiv", "pixiv.net"),
        ("Streamable", "streamable.com"),
        ("Loom", "loom.com"),
        ("Wistia", "wistia.com"),
        ("Vidyard", "vidyard.com"),
        ("TED Talks", "ted.com"),
        ("Viddsee (Asian Short Films)", "viddsee.com"),
    ],
    "🎮 Livestream, Gaming & Clips (ផ្សាយផ្ទាល់ និងឈុតខ្លី)": [
        ("Twitch", "twitch.tv"),
        ("Twitch Clips", "clips.twitch.tv"),
        ("Kick", "kick.com"),
        ("AfreecaTV / SOOP", "afreecatv.com"),
        ("SOOP Live", "sooplive.co.kr"),
        ("CHZZK (Naver)", "chzzk.naver.com"),
        ("Douyu (斗鱼)", "douyu.com"),
        ("Huya (虎牙)", "huya.com"),
        ("OPENREC", "openrec.tv"),
        ("Mirrativ", "mirrativ.com"),
        ("Medal.tv", "medal.tv"),
        ("GoPro Media", "gopro.com"),
        ("ESPN", "espn.com"),
        ("NBA", "nba.com"),
        ("Red Bull TV", "redbull.com"),
    ],
    "📺 News, Education, Audio & Direct (ព័ត៌មាន / អប់រំ / សំឡេង)": [
        ("BBC", "bbc.co.uk"),
        ("BBC Global", "bbc.com"),
        ("ARTE TV", "arte.tv"),
        ("DW (Deutsche Welle)", "dw.com"),
        ("France 24", "france24.com"),
        ("NHK World", "nhk.or.jp"),
        ("PBS", "pbs.org"),
        ("CBC", "cbc.ca"),
        ("ABC Australia", "abc.net.au"),
        ("CNN", "cnn.com"),
        ("CNBC", "cnbc.com"),
        ("Reuters", "reuters.com"),
        ("AP News", "apnews.com"),
        ("C-SPAN", "c-span.org"),
        ("NASA Media", "nasa.gov"),
        ("NASA+", "plus.nasa.gov"),
        ("National Geographic", "nationalgeographic.com"),
        ("Khan Academy", "khanacademy.org"),
        ("MIT OpenCourseWare", "ocw.mit.edu"),
        ("SoundCloud", "soundcloud.com"),
        ("Bandcamp", "bandcamp.com"),
        ("Mixcloud", "mixcloud.com"),
        ("Audiomack", "audiomack.com"),
        ("Flickr Video", "flickr.com"),
        ("Direct Video / HLS (.mp4 / .m3u8)", "*.mp4 / *.m3u8"),
    ],
}

_DOMAIN_LABEL_MAP: Dict[str, str] = {
    dom.lower(): name
    for entries in SUPPORTED_SITES_BY_CATEGORY.values()
    for name, dom in entries
    if not dom.startswith("*")
}

_QUALITY_FORMAT_MAP = {
    "best": "bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best",
    "1080p": "bestvideo[height<=1080][ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
    "720p": "bestvideo[height<=720][ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=720]+bestaudio/best[height<=720]/best",
    "480p": "bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=480]+bestaudio/best[height<=480]/best",
    "audio": "bestaudio[ext=m4a]/bestaudio/best",
}


def get_supported_sites_count() -> int:
    return sum(len(v) for v in SUPPORTED_SITES_BY_CATEGORY.values())


def get_ytdlp_extractor_count() -> int:
    try:
        import yt_dlp
        return sum(1 for _ in yt_dlp.extractor.list_extractor_classes())
    except Exception:
        return 0


def detect_site_name(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        host = ""
    if not host:
        return "Web Link"
    for prefix in ("www.", "m.", "mobile.", "v."):
        if host.startswith(prefix) and len(host) > len(prefix) + 3:
            host = host[len(prefix):]
    if host in _DOMAIN_LABEL_MAP:
        return _DOMAIN_LABEL_MAP[host]
    for dom, label in _DOMAIN_LABEL_MAP.items():
        if host == dom or host.endswith("." + dom):
            return label
    return host


def sanitize_utf8_filename(name: str, fallback: str = "video", max_len: int = 80) -> str:
    txt = (name or "").strip()
    txt = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", txt)
    txt = re.sub(r"\s+", " ", txt).strip(" .")
    if not txt:
        txt = fallback
    if len(txt) > max_len:
        txt = txt[:max_len].rstrip(" ._-") or fallback
    return txt


def build_format_selector(quality: str = "best") -> str:
    return _QUALITY_FORMAT_MAP.get((quality or "best").strip().lower(), _QUALITY_FORMAT_MAP["best"])


class SocialVideoDownloader:
    """Downloader helper for 100+ social & video sites via yt-dlp."""

    @staticmethod
    def extract_urls(text: str, max_count: int = 50) -> List[str]:
        """
        ស្រង់យក Links វីដេអូស្អាតៗចេញពីអត្ថបទ (កាត់ចោលអក្សរចិន/ខ្មែរ/សំរាមដែលជាប់ជាមួយ link)
        និងលុប Links ស្ទួនៗដោយស្វ័យប្រវត្តិ។
        """
        if not text:
            return []

        pattern = r"https?://[^\s<>\"'()\[\]{}【】「」『』《》]+"
        matches = re.findall(pattern, text)
        cleaned: List[str] = []
        seen = set()

        for m in matches:
            u = m.rstrip(".,;!?:'\"`}])】」』》。，！？、")
            if u and u not in seen:
                seen.add(u)
                cleaned.append(u)
                if len(cleaned) >= max_count:
                    break
        return cleaned

    @staticmethod
    def download_urls(
        urls: List[str],
        output_dir: str,
        progress_cb: Optional[Callable[[dict], None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        stop_event: Optional[threading.Event] = None,
        quality: str = "best",
    ) -> List[str]:
        """
        ទាញយកវីដេអូទាំងអស់តាម yt-dlp ដោយរក្សាទុកជា .mp4 (H.264 + AAC)
        គាំទ្រ 100+ Sites + 1,700+ Extractors និងបន្ត Download ឡើងវិញ (.part resume)។
        """
        try:
            import yt_dlp
        except ImportError:
            if log_cb:
                log_cb("កំហុស៖ រកមិនឃើញបណ្ណាល័យ yt-dlp សូមដំឡើង pip install yt-dlp")
            return []

        out_path = Path(output_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        downloaded_files: List[str] = []
        q_clean = (quality or "best").strip().lower()
        fmt_selector = build_format_selector(q_clean)
        target_ext = ".m4a" if q_clean == "audio" else ".mp4"
        total_links = len(urls)

        for idx, url in enumerate(urls, start=1):
            if stop_event and stop_event.is_set():
                if log_cb:
                    log_cb("បានផ្អាកការទាញយកតាមការស្នើសុំ។")
                break

            site_name = detect_site_name(url)
            if log_cb:
                log_cb(f"[{idx}/{total_links}] [{site_name}] កំពុងទាញយក: {url[:50]}...")

            current_downloaded_file: List[Optional[str]] = [None]

            def ydl_hook(d: Dict[str, Any]):
                if stop_event and stop_event.is_set():
                    raise Exception("Download cancelled by user")

                if d.get("status") == "downloading":
                    total_bytes = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                    downloaded_bytes = d.get("downloaded_bytes") or 0
                    pct = round((downloaded_bytes / total_bytes) * 100.0, 1) if total_bytes > 0 else 0.0
                    speed = d.get("speed") or 0
                    eta = d.get("eta") or 0
                    if progress_cb:
                        progress_cb({
                            "index": idx,
                            "total": total_links,
                            "percent": pct,
                            "speed_bytes": speed,
                            "eta_sec": eta,
                            "site": site_name,
                            "filename": Path(d.get("filename", "")).name,
                        })
                elif d.get("status") == "finished":
                    fn = d.get("filename")
                    if fn:
                        current_downloaded_file[0] = fn

            ydl_opts: Dict[str, Any] = {
                "format": fmt_selector,
                "outtmpl": str(out_path / "%(title).55s_%(id)s.%(ext)s"),
                "noplaylist": True,
                "no_color": True,
                "quiet": True,
                "no_warnings": True,
                "ignoreerrors": True,
                "continuedl": True,
                "overwrites": False,
                "windowsfilenames": True,
                "retries": 3,
                "fragment_retries": 3,
                "concurrent_fragment_downloads": 4,
                "socket_timeout": 20,
                "http_headers": {
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                    )
                },
                "progress_hooks": [ydl_hook],
            }
            if q_clean != "audio":
                ydl_opts["merge_output_format"] = "mp4"

            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=True)
                    if info:
                        final_fn = current_downloaded_file[0]
                        if not final_fn or not os.path.exists(final_fn):
                            fn_requested = ydl.prepare_filename(info)
                            base, _ = os.path.splitext(fn_requested)
                            for cand_ext in (target_ext, ".mp4", ".mkv", ".webm", ".m4a"):
                                if os.path.exists(base + cand_ext):
                                    final_fn = base + cand_ext
                                    break
                            if not final_fn and os.path.exists(fn_requested):
                                final_fn = fn_requested

                        if final_fn and os.path.exists(final_fn):
                            downloaded_files.append(str(Path(final_fn).resolve()))
                            if log_cb:
                                log_cb(f"✓ [{site_name}] ទាញយកបានជោគជ័យ: {Path(final_fn).name}")
            except Exception as e:
                if stop_event and stop_event.is_set():
                    break
                if log_cb:
                    log_cb(f"⚠ [{site_name}] មិនអាចទាញយក link ទី {idx} បានទេ: {e}")

        return downloaded_files
