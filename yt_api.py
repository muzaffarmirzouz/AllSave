"""YouTube uchun Apify zaxirasi (cookie'siz).

YouTube "Sign in to confirm you're not a bot" deb botning o'zini bloklasa,
video yoki MP3 Apify'dagi `marielise.dev/youtube-video-downloader` aktori
orqali olinadi. Aktor o'z proksilari bilan ishlaydi, faylni o'zining
key-value store'iga saqlaydi va `downloadUrl` qaytaradi — biz uni yuklab olamiz.

Narx (aktor sahifasi bo'yicha, daqiqasiga): MP3 $0.010, 360p $0.010,
480p $0.015, 720p $0.020; har bir video kamida 1 daqiqa. Pullik
"residential fallback" O'CHIQ ("disabled").

Xavfsizlik chegaralari:
  * har bir ishga tushirish uchun maksimal summa (maxTotalChargeUsd) —
    juda uzun video hisobni yeb qo'ymasin;
  * kunlik ishga tushirishlar soni chegarasi.

Railway Variables:
  YT_APIFY=0                  — butunlay o'chirish (standart: yoqiq)
  YT_APIFY_ACTOR              — boshqa aktor (standart marielise.dev~youtube-video-downloader)
  YT_APIFY_QUALITY            — video sifati: 360/480/720 (standart 480)
  YT_APIFY_MAX_USD            — bitta ishga tushirish uchun maksimal $ (standart 0.25)
  YT_APIFY_DAILY_MAX          — kuniga nechta ishga tushirish (standart 150)
"""

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)

APIFY_TOKEN = (os.environ.get("APIFY_TOKEN") or "").strip()
ACTOR = (os.environ.get("YT_APIFY_ACTOR") or "marielise.dev~youtube-video-downloader").strip()
QUALITY = (os.environ.get("YT_APIFY_QUALITY") or "480").strip()
MAX_USD = float(os.environ.get("YT_APIFY_MAX_USD") or "0.25")
DAILY_MAX = int(os.environ.get("YT_APIFY_DAILY_MAX") or "150")
RUN_TIMEOUT = int(os.environ.get("YT_APIFY_TIMEOUT") or "180")

_lock = threading.Lock()
_day = ""
_count = 0


class YtApiError(Exception):
    pass


def enabled() -> bool:
    return bool(APIFY_TOKEN) and os.environ.get("YT_APIFY", "1").strip() != "0"


def _take_quota() -> None:
    global _day, _count
    with _lock:
        today = time.strftime("%Y-%m-%d")
        if today != _day:
            _day, _count = today, 0
        if _count >= DAILY_MAX:
            raise YtApiError(f"kunlik chegara ({DAILY_MAX}) tugadi")
        _count += 1


def _to_seconds(v) -> int:
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str) and v:
        parts = [p for p in v.strip().split(":") if p.isdigit()]
        if parts and len(parts) == len(v.strip().split(":")):
            sec = 0
            for p in parts:
                sec = sec * 60 + int(p)
            return sec
        if v.strip().isdigit():
            return int(v.strip())
    return 0


def download(url: str, out_dir: str, audio: bool = False, max_mb: int = 50,
             quality: str = "", max_usd: float = 0.0) -> dict:
    """Bloklaydigan (thread ichida chaqiriladi). Fayl yo'li va ma'lumotlarni
    qaytaradi: {path, title, uploader, duration}. Xato bo'lsa YtApiError."""
    if not enabled():
        raise YtApiError("o'chiq")
    _take_quota()
    body = {
        "urls": [{"url": url}],
        "format": "mp3" if audio else "default",
        "quality": quality or QUALITY,
        "residentialProxyMode": "disabled",
    }
    q = urllib.parse.urlencode({
        "timeout": RUN_TIMEOUT,
        "maxTotalChargeUsd": f"{(max_usd or MAX_USD):.2f}",
    })
    api = f"https://api.apify.com/v2/acts/{ACTOR}/run-sync-get-dataset-items?{q}"
    req = urllib.request.Request(
        api, data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": f"Bearer {APIFY_TOKEN}", "Content-Type": "application/json"},
    )
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=RUN_TIMEOUT + 30) as resp:
            items = json.loads(resp.read().decode() or "[]")
    except urllib.error.HTTPError as e:
        raise YtApiError(f"HTTP_{e.code}: {e.read()[:200]!r}")
    except Exception as e:
        raise YtApiError(f"{type(e).__name__}: {e}")
    if not isinstance(items, list) or not items:
        raise YtApiError("bo'sh javob")
    it = items[0]
    if (it.get("status") or "").lower() != "success" or not it.get("downloadUrl"):
        raise YtApiError(f"aktor xatosi: {it.get('errorCode') or ''} {it.get('error') or ''}".strip())
    size = int(it.get("fileSizeBytes") or 0)
    if size and size > max_mb * 1024 * 1024:
        raise YtApiError(f"fayl juda katta ({size // (1024 * 1024)} MB)")

    ext = ".mp3" if audio else ".mp4"
    vid = it.get("videoId") or "yt"
    path = os.path.join(out_dir, f"full_apify_{vid}{ext}")
    dreq = urllib.request.Request(it["downloadUrl"], headers={"Authorization": f"Bearer {APIFY_TOKEN}"})
    limit = max_mb * 1024 * 1024
    got = 0
    try:
        with urllib.request.urlopen(dreq, timeout=120) as r, open(path, "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                got += len(chunk)
                if got > limit:
                    raise YtApiError("fayl juda katta")
                f.write(chunk)
    except YtApiError:
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    except Exception as e:
        raise YtApiError(f"faylni yuklab bo'lmadi: {type(e).__name__}: {e}")
    log.info(f"YT API: {'mp3' if audio else 'video'} olindi ({got // 1024} KB, "
             f"{time.monotonic() - t0:.1f}s, sifat={it.get('deliveredQuality') or it.get('quality')})")
    return {
        "path": path,
        "title": (it.get("title") or "").strip(),
        "uploader": (it.get("uploader") or "").strip(),
        "duration": _to_seconds(it.get("duration")),
    }
