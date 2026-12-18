# -*- coding: utf-8 -*-
"""
QISQA VIDEO YUKLAB OLUVCHI BOT
Instagram Reels, TikTok, YouTube Shorts havolasini yuborsangiz,
bot videoni yuklab olib, to'g'ridan-to'g'ri Telegram'ga jo'natadi.

MUHIM CHEKLOV:
Oddiy Telegram bot orqali yuborilishi mumkin bo'lgan fayl hajmi
50 MB bilan chegaralangan (bu Telegram'ning o'zi qo'ygan chegara,
serverga bog'liq emas). Uzun/katta videolar (masalan to'liq YouTube
videolari) yubora olmaydi, xato xabarini qaytaradi.

Shaxsiy foydalanish uchun mo'ljallangan — boshqalarning kontentini
ruxsatsiz ommaviy tarqatishdan saqlaning.
"""

import asyncio
import base64
import json
import subprocess
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import time
import uuid
from urllib.parse import urlsplit, parse_qsl, urlencode
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher, Router, F
from aiogram.types import Message, FSInputFile, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, InputMediaPhoto, InputMediaVideo
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
import yt_dlp

# /caption rejimi — video/link'ga o'zbekcha titr (hardsub) qo'shadi.
# MUHIM: bu quyidagi `router`dan OLDIN include qilinishi shart (pastdagi
# main() funksiyasiga qarang).
from caption_mode import caption_router

# /clip rejimi — YouTube videodan kerakli vaqt oralig'ini qirqib beradi.
# MUHIM: bu ham `router`dan OLDIN (va caption_router'dan ham oldin) include
# qilinishi shart (pastdagi main() funksiyasiga qarang).
from clip_mode import clip_router

# Musiqa bo'limi — qo'shiq qidirish (MP3) va video/audio'dagi musiqani
# aniqlash (Shazam). MUHIM: `router`dan KEYIN (eng oxirida) include
# qilinadi — u faqat boshqa bo'limlar ushlamagan matn/video/audio'ni oladi.
from music_mode import music_router, find_music_keyboard

# Instagram'ni cookie'siz yuklash — tashqi API (Railway: APIFY_TOKEN).
# Token bo'lmasa o'chiq turadi; xato bersa bot eskicha yt-dlp yo'liga qaytadi.
import ig_api
import yt_api

# Kalit (key) tarqatish — "key" so'ziga navbatdagi kalit; adminlar /addkey bilan qo'shadi.
from keys_mode import keys_router
from wifi_mode import wifi_router, start_wifi_web


class WatermarkStates(StatesGroup):
    # "Videoga Logo qo'yish" tugmasi bosilgandan keyin, FAQAT keyingi bitta
    # video shaxsiy logo bilan qaytadi — shundan keyin holat avtomatik
    # tozalanadi (caption rejimi bilan bir xil, izchil xatti-harakat uchun).
    waiting_video = State()


class OutroStates(StatesGroup):
    # "Videoga Outro qo'shish" tugmasi bosilgandan keyin — foydalanuvchi
    # yuborgan HAR BIR link (video yuklab olinganda) oxiriga saqlangan
    # qisqa outro video avtomatik ulanadi. /start bosilguncha davom etadi
    # (Logo rejimi bilan bir xil xatti-harakat, lekin BIR VAQTNING o'zida
    # faqat bittasi — logo yoki outro — faol bo'lishi mumkin).
    waiting_video = State()

BOT_TOKEN = os.environ["BOT_TOKEN"]

# Faqat /stats buyrug'ini ko'ra oladigan shaxslar (vergul bilan ID kiriting).
# Botning o'zi (video yuklab olish) hammaga ochiq — bu ro'yxatga bog'liq emas.
_owner_ids_raw = os.environ.get("OWNER_CHAT_IDS", "").strip()
OWNER_CHAT_IDS = [int(x.strip()) for x in _owner_ids_raw.split(",") if x.strip()]

# Majburiy obuna: bot ishlatilishi uchun foydalanuvchi shu kanalga a'zo bo'lishi kerak.
# @kanal_username shaklida kiriting (masalan @allsave_channel). Bo'sh qoldirsangiz,
# obuna talab qilinmaydi. MUHIM: bot shu kanalga ADMIN sifatida qo'shilgan bo'lishi shart.
REQUIRED_CHANNEL = os.environ.get("REQUIRED_CHANNEL", "").strip()
BOT_USERNAME_TAG = os.environ.get("BOT_USERNAME_TAG", "@AllSaveUz_Bot").strip()

MAX_TELEGRAM_MB = 50
DB_PATH = os.environ.get("DB_PATH", "users.db")

# Video sifatini pasaytirib, fayl hajmini kichraytiradi — tezroq yuklanadi,
# 50 MB chegarasiga kamroq tegadi. Railway'da MAX_VIDEO_HEIGHT o'zgaruvchisi
# orqali sozlash mumkin (masalan 360, 480, 720). Standart: 480p.
MAX_VIDEO_HEIGHT = os.environ.get("MAX_VIDEO_HEIGHT", "480")  # eski nom (endi ishlatilmaydi)
# Instagram, TikTok va boshqa saytlar uchun sifat chegarasi (videoning KICHIK
# tomoni bo'yicha; 720 = 720p). Railway'da MAX_VIDEO_RES bilan o'zgartirish mumkin.
MAX_VIDEO_RES = (os.environ.get("MAX_VIDEO_RES", "720").strip() or "720")

# Bir vaqtning o'zida nechta video yuklab olish mumkinligini cheklaydi —
# serverning protsessori/tarmog'i tiqilib qolmasligi uchun. Kerak bo'lsa
# Railway'da MAX_CONCURRENT_DOWNLOADS o'zgaruvchisi orqali oshirish/kamaytirish mumkin.
MAX_CONCURRENT_DOWNLOADS = int(os.environ.get("MAX_CONCURRENT_DOWNLOADS", "8"))
download_semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)
# Bitta yuklash (yt-dlp) shundan uzoq davom etsa to'xtatiladi — aks holda
# osilib qolgan yuklashlar navbat joylarini abadiy band qilib, hamma
# foydalanuvchilar "navbatingizni kutmoqdaman" xabarida qolib ketardi.
DOWNLOAD_HARD_TIMEOUT = int(os.environ.get("DOWNLOAD_HARD_TIMEOUT", "240"))
# Butun so'rov (yuklash + qayta ishlash + yuborish) uchun yuqori chegara.
JOB_HARD_TIMEOUT = int(os.environ.get("JOB_HARD_TIMEOUT", "600"))

# YouTube yo'nalishi: YT_PROXY_MODE ("proxy"/"direct") — asosiy yo'l. YouTube
# "Sign in to confirm you're not a bot" desa, bot avtomatik ikkinchi yo'lga
# (proxy <-> to'g'ridan-to'g'ri) o'tadi va YT_ROUTE_FLIP_MIN daqiqa o'shanda
# qoladi. Shunda bir IP bloklansa YouTube yuklash to'xtab qolmaydi.
YT_BOTCHECK_WORDS = ("confirm you're not a bot", "confirm you\u2019re not a bot", "not a bot", "sign in to confirm")
YT_ROUTE_FLIP_SECONDS = int(os.environ.get("YT_ROUTE_FLIP_MIN", "60")) * 60
_yt_flip_until = 0.0


def yt_use_proxy() -> bool:
    if not PROXY_URL:
        return False
    base = os.environ.get("YT_PROXY_MODE", "proxy").strip().lower() != "direct"
    return (not base) if time.monotonic() < _yt_flip_until else base


def yt_is_botcheck(err) -> bool:
    s = str(err).lower()
    return any(w in s for w in YT_BOTCHECK_WORDS)


def yt_report_botcheck() -> bool:
    """Bot-tekshiruvi uchradi: yo'nalishni almashtiradi. Almashtirildi
    (ya'ni qayta urinishga ma'no bor) bo'lsa True."""
    global _yt_flip_until
    if not PROXY_URL:
        return False
    if time.monotonic() < _yt_flip_until:
        _yt_flip_until = 0.0  # ikkinchi yo'l ham bloklangan — asosiyga qaytamiz
        log.warning("YouTube: ikkinchi yo'l ham bot-tekshiruvi berdi, asosiy yo'lga qaytildi")
    else:
        _yt_flip_until = time.monotonic() + YT_ROUTE_FLIP_SECONDS
        log.warning(f"YouTube: bot-tekshiruvi — yo'nalish almashtirildi (proxy={'ha' if yt_use_proxy() else 'yoq'})")
    return True


def yt_apply_route(opts: dict) -> dict:
    if yt_use_proxy():
        opts["proxy"] = PROXY_URL
    else:
        opts.pop("proxy", None)
    return opts


class _JobSlot:
    """download_semaphore'dan bitta joy oladi va uni JOB_HARD_TIMEOUT
    soniyadan keyin ish tugamagan bo'lsa ham MAJBURAN bo'shatadi. Shunda bitta
    osilib qolgan so'rov navbatni abadiy to'sib qo'ya olmaydi."""

    def __init__(self):
        self._released = False
        self._handle = None

    def _release(self, reason: str = ""):
        if self._released:
            return
        self._released = True
        if self._handle:
            self._handle.cancel()
        download_semaphore.release()
        if reason:
            log.warning(f"Navbat joyi majburan bo'shatildi: {reason}")

    async def __aenter__(self):
        await download_semaphore.acquire()
        self._handle = asyncio.get_running_loop().call_later(
            JOB_HARD_TIMEOUT, self._release, f"so'rov {JOB_HARD_TIMEOUT}s dan oshdi")
        return self

    async def __aexit__(self, *exc):
        self._release()
        return False

# Instagram — proxy, yt-dlp versiyasi va cookie barchasi sog'lom bo'lsa ham,
# bitta cookie/akkaunt sessiyasiga bir vaqtning o'zida ko'p (ketma-ket, tez)
# so'rov yuborilsa, Instagram buni avtomatlashtirilgan faoliyat deb hisoblab
# ba'zi so'rovlarga BO'SH javob qaytaradi ("Failed to parse JSON" xatosi shu
# sababdan chiqadi). Shuning uchun Instagram so'rovlari orasida — nechta
# foydalanuvchi bir vaqtda so'ragan bo'lishidan qat'i nazar — kamida
# IG_MIN_INTERVAL_SECONDS soniya oraliq saqlanadi (Railway'da shu nom bilan
# o'zgaruvchi qo'shib sozlash mumkin).
IG_MIN_INTERVAL_SECONDS = float(os.environ.get("IG_MIN_INTERVAL_SECONDS", "3"))
_ig_rate_lock = asyncio.Lock()
_ig_last_request_ts = 0.0


async def _throttle_instagram():
    """Instagram'ga yuboriladigan so'rovlar orasida minimal vaqt oralig'ini
    ta'minlaydi (yuklab olishning o'zini emas, faqat so'rov boshlanishini
    kechiktiradi) — akkaunt sessiyasini haddan tashqari tez-tez so'rovlardan
    asraydi."""
    global _ig_last_request_ts
    async with _ig_rate_lock:
        now = asyncio.get_event_loop().time()
        wait = _ig_last_request_ts + IG_MIN_INTERVAL_SECONDS - now
        if wait > 0:
            await asyncio.sleep(wait)
        _ig_last_request_ts = asyncio.get_event_loop().time()


# Instagram cookie sessiyasi "eskirib" (yoki rate-limit'ga uchrab) qolganda
# foydalanuvchilar xato xabarini ko'radi, lekin bot egasi buni faqat kimdir
# shikoyat qilgandan keyin bilib qoladi. Shuning uchun — xuddi shunday xato
# chiqqanda — bot egasiga (OWNER_CHAT_IDS) AVTOMATIK ogohlantirish yuboriladi,
# "/setcookies_ig orqali cookie'ni yangilang" degan taklif bilan. Spam
# bo'lmasligi uchun bu ogohlantirish kamida IG_COOKIE_ALERT_COOLDOWN soniyada
# bir marta (standart: 6 soat) yuboriladi.
IG_COOKIE_ALERT_COOLDOWN = float(os.environ.get("IG_COOKIE_ALERT_COOLDOWN_SECONDS", str(6 * 3600)))
_ig_cookie_alert_lock = asyncio.Lock()
_ig_last_cookie_alert_ts = 0.0
# Endi Apify bor — cookie majburiy emas, shuning uchun ogohlantirish standart
# holatda O'CHIQ. Qayta yoqish: Railway Variables -> IG_COOKIE_ALERTS=1.
IG_COOKIE_ALERTS_ON = os.environ.get("IG_COOKIE_ALERTS", "0").strip() == "1"


async def _maybe_alert_owner_ig_cookie_issue(bot: Bot, err_text: str):
    """Instagram "login_required"/rate-limit xatosi chiqqanda chaqiriladi.
    Cooldown oralig'i o'tgan bo'lsa, OWNER_CHAT_IDS'dagi barcha shaxslarga
    bitta xabar yuboradi. Xabar yuborishning o'zi xato bersa (masalan bot
    o'sha foydalanuvchi bilan hali /start bosmagan), jim o'tkazib yuboriladi —
    bu asosiy oqimni (foydalanuvchiga javob berishni) to'xtatmasligi kerak."""
    global _ig_last_cookie_alert_ts
    if not IG_COOKIE_ALERTS_ON or not OWNER_CHAT_IDS:
        return
    async with _ig_cookie_alert_lock:
        now = asyncio.get_event_loop().time()
        if now - _ig_last_cookie_alert_ts < IG_COOKIE_ALERT_COOLDOWN:
            return
        _ig_last_cookie_alert_ts = now

    alert_text = (
        "⚠️ Instagram cookie sessiyasi muammoga uchragan bo'lishi mumkin "
        "(login/rate-limit xatosi chiqdi).\n\n"
        f"Texnik tafsilot: {err_text[:300]}\n\n"
        "Iltimos, /setcookies_ig orqali yangi cookies.txt yuboring."
    )
    for owner_id in OWNER_CHAT_IDS:
        try:
            await bot.send_message(chat_id=owner_id, text=alert_text)
        except Exception as e:
            log.warning(f"Bot egasiga IG cookie ogohlantirishini yuborishda xato (o'tkazib yuborildi): {e}")

# Doimiy (Railway Volume'dagi) papka — DB_PATH bilan bir xil joyda, shuning
# uchun qayta deploy/restart'da fayllar YO'QOLMAYDI.
PERSIST_DIR = os.path.dirname(DB_PATH) or "."


def _find_existing_persist_file(name: str) -> str:
    p = os.path.join(PERSIST_DIR, name)
    return p if os.path.exists(p) else None


# Instagram Stories kabi ba'zi kontentni yuklash uchun "cookies" (sessiya) kerak
# bo'lishi mumkin. Botga to'g'ridan-to'g'ri /setcookies_ig orqali yangi
# cookies.txt yuborib, uni istalgan vaqt yangilash mumkin (Railway Variables'ga
# kirish shart emas). IG_COOKIES_B64 — FAQAT birinchi marta (hali hech qanday
# fayl saqlanmagan bo'lsa) boshlang'ich qiymat sifatida ishlatiladi.
IG_COOKIES_FILE = _find_existing_persist_file("ig_cookies.txt")
if not IG_COOKIES_FILE:
    _ig_cookies_b64 = os.environ.get("IG_COOKIES_B64", "").strip()
    if _ig_cookies_b64:
        try:
            os.makedirs(PERSIST_DIR, exist_ok=True)
            _cookies_path = os.path.join(PERSIST_DIR, "ig_cookies.txt")
            with open(_cookies_path, "wb") as _f:
                _f.write(base64.b64decode(_ig_cookies_b64))
            IG_COOKIES_FILE = _cookies_path
        except Exception as _e:
            logging.getLogger("video-bot").warning(f"IG_COOKIES_B64'ni o'qishda xato: {_e}")

# YouTube "Sign in to confirm you're not a bot" tekshiruvini chetlab o'tish
# uchun ham xuddi shunday cookies kerak bo'lishi mumkin. Botga /setcookies_yt
# orqali yangilanadi. YT_COOKIES_B64 — faqat boshlang'ich qiymat.
YT_COOKIES_FILE = _find_existing_persist_file("yt_cookies.txt")
if not YT_COOKIES_FILE:
    _yt_cookies_b64 = os.environ.get("YT_COOKIES_B64", "").strip()
    if _yt_cookies_b64:
        try:
            os.makedirs(PERSIST_DIR, exist_ok=True)
            _yt_cookies_path = os.path.join(PERSIST_DIR, "yt_cookies.txt")
            with open(_yt_cookies_path, "wb") as _f:
                _f.write(base64.b64decode(_yt_cookies_b64))
            YT_COOKIES_FILE = _yt_cookies_path
        except Exception as _e:
            logging.getLogger("video-bot").warning(f"YT_COOKIES_B64'ni o'qishda xato: {_e}")

# YouTube PO Token provider xizmatining (bgutil-ytdlp-pot-provider) ichki
# manzili — Railway'da alohida servis sifatida joylashtiriladi. Masalan:
# "http://bgutil-pot-provider.railway.internal:4416"
POT_PROVIDER_URL = os.environ.get("POT_PROVIDER_URL", "").strip()

# Ixtiyoriy proxy — sozlansa, barcha yt-dlp so'rovlari (video yuklab olish,
# Instagram/YouTube bilan bog'lanish) shu proxy orqali o'tadi. Bu Instagram
# cookie sessiyasining tezroq eskirib qolishining oldini olish uchun foydali
# (statik rezidensial/ISP proxy Instagram'ga "oddiy uy interneti"dek
# ko'rinadi, Railway'ning datacenter IP'sidan farqli). Format:
# "http://user:pass@host:port" yoki "socks5://user:pass@host:port".
# Bo'sh qoldirilsa (standart), hech narsa o'zgarmaydi.
PROXY_URL = os.environ.get("PROXY_URL", "").strip()

# Video'larga pastki-markazga qo'yiladigan animatsion GIF logo (watermark).
# LOGO_PATH — doimiy (Railway Volume'dagi) fayl manzili, DB_PATH bilan bir xil
# papkada saqlanadi, shuning uchun qayta deploy/restart'da HAM YO'QOLMAYDI.
# Botga to'g'ridan-to'g'ri /setlogo orqali yangi GIF yuborib, uni istalgan
# vaqt almashtirish mumkin — Railway Variables'ga qayta kirish shart emas.
# Video'larga pastki-markazga qo'yiladigan animatsion logo (watermark) —
# GIF yoki WEBM (Telegram video-stiker) bo'lishi mumkin. LOGO_DIR — doimiy
# (Railway Volume'dagi) papka, DB_PATH bilan bir xil joyda, shuning uchun
# qayta deploy/restart'da HAM YO'QOLMAYDI. Botga to'g'ridan-to'g'ri /setlogo
# orqali yangi fayl yuborib, uni istalgan vaqt almashtirish mumkin.
LOGO_DIR = os.environ.get("LOGO_DIR", PERSIST_DIR)
USER_LOGOS_DIR = os.path.join(LOGO_DIR, "users")


def _find_existing_logo() -> str:
    """LOGO_DIR ichida logo.gif yoki logo.webm bor-yo'qligini tekshiradi
    (bu — bot egasining ASOSIY/standart logotipi, hech kim shaxsiy logo
    o'rnatmagan bo'lsa ishlatiladi)."""
    for ext in (".webm", ".apng", ".gif"):
        p = os.path.join(LOGO_DIR, f"logo{ext}")
        if os.path.exists(p):
            return p
    return None


def _find_user_logo(user_id: int) -> str:
    """Ma'lum bir foydalanuvchining SHAXSIY logotipini qidiradi."""
    d = os.path.join(USER_LOGOS_DIR, str(user_id))
    for ext in (".webm", ".apng", ".gif"):
        p = os.path.join(d, f"logo{ext}")
        if os.path.exists(p):
            return p
    return None


# Har bir yuklab olingan videoning OXIRIGA ulanadigan qisqa (odatda 5-6
# soniyalik) shaxsiy "outro" video — logo bilan bir xil doimiy (Railway
# Volume'dagi) joyda saqlanadi, shuning uchun qayta deploy/restart'da
# YO'QOLMAYDI. Botga to'g'ridan-to'g'ri /setoutro orqali yangi video
# yuborib, uni istalgan vaqt almashtirish mumkin.
USER_OUTROS_DIR = os.path.join(LOGO_DIR, "outros")


OUTRO_LANDSCAPE = "outro_16x9.mp4"
OUTRO_PORTRAIT = "outro_9x16.mp4"
OUTRO_LEGACY = "outro.mp4"  # eski (yagona) outro — moslik uchun


def _find_user_outro(user_id: int) -> str:
    """Foydalanuvchining SHAXSIY outrolaridan birortasi bormi — bo'lsa
    yo'lini qaytaradi (haqiqiy tanlov _append_outro_sync'da video
    yo'nalishiga qarab bajariladi)."""
    d = os.path.join(USER_OUTROS_DIR, str(user_id))
    for name in (OUTRO_LANDSCAPE, OUTRO_PORTRAIT, OUTRO_LEGACY):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    return None


def _pick_outro_for_orientation(any_outro_path: str, portrait: bool) -> str:
    """Video 9:16 (vertikal) bo'lsa 9:16 outro, aks holda (16:9 yoki
    kvadrat) 16:9 outro. Kerakli turi yo'q bo'lsa — borini ishlatadi."""
    d = os.path.dirname(any_outro_path)
    order = (
        (OUTRO_PORTRAIT, OUTRO_LANDSCAPE, OUTRO_LEGACY)
        if portrait
        else (OUTRO_LANDSCAPE, OUTRO_PORTRAIT, OUTRO_LEGACY)
    )
    for name in order:
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    return any_outro_path


LOGO_GIF_FILE = _find_existing_logo()  # bot egasining standart logotipi

# LOGO_GIF_B64 — ixtiyoriy, FAQAT birinchi marta (hali hech qanday logo
# saqlanmagan bo'lsa) boshlang'ich qiymat sifatida ishlatiladi (GIF sifatida).
if not LOGO_GIF_FILE:
    _logo_gif_b64 = os.environ.get("LOGO_GIF_B64", "").strip()
    if _logo_gif_b64:
        try:
            os.makedirs(LOGO_DIR, exist_ok=True)
            _seed_path = os.path.join(LOGO_DIR, "logo.gif")
            with open(_seed_path, "wb") as _f:
                _f.write(base64.b64decode(_logo_gif_b64))
            LOGO_GIF_FILE = _seed_path
        except Exception as _e:
            logging.getLogger("video-bot").warning(f"LOGO_GIF_B64'ni o'qishda xato: {_e}")

LOGO_POSITIONS = {
    "top_left": "20:20",
    "top_center": "(main_w-overlay_w)/2:20",
    "top_right": "main_w-overlay_w-20:20",
    "center": "(main_w-overlay_w)/2:(main_h-overlay_h)/2",
    "bottom_left": "20:main_h-overlay_h-main_h*0.15",
    "bottom_center": "(main_w-overlay_w)/2:main_h-overlay_h-main_h*0.25",
    "bottom_right": "main_w-overlay_w-20:main_h-overlay_h-main_h*0.15",
}

POSITION_LABELS = {
    "uz": {
        "top_left": "Chap yuqori", "top_center": "Yuqori markaz", "top_right": "O'ng yuqori",
        "center": "Markaz", "bottom_left": "Chap pastki", "bottom_center": "Pastki markaz",
        "bottom_right": "O'ng pastki",
    },
    "ru": {
        "top_left": "Верхний левый", "top_center": "Верхний центр", "top_right": "Верхний правый",
        "center": "Центр", "bottom_left": "Нижний левый", "bottom_center": "Нижний центр",
        "bottom_right": "Нижний правый",
    },
    "en": {
        "top_left": "Top left", "top_center": "Top center", "top_right": "Top right",
        "center": "Center", "bottom_left": "Bottom left", "bottom_center": "Bottom center",
        "bottom_right": "Bottom right",
    },
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("video-bot")

router = Router()


async def safe_edit(msg: Message, text: str, **kwargs):
    """edit_text'ni xavfsiz chaqiradi — agar matn eskisi bilan bir xil bo'lsa
    Telegram beradigan 'message is not modified' xatosini e'tiborsiz qoldiradi,
    boshqa har qanday xatoni esa qayta chiqaradi."""
    try:
        await msg.edit_text(text, **kwargs)
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_seen TEXT,
            lang TEXT,
            logo_position TEXT,
            logo_enabled INTEGER,
            outro_enabled INTEGER,
            caption_enabled INTEGER
        )
    """)
    # Eski bazalarda ba'zi ustunlar bo'lmasligi mumkin — xavfsiz qo'shamiz.
    for col in ("lang", "logo_position", "logo_enabled", "outro_enabled", "caption_enabled"):
        try:
            col_type = "TEXT" if col in ("lang", "logo_position") else "INTEGER"
            conn.execute(f"ALTER TABLE users ADD COLUMN {col} {col_type}")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # ustun allaqachon bor
    return conn


def track_user(user_id: int, username: str):
    conn = db()
    conn.execute(
        "INSERT OR IGNORE INTO users (user_id, username, first_seen) VALUES (?, ?, ?)",
        (user_id, username or "", datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()


# ----------------------------------------------------------------------
# HAVOLA KESHI: bir marta yuborilgan video/rasm Telegram'dagi file_id bilan
# eslab qolinadi. Xuddi shu havola qayta so'ralsa hech narsa yuklab olinmaydi —
# natija bir soniyada ketadi. Logo/outro yoqilgan foydalanuvchilar uchun
# (ularning videosi o'zgartiriladi) kesh ishlatilmaydi.
# ----------------------------------------------------------------------
LINK_CACHE_TTL = int(os.environ.get("LINK_CACHE_DAYS", "30")) * 86400
_TRACK_PARAMS = {"igsh", "igshid", "si", "feature", "fbclid", "share_id", "is_from_webapp",
                 "sender_device", "bqrl", "t", "gclid", "pp", "ab_channel", "app", "ref"}


def _cache_key(url: str) -> str:
    try:
        u = urlsplit(url.strip())
    except Exception:
        return ""
    if u.scheme not in ("http", "https"):
        return ""
    host = (u.netloc or "").lower()
    for pref in ("www.", "m."):
        if host.startswith(pref):
            host = host[len(pref):]
    path = (u.path or "").rstrip("/")
    if host == "instagram.com":
        m = re.search(r"/(?:[A-Za-z0-9_.]+/)?(p|reel|reels|tv)/([A-Za-z0-9_-]+)", path)
        if m:
            return f"instagram.com/{'reel' if m.group(1) in ('reel', 'reels') else m.group(1)}/{m.group(2)}"
        return f"instagram.com{path}"  # story va boshqalar — query'siz
    q = [(k, v) for k, v in parse_qsl(u.query) if k.lower() not in _TRACK_PARAMS and not k.lower().startswith("utm_")]
    return f"{host}{path}" + (("?" + urlencode(q)) if q else "")


def _cache_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS link_cache (
        key TEXT PRIMARY KEY, kind TEXT, file_id TEXT, caption TEXT, created INTEGER)""")
    return conn


def cache_get(url: str):
    key = _cache_key(url)
    if not key:
        return None
    try:
        conn = _cache_conn()
        row = conn.execute("SELECT kind, file_id, caption, created FROM link_cache WHERE key = ?", (key,)).fetchone()
        conn.close()
    except Exception as e:
        log.warning(f"Kesh o'qishda xato: {e}")
        return None
    if not row or time.time() - (row[3] or 0) > LINK_CACHE_TTL:
        return None
    return row[0], row[1], row[2]


def cache_put(url: str, kind: str, file_id: str, caption: str) -> None:
    key = _cache_key(url)
    if not key or not file_id:
        return
    try:
        conn = _cache_conn()
        conn.execute("INSERT OR REPLACE INTO link_cache (key, kind, file_id, caption, created) VALUES (?,?,?,?,?)",
                     (key, kind, file_id, caption, int(time.time())))
        conn.commit()
        conn.close()
    except Exception as e:
        log.warning(f"Kesh yozishda xato: {e}")


def cache_delete(url: str) -> None:
    key = _cache_key(url)
    try:
        conn = _cache_conn()
        conn.execute("DELETE FROM link_cache WHERE key = ?", (key,))
        conn.commit()
        conn.close()
    except Exception:
        pass


def get_user_lang(user_id: int) -> str:
    """Foydalanuvchining saqlangan tilini qaytaradi, yoki None (hali tanlamagan)."""
    conn = db()
    row = conn.execute("SELECT lang FROM users WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return row[0] if row and row[0] else None


def set_user_lang(user_id: int, lang: str):
    conn = db()
    conn.execute("UPDATE users SET lang = ? WHERE user_id = ?", (lang, user_id))
    conn.commit()
    conn.close()


def get_user_logo_position(user_id: int) -> str:
    conn = db()
    row = conn.execute("SELECT logo_position FROM users WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    pos = row[0] if row and row[0] else None
    return pos if pos in LOGO_POSITIONS else "bottom_center"


def set_user_logo_position(user_id: int, position: str):
    conn = db()
    conn.execute("UPDATE users SET logo_position = ? WHERE user_id = ?", (position, user_id))
    conn.commit()
    conn.close()


# Logo va Outro rejimlari endi BIR-BIRIGA BOG'LIQ EMAS, mustaqil yoqiladigan
# doimiy sozlamalar (bazada saqlanadi) — xohlagan foydalanuvchi faqat
# bittasini, xohlagan ikkovini birdan yoqib qo'yishi mumkin. Ular
# ATAYLAB /start bilan o'chmaydi (faqat /logooff, /outrooff yoki mos
# "o'chirish" tugmasi orqali) — bu haqiqiy, doimiy sozlama bo'lishi uchun.

def get_user_logo_enabled(user_id: int) -> bool:
    conn = db()
    row = conn.execute("SELECT logo_enabled FROM users WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return bool(row and row[0])


def set_user_logo_enabled(user_id: int, enabled: bool):
    conn = db()
    conn.execute("UPDATE users SET logo_enabled = ? WHERE user_id = ?", (1 if enabled else 0, user_id))
    conn.commit()
    conn.close()


def get_user_outro_enabled(user_id: int) -> bool:
    conn = db()
    row = conn.execute("SELECT outro_enabled FROM users WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return bool(row and row[0])


def set_user_outro_enabled(user_id: int, enabled: bool):
    conn = db()
    conn.execute("UPDATE users SET outro_enabled = ? WHERE user_id = ?", (1 if enabled else 0, user_id))
    conn.commit()
    conn.close()


# Text/Titr (caption_mode.py) rejimi ham endi Logo/Outro kabi MUSTAQIL,
# doimiy (bazada saqlanadigan) sozlama — ATAYLAB /start bilan o'chmaydi
# (faqat /captionoff yoki mos "o'chirish" tugmasi orqali), shunda
# foydalanuvchi har safar qaytadan yoqishi shart emas.

def get_user_caption_enabled(user_id: int) -> bool:
    conn = db()
    row = conn.execute("SELECT caption_enabled FROM users WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return bool(row and row[0])


def set_user_caption_enabled(user_id: int, enabled: bool):
    conn = db()
    conn.execute("UPDATE users SET caption_enabled = ? WHERE user_id = ?", (1 if enabled else 0, user_id))
    conn.commit()
    conn.close()


def count_users() -> int:
    conn = db()
    n = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    conn.close()
    return n


async def is_subscribed(bot: Bot, user_id: int) -> bool:
    if not REQUIRED_CHANNEL:
        return True  # majburiy obuna sozlanmagan
    try:
        member = await bot.get_chat_member(chat_id=REQUIRED_CHANNEL, user_id=user_id)
        return member.status not in ("left", "kicked")
    except Exception as e:
        log.warning(f"Obuna tekshirishda xato: {e}")
        # Tekshira olmasak, ehtiyot bo'lib "obuna emas" deb hisoblaymiz
        return False


# Standart (asosiy) til — foydalanuvchi hali til tanlamagan bo'lsa shu ishlatiladi.
DEFAULT_LANG = "ru"

# Til tanlash tugmalari tartibi: rus tili birinchi.
LANGUAGES = {"ru": "\U0001F1F7\U0001F1FA Русский", "uz": "\U0001F1FA\U0001F1FF O'zbekcha", "en": "\U0001F1EC\U0001F1E7 English"}

TEXTS = {
    "uz": {
        "choose_lang": "Tilni tanlang / Выберите язык / Choose language:",
        "lang_saved": "\u2705 Til o'zbekcha qilib saqlandi.",
        "start": (
            "\U0001F44B Salom! Men video, rasm va musiqa yuklab beruvchi botman.\n\n"
            "\U0001F195 YANGI! \U0001F3B5 Musiqa bo'limi:\n"
            "• Qo'shiq yoki ijrochi nomini yozing — MP3 qilib yuboraman\n"
            "• Video yoki audio yuboring — undagi qo'shiqni topib beraman\n\n"
            "\U0001F4E5 Quyidagi platformalardan video/rasm havolasini yuboring — "
            "yuklab, sizga jo'nataman:\n\n"
            "\U0001F4F8 Instagram (Reels, postlar, rasmlar)\n"
            "\U0001F3B5 TikTok\n"
            "▶️ YouTube (Shorts va oddiy videolar)\n"
            "\U0001F535 VK\n"
            "\U0001F537 Facebook\n"
            "\u274C Twitter/X\n"
            "\U0001F4CC Pinterest\n"
            "\U0001F47E Twitch (clip'lar)\n"
            "\U0001F536 Reddit\n\n"
            f"(Video hajmi {MAX_TELEGRAM_MB}MB'dan oshmasligi kerak)\n\n"
            "\u2728 Qo'shimcha xizmatlar:\n"
            "\U0001F3A8 Videoga shaxsiy logo (watermark) qo'yish\n"
            "\U0001F4DD Videoga o'zbekcha titr (subtitr) yozish\n"
            "✂️ YouTube videodan kerakli qismni qirqib olish (/clip)\n"
            "\n"
            "Pastdagi tugmalardan foydalaning \U0001F447"
        ),
        "subscribe": (
            "\u26D4 Botdan foydalanish uchun avval quyidagi kanalga a'zo bo'ling, "
            "so'ng \"A'zo bo'ldim, tekshirish\" tugmasini bosing."
        ),
        "btn_channel": "\U0001F4E2 Kanalga o'tish",
        "btn_check": "\u2705 A'zo bo'ldim, tekshirish",
        "subscribed_thanks": "\u2705 Rahmat! Endi videolarni yuborishingiz mumkin.",
        "not_subscribed_yet": "Hali kanalga a'zo bo'lmagansiz.",
        "youtube_unavailable": (
            "\U0001F6E0\uFE0F YouTube hozircha vaqtincha ishlamayapti \u2014 "
            "tez orada tuzatamiz!\n\n"
            "Hozircha Instagram, TikTok, Facebook va boshqa havolalar bilan "
            "urinib ko'rishingiz mumkin \U0001F60A"
        ),
        "downloading": "\u23F3 Video yuklab olinmoqda...",
        "queued": "\u23F3 Hozir juda ko'p odam video yuklamoqda, navbatingizni kutmoqdaman...",
        "not_found": "\u274C Video topilmadi yoki yuklab bo'lmadi. Havola to'g'riligini tekshiring.",
        "too_large": "\u274C Video {size:.1f} MB — bu {max} MB Telegram chegarasidan katta, yubora olmayman.",
        "uploading": "\u2705 Yuklandi, yuborilmoqda...",
        "login_required": (
            "\u274C Bu kontentni yuklab bo'lmadi \u2014 Instagram bunday havolalar uchun "
            "\"tizimga kirgan\" holatni talab qiladi. Agar bu takrorlansa, bot egasiga xabar bering."
        ),
        "private_account": (
            "\U0001F512 Bu profil yopiq (private) \u2014 shu sababli undagi video/rasmni yuklab bo'lmaydi. "
            "Faqat o'sha akkauntga obuna bo'lganlargina uni ko'ra oladi."
        ),
        "generic_error": "\u274C Videoni yuklab bo'lmadi. Havola noto'g'ri, video o'chirilgan yoki maxfiy bo'lishi mumkin.",
        "unexpected_error": "\u274C Xatolik yuz berdi, birozdan keyin qayta urinib ko'ring.",
        "no_personal_logo": (
            "\U0001F4A1 Sizda hali shaxsiy logo sozlanmagan. "
            "/setlogo orqali o'rnatib, keyin qayta urinib ko'ring."
        ),
        "setlogo_prompt": (
            "\U0001F3A8 Yangi (shaxsiy) logo sifatida ishlatiladigan GIF yoki "
            "istalgan turdagi Telegram stikerini (video-stiker yoki animatsion "
            "stiker) hozir menga yuboring.\n\n"
            "(Oddiy yuborsangiz yetarli \u2014 alohida buyruq kerak emas.)\n\n"
            "\u26A0\uFE0F Eski logotipingiz shu yangisi bilan avtomatik "
            "almashtiriladi.\n\n"
            "Shundan keyin menga video HAVOLASI yuborsangiz ham, natija shu logo "
            "bilan qaytadi!"
        ),
        "logo_exists_choice": "\U0001F3A8 Sizda allaqachon shaxsiy logo bor. Nima qilmoqchisiz?",
        "btn_logo_continue": "\u2705 Shu logo bilan davom etish",
        "btn_logo_replace": "\U0001F504 Yangi logo yuklash",
        "btn_logo_off": "\U0001F6AB Logoni o'chirish",
        "setposition_prompt": "\U0001F4CD Logo videoning qaysi qismida chiqsin?",
        "position_changed": "\u2705 Logo joyi o'zgartirildi: {label}",
        "unknown_position": "Noma'lum joy.",
        "tgs_convert_failed": (
            "\u274C Bu stikerni o'girib bo'lmadi. Iltimos, boshqa stiker "
            "sinab ko'ring, yoki https://ezgif.com/tgs-to-gif saytida "
            "GIF'ga o'girib, o'sha GIF'ni yuboring."
        ),
        "logo_saved": (
            "\u2705 <b>Logotip muvaffaqiyatli o'rnatildi!</b>\n\n"
            "Endi bemalol videolarni o'z logoyingiz bilan yuklab olishingiz "
            "mumkin \u2014 menga yuboradigan HAR BIR video (fayl yoki havola) "
            "shu logo bilan avtomatik qaytadi.\n\n"
            "Logoni o'chirish uchun /logooff bosing."
        ),
        "logo_save_error": "\u274C Logo saqlashda xatolik yuz berdi, qayta urinib ko'ring.",
        "logo_removed": "\u2705 Shaxsiy logo o'chirildi. Endi videolar logosiz qaytadi.",
        "no_logo_to_remove": "\U0001F4A1 Sizda hozir o'chiriladigan logo yo'q.",
        "send_video_for_logo": (
            "\u2705 <b>Logo rejimi yoqildi!</b>\n\n"
            "Endi bemalol videolarni o'z logoyingiz bilan yuklab olishingiz "
            "mumkin \u2014 menga yuboradigan HAR BIR video (fayl yoki havola) "
            "shaxsiy logotipingiz bilan avtomatik qaytadi.\n\n"
            "Logoni o'chirish uchun /logooff bosing."
        ),
        "setoutro_prompt": (
            "\U0001F3AC Video HAVOLASINING OXIRIGA avtomatik ulanadigan "
            "qisqa (masalan 5-6 soniyalik) outro videongizni hozir menga "
            "yuboring (oddiy video sifatida).\n\n"
            "\u26A0\uFE0F Eski outro'ngiz shu yangisi bilan avtomatik "
            "almashtiriladi."
        ),
        "outro_exists_choice": "\U0001F3AC Sizda allaqachon shaxsiy outro bor. Nima qilmoqchisiz?",
        "btn_outro_continue": "\u2705 Shu outro bilan davom etish",
        "btn_outro_replace": "\U0001F504 Yangi outro yuklash",
        "btn_outro_off": "\U0001F6AB Outro'ni o'chirish",
        "outro_saved": (
            "\u2705 <b>Outro muvaffaqiyatli o'rnatildi va rejim yoqildi!</b>\n\n"
            "Endi menga yuboradigan HAR BIR video HAVOLASI oxiriga shu outro "
            "avtomatik ulanib qaytadi.\n\n"
            "Outro'ni o'chirish uchun /outrooff bosing."
        ),
        "outro_save_error": "\u274C Outro saqlashda xatolik yuz berdi, qayta urinib ko'ring.",
        "outro_removed": "\u2705 Shaxsiy outro o'chirildi. Endi videolar outrosiz qaytadi.",
        "no_outro_to_remove": "\U0001F4A1 Sizda hozir o'chiriladigan outro yo'q.",
        "send_link_for_outro": (
            "\u2705 <b>Outro rejimi yoqildi!</b>\n\n"
            "Endi menga yuboradigan HAR BIR video HAVOLASI oxiriga shu outro "
            "avtomatik ulanib qaytadi.\n\n"
            "Outro'ni o'chirish uchun /outrooff bosing."
        ),
        "outro_not_video": "\u274C Iltimos, OUTRO sifatida oddiy video (fayl emas, GIF emas) yuboring.",
    },
    "ru": {
        "choose_lang": "Tilni tanlang / Выберите язык / Choose language:",
        "lang_saved": "\u2705 Язык сохранён: русский.",
        "start": (
            "\U0001F44B Привет! Я бот для скачивания видео, фото и музыки.\n\n"
            "\U0001F195 НОВОЕ! \U0001F3B5 Раздел музыки:\n"
            "• Напишите название песни или исполнителя — пришлю MP3\n"
            "• Отправьте видео или аудио — найду песню, которая в нём играет\n\n"
            "\U0001F4E5 Отправьте ссылку на видео/фото с одной из платформ — "
            "скачаю и пришлю вам:\n\n"
            "\U0001F4F8 Instagram (Reels, посты, фото)\n"
            "\U0001F3B5 TikTok\n"
            "▶️ YouTube (Shorts и обычные видео)\n"
            "\U0001F535 VK\n"
            "\U0001F537 Facebook\n"
            "\u274C Twitter/X\n"
            "\U0001F4CC Pinterest\n"
            "\U0001F47E Twitch (клипы)\n"
            "\U0001F536 Reddit\n\n"
            f"(Видео не должно превышать {MAX_TELEGRAM_MB}МБ)\n\n"
            "\u2728 Дополнительные услуги:\n"
            "\U0001F3A8 Добавление личного логотипа (водяного знака) на видео\n"
            "\U0001F4DD Добавление узбекских субтитров на видео\n"
            "✂️ Вырезка нужного фрагмента из видео YouTube (/clip)\n"
            "\n"
            "Используйте кнопки ниже \U0001F447"
        ),
        "subscribe": (
            "\u26D4 Чтобы пользоваться ботом, сначала подпишитесь на канал ниже, "
            "затем нажмите \"Я подписался, проверить\"."
        ),
        "btn_channel": "\U0001F4E2 Перейти в канал",
        "btn_check": "\u2705 Я подписался, проверить",
        "subscribed_thanks": "\u2705 Спасибо! Теперь можете отправлять видео.",
        "not_subscribed_yet": "Вы ещё не подписаны на канал.",
        "youtube_unavailable": (
            "\U0001F6E0\uFE0F YouTube временно не работает \u2014 "
            "скоро исправим!\n\n"
            "А пока можете попробовать ссылки с Instagram, TikTok, Facebook "
            "и других платформ \U0001F60A"
        ),
        "downloading": "\u23F3 Скачиваю видео...",
        "queued": "\u23F3 Сейчас много людей скачивают видео, жду своей очереди...",
        "not_found": "\u274C Видео не найдено или не удалось скачать. Проверьте ссылку.",
        "too_large": "\u274C Видео {size:.1f} МБ — это больше лимита Telegram в {max} МБ, не могу отправить.",
        "uploading": "\u2705 Скачано, отправляю...",
        "login_required": (
            "\u274C Не удалось скачать этот контент \u2014 Instagram требует "
            "\"авторизации\" для таких ссылок. Если это повторяется, сообщите владельцу бота."
        ),
        "private_account": (
            "\U0001F512 Этот профиль закрытый (приватный) \u2014 поэтому видео/фото скачать нельзя. "
            "Увидеть его могут только подписчики этого аккаунта."
        ),
        "generic_error": "\u274C Не удалось скачать видео. Ссылка неверна, видео удалено или приватно.",
        "unexpected_error": "\u274C Произошла ошибка, попробуйте ещё раз чуть позже.",
        "no_personal_logo": (
            "\U0001F4A1 У вас ещё не настроен личный логотип. "
            "Настройте через /setlogo и попробуйте снова."
        ),
        "setlogo_prompt": (
            "\U0001F3A8 Отправьте мне GIF или любой стикер Telegram "
            "(видео-стикер или анимированный стикер), который будет "
            "использоваться как ваш личный логотип.\n\n"
            "(Просто отправьте — отдельная команда не нужна.)\n\n"
            "\u26A0\uFE0F Ваш старый логотип будет автоматически заменён новым.\n\n"
            "После этого, если вы отправите мне ССЫЛКУ на видео, результат "
            "тоже вернётся с этим логотипом!"
        ),
        "logo_exists_choice": "\U0001F3A8 У вас уже есть личный логотип. Что хотите сделать?",
        "btn_logo_continue": "\u2705 Продолжить с этим логотипом",
        "btn_logo_replace": "\U0001F504 Загрузить новый логотип",
        "btn_logo_off": "\U0001F6AB Удалить логотип",
        "setposition_prompt": "\U0001F4CD В какой части видео должен появляться логотип?",
        "position_changed": "\u2705 Позиция логотипа изменена: {label}",
        "unknown_position": "Неизвестная позиция.",
        "tgs_convert_failed": (
            "\u274C Не удалось конвертировать этот стикер. Попробуйте другой "
            "стикер, или конвертируйте его в GIF на https://ezgif.com/tgs-to-gif "
            "и отправьте этот GIF."
        ),
        "logo_saved": (
            "\u2705 <b>Логотип успешно установлен!</b>\n\n"
            "Теперь можете свободно скачивать видео со своим логотипом \u2014 "
            "КАЖДОЕ видео (файл или ссылка), которое вы мне отправите, будет "
            "автоматически возвращаться с этим логотипом.\n\n"
            "Чтобы удалить логотип, нажмите /logooff."
        ),
        "logo_save_error": "\u274C Ошибка при сохранении логотипа, попробуйте ещё раз.",
        "logo_removed": "\u2705 Личный логотип удалён. Теперь видео будут без логотипа.",
        "no_logo_to_remove": "\U0001F4A1 У вас сейчас нет логотипа для удаления.",
        "send_video_for_logo": (
            "\u2705 <b>Режим логотипа включён!</b>\n\n"
            "Теперь можете свободно скачивать видео со своим логотипом \u2014 "
            "КАЖДОЕ видео (файл или ссылка), которое вы мне отправите, будет "
            "автоматически возвращаться с вашим личным логотипом.\n\n"
            "Чтобы удалить логотип, нажмите /logooff."
        ),
        "setoutro_prompt": (
            "\U0001F3AC Пришлите мне сейчас короткое (например 5-6 секунд) "
            "outro-видео, которое будет автоматически добавляться в КОНЕЦ "
            "каждого скачанного по ссылке видео (обычным видео-файлом).\n\n"
            "\u26A0\uFE0F Ваш старый outro будет автоматически заменён новым."
        ),
        "outro_exists_choice": "\U0001F3AC У вас уже есть личный outro. Что хотите сделать?",
        "btn_outro_continue": "\u2705 Продолжить с этим outro",
        "btn_outro_replace": "\U0001F504 Загрузить новый outro",
        "btn_outro_off": "\U0001F6AB Удалить outro",
        "outro_saved": (
            "\u2705 <b>Outro успешно сохранён, режим включён!</b>\n\n"
            "Теперь КАЖДАЯ ссылка на видео, которую вы мне отправите, будет "
            "возвращаться с этим outro в конце.\n\n"
            "Чтобы удалить outro, нажмите /outrooff."
        ),
        "outro_save_error": "\u274C Ошибка при сохранении outro, попробуйте ещё раз.",
        "outro_removed": "\u2705 Личный outro удалён. Теперь видео будут без outro.",
        "no_outro_to_remove": "\U0001F4A1 У вас сейчас нет outro для удаления.",
        "send_link_for_outro": (
            "\u2705 <b>Режим outro включён!</b>\n\n"
            "Теперь КАЖДАЯ ссылка на видео, которую вы мне отправите, будет "
            "возвращаться с этим outro в конце.\n\n"
            "Чтобы удалить outro, нажмите /outrooff."
        ),
        "outro_not_video": "\u274C Пожалуйста, пришлите OUTRO обычным видео (не файлом, не GIF).",
    },
    "en": {
        "choose_lang": "Tilni tanlang / Выберите язык / Choose language:",
        "lang_saved": "\u2705 Language set to English.",
        "start": (
            "\U0001F44B Hi! I'm a bot for downloading videos, photos and music.\n\n"
            "\U0001F195 NEW! \U0001F3B5 Music section:\n"
            "• Type a song or artist name — I'll send you the MP3\n"
            "• Send a video or audio — I'll find the song playing in it\n\n"
            "\U0001F4E5 Send me a video/photo link from one of these platforms "
            "and I'll download it for you:\n\n"
            "\U0001F4F8 Instagram (Reels, posts, photos)\n"
            "\U0001F3B5 TikTok\n"
            "▶️ YouTube (Shorts and regular videos)\n"
            "\U0001F535 VK\n"
            "\U0001F537 Facebook\n"
            "\u274C Twitter/X\n"
            "\U0001F4CC Pinterest\n"
            "\U0001F47E Twitch (clips)\n"
            "\U0001F536 Reddit\n\n"
            f"(Videos must be under {MAX_TELEGRAM_MB}MB)\n\n"
            "\u2728 Additional services:\n"
            "\U0001F3A8 Add your personal logo (watermark) to videos\n"
            "\U0001F4DD Add Uzbek subtitles to videos\n"
            "✂️ Cut a part of a YouTube video (/clip)\n"
            "\n"
            "Use the buttons below \U0001F447"
        ),
        "subscribe": (
            "\u26D4 To use this bot, please first subscribe to the channel below, "
            "then tap \"I've subscribed, check\"."
        ),
        "btn_channel": "\U0001F4E2 Go to channel",
        "btn_check": "\u2705 I've subscribed, check",
        "subscribed_thanks": "\u2705 Thanks! You can now send videos.",
        "not_subscribed_yet": "You haven't subscribed to the channel yet.",
        "youtube_unavailable": (
            "\U0001F6E0\uFE0F YouTube is temporarily unavailable \u2014 "
            "we'll fix it soon!\n\n"
            "For now, try links from Instagram, TikTok, Facebook and other "
            "platforms \U0001F60A"
        ),
        "downloading": "\u23F3 Downloading video...",
        "queued": "\u23F3 Lots of people are downloading right now, waiting for your turn...",
        "not_found": "\u274C Video not found or couldn't be downloaded. Please check the link.",
        "too_large": "\u274C The video is {size:.1f} MB — that's over Telegram's {max} MB limit, I can't send it.",
        "uploading": "\u2705 Downloaded, sending...",
        "login_required": (
            "\u274C Couldn't download this content \u2014 Instagram requires a "
            "\"logged in\" session for such links. If this keeps happening, contact the bot owner."
        ),
        "private_account": (
            "\U0001F512 This profile is private \u2014 so its video/photo can't be downloaded. "
            "Only that account's followers can see it."
        ),
        "generic_error": "\u274C Couldn't download the video. The link may be wrong, or the video deleted/private.",
        "unexpected_error": "\u274C Something went wrong, please try again in a moment.",
        "no_personal_logo": (
            "\U0001F4A1 You haven't set up a personal logo yet. "
            "Set one up with /setlogo and try again."
        ),
        "setlogo_prompt": (
            "\U0001F3A8 Send me a GIF or any Telegram sticker (video sticker "
            "or animated sticker) to use as your personal logo.\n\n"
            "(Just send it \u2014 no separate command needed.)\n\n"
            "\u26A0\uFE0F Your old logo will be automatically replaced by the new one.\n\n"
            "After that, if you send me a video LINK too, the result will "
            "come back with this logo!"
        ),
        "logo_exists_choice": "\U0001F3A8 You already have a personal logo. What would you like to do?",
        "btn_logo_continue": "\u2705 Continue with this logo",
        "btn_logo_replace": "\U0001F504 Upload a new logo",
        "btn_logo_off": "\U0001F6AB Remove logo",
        "setposition_prompt": "\U0001F4CD Where on the video should the logo appear?",
        "position_changed": "\u2705 Logo position changed: {label}",
        "unknown_position": "Unknown position.",
        "tgs_convert_failed": (
            "\u274C Couldn't convert this sticker. Try a different sticker, "
            "or convert it to GIF at https://ezgif.com/tgs-to-gif and send "
            "that GIF instead."
        ),
        "logo_saved": (
            "\u2705 <b>Logo successfully set!</b>\n\n"
            "You can now freely download videos with your own logo \u2014 "
            "EVERY video (file or link) you send me will automatically come "
            "back with this logo.\n\n"
            "To return to the normal (no logo) mode, press /start."
        ),
        "logo_save_error": "\u274C Error saving the logo, please try again.",
        "logo_removed": "\u2705 Personal logo removed. Videos will now come back without a logo.",
        "no_logo_to_remove": "\U0001F4A1 You don't have a logo set up to remove right now.",
        "send_video_for_logo": (
            "\u2705 <b>Logo mode is on!</b>\n\n"
            "You can now freely download videos with your own logo \u2014 "
            "EVERY video (file or link) you send me will automatically come "
            "back with your personal logo.\n\n"
            "To remove the logo, use /logooff."
        ),
        "setoutro_prompt": (
            "\U0001F3AC Send me your short (e.g. 5-6 second) outro video now \u2014 "
            "it will be automatically appended to the END of every video you "
            "download by link (send it as a regular video).\n\n"
            "\u26A0\uFE0F Your old outro will be automatically replaced by this new one."
        ),
        "outro_exists_choice": "\U0001F3AC You already have a personal outro. What would you like to do?",
        "btn_outro_continue": "\u2705 Continue with this outro",
        "btn_outro_replace": "\U0001F504 Upload a new outro",
        "btn_outro_off": "\U0001F6AB Remove outro",
        "outro_saved": (
            "\u2705 <b>Outro saved and mode is on!</b>\n\n"
            "Now EVERY video link you send me will come back with this outro "
            "appended at the end.\n\n"
            "To remove the outro, use /outrooff."
        ),
        "outro_save_error": "\u274C Something went wrong saving the outro, please try again.",
        "outro_removed": "\u2705 Personal outro removed. Videos will now come back without an outro.",
        "no_outro_to_remove": "\U0001F4A1 You don't have an outro set up to remove right now.",
        "send_link_for_outro": (
            "\u2705 <b>Outro mode is on!</b>\n\n"
            "Now EVERY video link you send me will come back with this outro "
            "appended at the end.\n\n"
            "To remove the outro, use /outrooff."
        ),
        "outro_not_video": "\u274C Please send the OUTRO as a regular video (not a file, not a GIF).",
    },
}


def t(key: str, lang: str) -> str:
    lang = lang if lang in TEXTS else DEFAULT_LANG
    return TEXTS[lang].get(key, TEXTS["uz"].get(key, ""))


def language_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=f"setlang:{code}")]
        for code, label in LANGUAGES.items()
    ])


def subscribe_keyboard(lang: str = DEFAULT_LANG) -> InlineKeyboardMarkup:
    channel_url = f"https://t.me/{REQUIRED_CHANNEL.lstrip('@')}"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t("btn_channel", lang), url=channel_url)],
        [InlineKeyboardButton(text=t("btn_check", lang), callback_data="check_sub")],
    ])


MAIN_MENU_LABELS = {
    "uz": {"logo": "\U0001F3A8 Videoga Logo qo'yish", "outro": "\U0001F3AC Videoga Outro qo'shish", "caption": "\U0001F4DD Videoga Text qo'yish", "clip": "✂️ YouTube'dan qirqib olish", "music": "\U0001F3B5 Musiqa qidirish", "lang": "\U0001F310 Til"},
    "ru": {"logo": "\U0001F3A8 Добавить логотип на видео", "outro": "\U0001F3AC Добавить outro к видео", "caption": "\U0001F4DD Добавить текст на видео", "clip": "✂️ Вырезать фрагмент из YouTube", "music": "\U0001F3B5 Поиск музыки", "lang": "\U0001F310 Язык"},
    "en": {"logo": "\U0001F3A8 Add logo to video", "outro": "\U0001F3AC Add outro to video", "caption": "\U0001F4DD Add text to video", "clip": "✂️ Cut a clip from YouTube", "music": "\U0001F3B5 Music search", "lang": "\U0001F310 Language"},
}


def main_menu_keyboard(lang: str) -> InlineKeyboardMarkup:
    labels = MAIN_MENU_LABELS.get(lang, MAIN_MENU_LABELS[DEFAULT_LANG])
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=labels["logo"], callback_data="start_setlogo")],
        [InlineKeyboardButton(text=labels["outro"], callback_data="start_setoutro")],
        [InlineKeyboardButton(text=labels["caption"], callback_data="mode_caption")],
        [InlineKeyboardButton(text=labels["clip"], callback_data="mode_clip")],
        [InlineKeyboardButton(text=labels["music"], callback_data="mode_music")],
        [InlineKeyboardButton(text=labels["lang"], callback_data="start_til")],
    ])


def logo_choice_keyboard(lang: str) -> InlineKeyboardMarkup:
    """Foydalanuvchida allaqachon shaxsiy logo bo'lganda ko'rsatiladi —
    mavjud logo bilan davom etish, uni yangisiga almashtirish, yoki
    butunlay o'chirish o'rtasida tanlov beradi."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t("btn_logo_continue", lang), callback_data="logo_continue")],
        [InlineKeyboardButton(text=t("btn_logo_replace", lang), callback_data="logo_replace")],
        [InlineKeyboardButton(text=t("btn_logo_off", lang), callback_data="logo_off")],
    ])


def outro_choice_keyboard(lang: str) -> InlineKeyboardMarkup:
    """Foydalanuvchida allaqachon shaxsiy outro bo'lganda ko'rsatiladi —
    logo_choice_keyboard bilan bir xil mantiq, outro uchun."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t("btn_outro_continue", lang), callback_data="outro_continue")],
        [InlineKeyboardButton(text=t("btn_outro_replace", lang), callback_data="outro_replace")],
        [InlineKeyboardButton(text=t("btn_outro_off", lang), callback_data="outro_off")],
    ])


@router.message(F.text == "/start")
async def cmd_start(message: Message, bot: Bot, state: FSMContext):
    # Har safar /start bosilganda, vaqtinchalik FSM holatlari (masalan
    # /setlogo GIF kutish jarayoni) tozalanadi. MUHIM: Logo/Outro/Titr
    # YOQILGAN/O'CHIRILGAN holati FSM'da EMAS, bazada saqlanadi — shuning
    # uchun bular /start bosilganda O'CHIB QOLMAYDI (faqat tegishli
    # /logooff, /outrooff, /captionoff orqali o'chadi).
    await state.clear()

    track_user(message.from_user.id, message.from_user.username)
    lang = get_user_lang(message.from_user.id)
    if not lang:
        # Yangi foydalanuvchi — til tanlash oynasisiz darhol asosiy til
        # (rus tili) o'rnatiladi. Xohlasa keyin "🌐 Til" tugmasi / /til
        # orqali o'zgartiradi. Eski foydalanuvchilarning tanlovi o'zgarmaydi.
        lang = DEFAULT_LANG
        set_user_lang(message.from_user.id, lang)
    if not await is_subscribed(bot, message.from_user.id):
        await message.answer(t("subscribe", lang), reply_markup=subscribe_keyboard(lang))
        return
    await message.answer(t("start", lang), reply_markup=main_menu_keyboard(lang))


@router.message(F.text == "/til")
async def cmd_til(message: Message):
    await message.answer(TEXTS["uz"]["choose_lang"], reply_markup=language_keyboard())


@router.callback_query(F.data.startswith("setlang:"))
async def cb_set_lang(callback: CallbackQuery, bot: Bot):
    lang = callback.data.split(":", 1)[1]
    if lang not in TEXTS:
        await callback.answer()
        return
    set_user_lang(callback.from_user.id, lang)
    await safe_edit(callback.message, t("lang_saved", lang))
    await callback.answer()
    if not await is_subscribed(bot, callback.from_user.id):
        await callback.message.answer(t("subscribe", lang), reply_markup=subscribe_keyboard(lang))
    else:
        # Bosh menyu tugmalari bilan — aks holda yangi foydalanuvchi til
        # tanlagandan keyin menyuni ko'rmay qolardi.
        await callback.message.answer(t("start", lang), reply_markup=main_menu_keyboard(lang))


@router.message(F.text == "/apify")
async def cmd_apify(message: Message):
    """Faqat adminlar: Apify (Instagram API) kreditidan qancha ishlatilgani."""
    if message.from_user.id not in OWNER_CHAT_IDS:
        return
    if not ig_api.enabled():
        await message.answer("Apify ulanmagan: Railway → Variables → APIFY_TOKEN qo'shilmagan.")
        return
    try:
        await message.answer(ig_api.format_usage(await ig_api.get_usage()))
    except Exception as e:
        await message.answer(f"Apify hisobini o'qib bo'lmadi: {e}")


@router.message(F.text == "/stats")
async def cmd_stats(message: Message):
    if not OWNER_CHAT_IDS or message.from_user.id not in OWNER_CHAT_IDS:
        return  # sozlanmagan yoki ruxsatsiz — jim turadi
    await message.answer(f"\U0001F465 Botdan foydalangan jami odamlar: {count_users()} kishi")


def parse_broadcast_sections(text: str) -> dict:
    """/xabar matnini tilga bo'lib ajratadi, agar admin UZ:/RU:/EN:
    belgilarini alohida qatorlarda ishlatgan bo'lsa. Aks holda, butun
    matnni HAMMA til uchun bir xil (orqaga moslik) qaytaradi."""
    pattern = re.compile(r"^(UZ|RU|EN):\s*$", re.IGNORECASE | re.MULTILINE)
    matches = list(pattern.finditer(text))
    if not matches:
        whole = text.strip()
        return {"uz": whole, "ru": whole, "en": whole}

    sections = {}
    for i, m in enumerate(matches):
        lang = m.group(1).lower()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        sections[lang] = text[start:end].strip()

    # Belgilanmagan tillar uchun UZ bo'limi (yoki topilgan birinchisi)
    # zaxira sifatida ishlatiladi.
    fallback = sections.get("uz") or next(iter(sections.values()), "")
    for lang in ("uz", "ru", "en"):
        sections.setdefault(lang, fallback)
    return sections


@router.message(F.text.startswith("/xabar"))
async def cmd_broadcast(message: Message, bot: Bot):
    if not OWNER_CHAT_IDS or message.from_user.id not in OWNER_CHAT_IDS:
        return

    parts = message.text.split("\n", 1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer(
            "Foydalanish: birinchi qatorga /xabar deb yozing, Shift+Enter bosib "
            "yangi qatorga o'ting, so'ng matningizni yozib, hammasini BITTA xabar "
            "sifatida yuboring.\n\n"
            "• Bitta til uchun: shunchaki matnni yozing — hammaga bir xil boradi.\n\n"
            "• Har bir tilga ALOHIDA matn (foydalanuvchining saqlangan tiliga "
            "qarab avtomatik tanlanadi) uchun quyidagi formatda yozing:\n\n"
            "UZ:\n<o'zbekcha matn>\n\n"
            "RU:\n<ruscha matn>\n\n"
            "EN:\n<inglizcha matn>"
        )
        return

    sections = parse_broadcast_sections(parts[1])

    conn = db()
    rows = conn.execute("SELECT user_id, lang FROM users").fetchall()
    conn.close()

    if not rows:
        await message.answer("Hali hech kim ro'yxatda yo'q.")
        return

    progress = await message.answer(f"\u23F3 Yuborilmoqda... (0/{len(rows)})")
    sent, failed = 0, 0

    for i, (uid, user_lang) in enumerate(rows, start=1):
        lang = user_lang if user_lang in sections else DEFAULT_LANG
        text_to_send = sections.get(lang) or sections.get(DEFAULT_LANG) or sections.get("uz", "")
        try:
            await bot.send_message(uid, text_to_send)
            sent += 1
        except Exception as e:
            failed += 1
            log.warning(f"Xabar yuborilmadi ({uid}): {e}")
        if i % 25 == 0:
            try:
                await safe_edit(progress, f"\u23F3 Yuborilmoqda... ({i}/{len(rows)})")
            except Exception:
                pass
        await asyncio.sleep(0.05)  # Telegram limitiga urilib qolmaslik uchun

    await safe_edit(
        progress,
        f"\u2705 Tugadi!\nYuborildi: {sent} ta\nYetib bormadi (bloklagan/o'chirgan): {failed} ta"
    )


@router.callback_query(F.data == "check_sub")
async def cb_check_sub(callback: CallbackQuery, bot: Bot):
    lang = get_user_lang(callback.from_user.id) or DEFAULT_LANG
    if await is_subscribed(bot, callback.from_user.id):
        await safe_edit(callback.message, t("subscribed_thanks", lang))
        await callback.answer()
        await callback.message.answer(t("start", lang), reply_markup=main_menu_keyboard(lang))
    else:
        await callback.answer(t("not_subscribed_yet", lang), show_alert=True)


@router.callback_query(F.data == "start_setlogo")
async def cb_start_setlogo(callback: CallbackQuery, state: FSMContext):
    """Asosiy menyudagi '🎨 Videoga Logo qo'yish' tugmasi.

    Agar foydalanuvchida allaqachon shaxsiy logo bo'lsa — mavjud logo
    bilan davom etish yoki yangisiga almashtirish o'rtasida tanlov
    beradi. Agar logo hali sozlanmagan bo'lsa — to'g'ridan-to'g'ri uni
    sozlashni so'raydi."""
    lang = get_user_lang(callback.from_user.id) or DEFAULT_LANG
    await callback.answer()
    if _find_user_logo(callback.from_user.id):
        await callback.message.answer(t("logo_exists_choice", lang), reply_markup=logo_choice_keyboard(lang))
    else:
        _awaiting_logo_from.add(callback.from_user.id)
        await callback.message.answer(t("setlogo_prompt", lang))


def logo_active_keyboard(lang: str) -> InlineKeyboardMarkup:
    """Logo rejimi FAOL bo'lgan paytda ko'rsatiladi — tez o'chirish
    imkoniyati uchun."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t("btn_logo_off", lang), callback_data="logo_off")],
    ])


@router.callback_query(F.data == "logo_continue")
async def cb_logo_continue(callback: CallbackQuery, state: FSMContext):
    """Mavjud logo bilan davom etish tanlandi — logo rejimini yoqadi.
    MUHIM: bu endi Outro rejimidan MUSTAQIL (bazada alohida saqlanadi) —
    ikkalasini istagan kombinatsiyada birga yoqib qo'yish mumkin. FSM
    holati ham (eskisidek) qo'yiladi — bu faqat "video FAYL to'g'ridan-
    to'g'ri yuborilganda" logo qo'llash uchun kerak."""
    lang = get_user_lang(callback.from_user.id) or DEFAULT_LANG
    await callback.answer()
    set_user_logo_enabled(callback.from_user.id, True)
    await state.set_state(WatermarkStates.waiting_video)
    await callback.message.answer(
        t("send_video_for_logo", lang), parse_mode="HTML", reply_markup=logo_active_keyboard(lang)
    )


@router.callback_query(F.data == "logo_replace")
async def cb_logo_replace(callback: CallbackQuery):
    """Yangi logo yuklash tanlandi — eskisi keyingi fayl yuborilganda
    avtomatik almashtiriladi (handle_logo_upload'da)."""
    lang = get_user_lang(callback.from_user.id) or DEFAULT_LANG
    await callback.answer()
    _awaiting_logo_from.add(callback.from_user.id)
    await callback.message.answer(t("setlogo_prompt", lang))


@router.callback_query(F.data == "start_setoutro")
async def cb_start_setoutro(callback: CallbackQuery, state: FSMContext):
    """Asosiy menyudagi '🎬 Videoga Outro qo'shish' tugmasi — logo bilan
    bir xil mantiq (mavjud outro bilan davom etish / almashtirish /
    hali sozlanmagan bo'lsa to'g'ridan-to'g'ri so'rash)."""
    lang = get_user_lang(callback.from_user.id) or DEFAULT_LANG
    await callback.answer()
    if _find_user_outro(callback.from_user.id):
        await callback.message.answer(t("outro_exists_choice", lang), reply_markup=outro_choice_keyboard(lang))
    else:
        _awaiting_outro_from.add(callback.from_user.id)
        await callback.message.answer(t("setoutro_prompt", lang))


def outro_active_keyboard(lang: str) -> InlineKeyboardMarkup:
    """Outro rejimi FAOL bo'lgan paytda ko'rsatiladi — tez o'chirish
    imkoniyati uchun."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t("btn_outro_off", lang), callback_data="outro_off")],
    ])


@router.callback_query(F.data == "outro_continue")
async def cb_outro_continue(callback: CallbackQuery, state: FSMContext):
    """Mavjud outro bilan davom etish tanlandi — outro rejimini yoqadi.
    MUSTAQIL: Logo rejimidan qat'i nazar ishlaydi — ikkalasi birga ham
    yoqilgan bo'lishi mumkin."""
    lang = get_user_lang(callback.from_user.id) or DEFAULT_LANG
    await callback.answer()
    set_user_outro_enabled(callback.from_user.id, True)
    await callback.message.answer(
        t("send_link_for_outro", lang), parse_mode="HTML", reply_markup=outro_active_keyboard(lang)
    )


@router.callback_query(F.data == "outro_replace")
async def cb_outro_replace(callback: CallbackQuery):
    """Yangi outro yuklash tanlandi — eskisi keyingi video yuborilganda
    avtomatik almashtiriladi (handle_outro_upload'da)."""
    lang = get_user_lang(callback.from_user.id) or DEFAULT_LANG
    await callback.answer()
    _awaiting_outro_from.add(callback.from_user.id)
    await callback.message.answer(t("setoutro_prompt", lang))


@router.callback_query(F.data == "start_til")
async def cb_start_til(callback: CallbackQuery):
    """Asosiy menyudagi '🌐 Til' tugmasi — /til bilan bir xil."""
    await callback.answer()
    await callback.message.answer(TEXTS["uz"]["choose_lang"], reply_markup=language_keyboard())


def _download_images_gallery_dl_sync(url: str, output_dir: str) -> list:
    """gallery-dl orqali Instagram rasm(lar)ini (yt-dlp yuklay olmaydigan
    surat post/karusel) yuklab oladi. yt-dlp — video, gallery-dl — rasm
    uchun mos vositalar. Yuklangan rasm fayllari yo'llarini (tartiblangan)
    ro'yxat qilib qaytaradi. Bloklaydigan (sinxron) funksiya — alohida
    threadda ishga tushiriladi."""
    import subprocess

    cmd = ["gallery-dl", "-D", output_dir, "--no-mtime", "--write-metadata"]
    if IG_COOKIES_FILE:
        cmd += ["--cookies", IG_COOKIES_FILE]
    if PROXY_URL:
        cmd += ["--proxy", PROXY_URL]
    cmd.append(url)

    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise RuntimeError(f"gallery-dl xato: {result.stderr[-500:]}")

    image_exts = (".jpg", ".jpeg", ".png", ".webp", ".heic")
    files = []
    for root, _dirs, filenames in os.walk(output_dir):
        for fn in filenames:
            if fn.lower().endswith(image_exts):
                files.append(os.path.join(root, fn))
    files.sort()
    return files


def _extract_gallery_dl_caption(file_path: str) -> str:
    """gallery-dl `--write-metadata` bilan har bir media fayl yoniga
    yozgan `<fayl>.json` metadata faylidan asl post izohini (caption)
    o'qib olishga harakat qiladi. Instagram uchun bu odatda "description"
    yoki "content" kaliti ostida saqlanadi. Topilmasa bo'sh satr qaytaradi."""
    json_path = file_path + ".json"
    if not os.path.exists(json_path):
        return ""
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:
        return ""
    for key in ("description", "content", "caption", "title"):
        val = meta.get(key)
        if val and isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _download_media_gallery_dl_sync(url: str, output_dir: str) -> list:
    """yt-dlp Instagram'dan JSON javobini o'qiy olmay xato bergan hollarda
    (masalan "Failed to parse JSON" / bo'sh javob) zaxira (backup) vosita
    sifatida ishlatiladi — gallery-dl o'zining alohida scraper mexanizmi
    orqali RASM ham, VIDEO ham yuklab olishga urinadi (yt-dlp'dan
    mustaqil, shuning uchun yt-dlp extractori singan joyda ko'pincha
    ishlab ketadi). Yuklangan barcha media fayllar yo'llarini (rasm+video,
    tartiblangan) qaytaradi. Bloklaydigan (sinxron) funksiya."""
    import subprocess

    cmd = ["gallery-dl", "-D", output_dir, "--no-mtime", "--write-metadata"]
    if IG_COOKIES_FILE:
        cmd += ["--cookies", IG_COOKIES_FILE]
    if PROXY_URL:
        cmd += ["--proxy", PROXY_URL]
    cmd.append(url)

    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise RuntimeError(f"gallery-dl xato: {result.stderr[-500:]}")

    media_exts = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".mp4", ".mov", ".webm")
    files = []
    for root, _dirs, filenames in os.walk(output_dir):
        for fn in filenames:
            if fn.lower().endswith(media_exts):
                files.append(os.path.join(root, fn))
    files.sort()
    return files


def _yt_cookie_summary(path) -> str:
    """cookies.txt ichida YouTube kirish cookie'lari bormi (diagnostika)."""
    if not path or not os.path.exists(path):
        return "fayl yo'q"
    try:
        names = set()
        with open(path, "r", errors="ignore") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 7 and not line.startswith("#"):
                    names.add(parts[5])
        key = [n for n in ("SID", "__Secure-3PSID", "LOGIN_INFO", "SAPISID") if n in names]
        joined = ",".join(key) or "YOQ (login qilinmagan!)"
        return f"{len(names)} ta cookie, kirish cookielari: {joined}"
    except Exception as e:
        return f"o'qib bo'lmadi: {e}"


def _download_video_sync(url: str, ydl_opts: dict) -> dict:
    """Bloklaydigan (sinxron) yuklab olish — alohida threadda ishga tushiriladi,
    shunda bot boshqa foydalanuvchilarga bir vaqtda javob bera oladi.
    Video fayli bilan birga asl izohini (caption/description) ham qaytaradi."""
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        # yt-dlp qaysi video kodekni tanlaganini ("format" sozlamamiz
        # avc1/H.264'ni afzal ko'rsa ham, topilmasa boshqasiga o'tishi
        # mumkin) qaytaramiz — shunda keyinchalik ffprobe orqali QAYTA
        # tekshirmasdan, shu yerdan bilib, tezlik uchun keraksiz
        # tekshiruvni o'tkazib yuborish mumkin.
        vcodec = (info.get("vcodec") or "").lower()
        return {
            "path": ydl.prepare_filename(info),
            "title": (info.get("title") or "").strip(),
            "description": (info.get("description") or "").strip(),
            "uploader": (info.get("uploader") or info.get("uploader_id") or "").strip(),
            "vcodec": vcodec,
        }


# Qayta urinish ma'nosiz bo'lgan (doimiy) yt-dlp xatolari belgilari.
PERMANENT_DL_ERROR_PATTERNS = (
    "unsupported url",
    "is not a valid url",
    "private video",
    "video unavailable",
    "this video is unavailable",
    "has been removed",
    "does not exist",
    "no video formats",
    "no video could be found",
    "there is no video in this post",
    "no video found",
    "http error 404",
    "copyright",
)


async def _yt_apify_fallback(url: str, ydl_opts: dict):
    """YouTube botni bloklaganda videoni Apify orqali oladi. Olinmasa None."""
    if not yt_api.enabled():
        return None
    tmpl = ydl_opts.get("outtmpl")
    if isinstance(tmpl, dict):
        tmpl = tmpl.get("default") or next(iter(tmpl.values()), "")
    out_dir = os.path.dirname(tmpl or "") or tempfile.mkdtemp()
    log.info("YouTube: Apify zaxirasi ishga tushdi")
    try:
        r = await asyncio.to_thread(yt_api.download, url, out_dir, False, MAX_TELEGRAM_MB)
    except Exception as ex:
        log.warning(f"YT API ham ishlamadi: {ex}")
        return None
    return {"path": r["path"], "title": r["title"], "description": "",
            "uploader": r["uploader"], "vcodec": ""}


async def _download_with_retry(url: str, ydl_opts: dict, attempts: int = 3) -> dict:
    """Vaqtinchalik tarmoq/bloklanish xatolarida bir necha marta qayta urinadi
    (kutish bilan), doimiy xatolarda (masalan noto'g'ri havola) darhol
    yt_dlp.utils.DownloadError'ni yuqoriga uzatadi.

    Instagram ba'zan bir zumga bo'sh javob (JSON parse xatosi) qaytaradi —
    bu odatda vaqtinchalik bo'ladi, shuning uchun urinishlar sonini oshirib
    va orasidagi kutish vaqtini uzaytirib qo'ydik (3 ta urinish, 4-8-12 soniya).

    Instagram uchun: agar barcha urinishlar COOKIE (login qilingan sessiya)
    bilan muvaffaqiyatsiz bo'lsa va xato aynan "JSON parse" turida bo'lsa —
    bu ko'pincha aynan o'sha sessiya Instagram tomonidan cheklanganini
    anglatadi (akkauntning o'zi emas). Shu holatda oxirgi chora sifatida
    BIR MARTA cookie'siz — anonim, tizimga kirmagan mehmon sifatida —
    urinib ko'ramiz: ochiq (public) postlar ko'pincha anonim so'rovda
    muammosiz yuklanadi, xuddi login talab qilmaydigan boshqa ko'p
    Instagram-downloader botlar singari."""
    last_error = None
    json_error_patterns = ("failed to parse json", "jsondecodeerror", "expecting value")
    for attempt in range(1, attempts + 1):
        try:
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(_download_video_sync, url, ydl_opts), timeout=DOWNLOAD_HARD_TIMEOUT)
            except asyncio.TimeoutError:
                raise yt_dlp.utils.DownloadError(
                    f"ERROR: download timed out after {DOWNLOAD_HARD_TIMEOUT}s (unsupported url)")
        except yt_dlp.utils.DownloadError as e:
            last_error = e
            err_text = str(e).lower()
            if ("youtube.com" in url or "youtu.be" in url) and yt_is_botcheck(e) and not ydl_opts.get("_yt_rerouted"):
                if yt_report_botcheck():
                    ydl_opts["_yt_rerouted"] = True
                    yt_apply_route(ydl_opts)
                    log.info("YouTube: boshqa yo'l bilan qayta urinilmoqda")
                    try:
                        return await asyncio.wait_for(
                            asyncio.to_thread(_download_video_sync, url, ydl_opts), timeout=DOWNLOAD_HARD_TIMEOUT)
                    except asyncio.TimeoutError:
                        raise yt_dlp.utils.DownloadError("ERROR: download timed out (unsupported url)")
                    except yt_dlp.utils.DownloadError as e2:
                        if not yt_is_botcheck(e2):
                            raise
                        e = e2
                # Ikkala yo'l ham bloklangan — Apify zaxirasi (cookie'siz).
                res = await _yt_apify_fallback(url, ydl_opts)
                if res:
                    return res
                raise e
            # Doimiy xatolar (havola noto'g'ri, video yopiq/o'chirilgan, postda
            # video yo'q) — qayta urinish foyda bermaydi, faqat foydalanuvchini
            # 12 soniya kuttirib, yuklash navbatini band qiladi. Darhol
            # yuqoriga uzatamiz (rasm postlari uchun gallery-dl ham shunda
            # tezroq ishga tushadi).
            if any(p in err_text for p in PERMANENT_DL_ERROR_PATTERNS):
                raise
            if attempt < attempts:
                log.warning(f"Yuklashda xato (urinish {attempt}/{attempts}), qayta urinilmoqda: {e}")
                await asyncio.sleep(4 * attempt)
            elif (
                "instagram.com" in url
                and any(p in err_text for p in json_error_patterns + ("http error 400", "bad request"))
            ):
                # "HTTP Error 400" ko'pincha cookie sessiyasi boshqa IP'dan
                # olinib, so'rov proxy IP'sidan ketayotganda chiqadi. Shuning
                # uchun ketma-ket variantlarni sinaymiz:
                #   1) cookie'siz (anonim), proxy bilan
                #   2) cookie bilan, proxy'siz
                variants = []
                if ydl_opts.get("cookiefile"):
                    o = dict(ydl_opts)
                    o.pop("cookiefile", None)
                    variants.append(("anonim (cookie'siz)", o))
                if ydl_opts.get("proxy"):
                    o = dict(ydl_opts)
                    o.pop("proxy", None)
                    variants.append(("proxy'siz", o))
                for label, opts in variants:
                    log.warning(f"Asosiy urinishlar muvaffaqiyatsiz — {label} variant sinab ko'riladi...")
                    try:
                        result = await asyncio.to_thread(_download_video_sync, url, opts)
                        log.info(f"{label} variant MUVAFFAQIYATLI bo'ldi.")
                        return result
                    except yt_dlp.utils.DownloadError as e2:
                        log.warning(f"{label} variant ham muvaffaqiyatsiz: {e2}")
                        last_error = e2
                raise last_error
            else:
                raise
    raise last_error


def _build_caption(result: dict) -> str:
    """Video bilan birga yuboriladigan izohni tayyorlaydi: asl izoh (agar bo'lsa)
    + botning o'z reklamasi. Telegram caption chegarasi (1024 belgi)dan oshmaydi."""
    izoh = result.get("description") or result.get("title") or ""

    footer = f"\n\nBu video {BOT_USERNAME_TAG} orqali yuklab olindi \U0001F4E5"
    max_izoh_len = 1024 - len(footer) - 5  # kichik zaxira

    if izoh and max_izoh_len > 10:
        if len(izoh) > max_izoh_len:
            izoh = izoh[:max_izoh_len].rstrip() + "..."
        body = izoh
    else:
        body = ""

    return (body + footer)[:1024]


IMAGE_CAPTION = (
    f"Ushbu rasm eng sifatli tarzda {BOT_USERNAME_TAG} orqali yuklab olindi \U0001F4F8"
)


async def _send_media_album(bot: Bot, chat_id: int, paths: list, caption: str) -> None:
    """Bir nechta rasm/videoni Telegram albomi qilib yuboradi (10 tadan bo'lib,
    jami 30 tagacha). Izoh birinchi faylga qo'yiladi. Albom Telegram uchun
    juda katta bo'lsa (Request Entity Too Large), fayllar bittadan yuboriladi,
    50 MB dan kattalari tashlab ketiladi — bitta katta fayl butun so'rovni
    yiqitmasin."""
    from aiogram.exceptions import TelegramEntityTooLarge
    video_exts = (".mp4", ".mov", ".webm")
    limit = 49 * 1024 * 1024
    paths = [p for p in paths if os.path.exists(p) and os.path.getsize(p) <= limit][:30]
    if not paths:
        raise RuntimeError("Yuborish uchun mos fayl qolmadi (hammasi juda katta)")
    cap_used = False

    async def _one(p, cap):
        if p.lower().endswith(video_exts):
            await bot.send_video(chat_id=chat_id, video=FSInputFile(p), caption=cap, supports_streaming=True)
        else:
            await bot.send_photo(chat_id=chat_id, photo=FSInputFile(p), caption=cap)

    for i in range(0, len(paths), 10):
        chunk = paths[i:i + 10]
        cap = None if cap_used else caption
        if len(chunk) == 1:
            await _one(chunk[0], cap)
            cap_used = True
            continue
        total = sum(os.path.getsize(p) for p in chunk)
        if total <= limit:
            media = [
                InputMediaVideo(media=FSInputFile(p), supports_streaming=True) if p.lower().endswith(video_exts)
                else InputMediaPhoto(media=FSInputFile(p))
                for p in chunk
            ]
            if cap:
                media[0].caption = cap
            try:
                await bot.send_media_group(chat_id=chat_id, media=media)
                cap_used = True
                continue
            except TelegramEntityTooLarge:
                log.info("Albom juda katta — fayllar bittadan yuboriladi")
        for p in chunk:
            try:
                await _one(p, None if cap_used else caption)
                cap_used = True
            except TelegramEntityTooLarge:
                log.info(f"Fayl juda katta, o'tkazib yuborildi: {os.path.basename(p)}")


def _build_image_caption(izoh: str = "") -> str:
    """Rasm bilan birga yuboriladigan izohni tayyorlaydi: asl post izohi
    (agar topilgan bo'lsa) + botning o'z reklamasi. Izoh topilmasa,
    eskicha umumiy IMAGE_CAPTION qaytariladi. Telegram caption chegarasi
    (1024 belgi)dan oshmaydi."""
    footer = f"\n\nUshbu rasm eng sifatli tarzda {BOT_USERNAME_TAG} orqali yuklab olindi \U0001F4F8"
    izoh = (izoh or "").strip()
    if not izoh:
        return IMAGE_CAPTION

    max_izoh_len = 1024 - len(footer) - 5
    if max_izoh_len <= 10:
        return IMAGE_CAPTION
    if len(izoh) > max_izoh_len:
        izoh = izoh[:max_izoh_len].rstrip() + "..."
    return (izoh + footer)[:1024]


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)))
    except ValueError:
        return default


# Logo videoning LOGO_START_SECONDS-chi soniyasidan chiqa boshlaydi va
# LOGO_SHOW_SECONDS soniya turadi, keyin boshqa chiqmaydi.
LOGO_START_SECONDS = _env_float("LOGO_START_SECONDS", 5.0)
LOGO_SHOW_SECONDS = _env_float("LOGO_SHOW_SECONDS", 9.0)


def _add_watermark_sync(input_path: str, output_path: str, logo_file: str, position: str,
                        youtube: bool = False) -> None:
    """FFmpeg orqali videoga berilgan logo faylni, berilgan pozitsiyada
    qo'yadi. GIF/WEBM butun video davomiyligiga yetguncha aylantiriladi
    (loop). Bloklaydigan (sinxron) funksiya — alohida threadda ishga
    tushiriladi."""
    import subprocess

    xy = LOGO_POSITIONS.get(position, LOGO_POSITIONS["bottom_center"])

    # MUHIM: Telegram video-stikerlari (.webm) VP9 + ALFA (shaffoflik) bilan
    # saqlanadi. ffmpeg'ning standart ichki "vp9" dekoderi alfa kanalni
    # O'QIMAYDI — shaffof joylar QORA to'rtburchak bo'lib chiqadi. Shaffoflikni
    # saqlash uchun .webm'ni "libvpx-vp9" dekoderi bilan o'qish shart.
    logo_decoder = ["-c:v", "libvpx-vp9"] if logo_file.lower().endswith(".webm") else []

    # Logo LOGO_START_SECONDS dan boshlab LOGO_SHOW_SECONDS soniya ko'rinadi
    # (animatsiya o'sha paytdan boshlab qaytadan o'ynaydi), keyin chiqmaydi.
    # Video boshlanish vaqtidan qisqa bo'lsa — logo butun video davomida.
    dur = _probe_duration_sync(input_path)
    T0, S = LOGO_START_SECONDS, LOGO_SHOW_SECONDS
    if S > 0 and dur > T0 + 0.5:
        overlay_graph = (
            f"[logo2]setpts=PTS+{T0:.3f}/TB[logo3];"
            f"[video][logo3]overlay={xy}:enable='between(t,{T0:.3f},{T0 + S:.3f})':shortest=1"
        )
    else:
        overlay_graph = f"[video][logo2]overlay={xy}:shortest=1"

    # Logo o'lchami HAMMA manbalar uchun bir xil NISBIY usulda: videoning
    # (9:16 ga cheklangan) kengligidan LOGO_WIDTH_RATIO (standart 0.5) qismi.
    # Shunda video qaysi o'lchamda (540/720/1080 px) bo'lishidan qat'i
    # nazar logo ko'rinishi bir xil bo'ladi (avval piksel bo'yicha qat'iy
    # bo'lgani uchun tor videolarda logo katta ko'rinardi).
    # YouTube uchun alohida: YT_LOGO_WIDTH_RATIO (bo'lmasa — umumiysi).
    _vw, _vh, _vd = _probe_video_meta_sync(input_path)
    _default = os.environ.get("LOGO_WIDTH_RATIO", "0.5")
    try:
        _ratio = float(os.environ.get("YT_LOGO_WIDTH_RATIO", _default) if youtube else _default)
    except ValueError:
        _ratio = 0.5
    base = min(_vw, _vh * 9 / 16) if (_vw and _vh) else 720
    logo_w = max(int(base * _ratio) // 2 * 2, 16)
    logo_scale_graph = f"[1:v]scale={logo_w}:-2[logo];[0:v]null[video];"

    cmd = [
        "ffmpeg", "-y",
        "-i", input_path,
        "-stream_loop", "-1", *logo_decoder, "-i", logo_file,
        "-filter_complex",
        logo_scale_graph
        # unpremultiply — rlottie ba'zan "premultiplied alpha" bilan chiqaradi
        # (rang qiymatlari shaffoflik bilan oldindan aralashtirilgan), bu esa
        # so'nish paytida QORA rangga "cho'kib" ketishga sabab bo'ladi; shu
        # filtr buni to'g'irlaydi (to'g'ri manbalarga zarar bermaydi).
        + "[logo]format=rgba,unpremultiply=inplace=1[logo2];"
        + overlay_graph,
        # Logo qo'yish videoni QAYTA kodlashni talab qiladi (overlay tufayli),
        # shuning uchun hajm o'sib ketmasligi uchun aniq siqish beramiz.
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
        # Eski telefonlar uchun maksimal mos profil (yuv420p, Main, L4.0)
        "-pix_fmt", "yuv420p", "-profile:v", "main", "-level", "4.0",
        "-c:a", "copy",
        "-movflags", "+faststart",
        output_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if result.returncode != 0 and logo_decoder:
        # libvpx-vp9 dekoderi serverda yo'q bo'lsa — oddiy dekoder bilan
        # (shaffoflik yo'qolishi mumkin, lekin logo baribir qo'yiladi).
        cmd_fallback = [a for i, a in enumerate(cmd)
                        if not (a in ("-c:v",) and cmd[i + 1] == "libvpx-vp9")
                        and a != "libvpx-vp9"]
        log.warning(f"libvpx-vp9 bilan logo qo'yib bo'lmadi, oddiy dekoderga o'tilmoqda: {result.stderr[-200:]}")
        result = subprocess.run(cmd_fallback, capture_output=True, text=True, timeout=180)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg xato: {result.stderr[-500:]}")


def _probe_duration_sync(path: str) -> float:
    """ffprobe orqali fayl davomiyligini (soniyalarda) qaytaradi.
    Aniqlab bo'lmasa 0.0 qaytaradi (xavfsiz zaxira)."""
    import subprocess

    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=15,
        )
        return float(probe.stdout.strip())
    except Exception:
        return 0.0


def _append_outro_sync(input_path: str, output_path: str, outro_file: str) -> None:
    """FFmpeg orqali asosiy videoning OXIRIGA outro videoni ulaydi.
    Outro avval asosiy videoning o'lchamiga (scale2ref) moslashtiriladi
    (ikkalasi turli o'lcham/nisbatda bo'lsa ham), audio formatlari ham
    bir xillashtiriladi, so'ng ikkalasi ORASIDA QORAYIB-OQARISH (fade to
    black) effekti bilan ulanadi: asosiy video oxiri sekin qorayadi, so'ng
    outro sekin oqarib ochiladi ('xfade' transition=fadeblack va
    'acrossfade' filtrlari) — video keskin (qattiq) sakramaydi. Effekt
    juda qisqa (o'ta sezilarli bo'lmasligi uchun). Bloklaydigan (sinxron)
    funksiya — alohida threadda ishga tushiriladi."""
    import subprocess

    # Fade davomiyligi — JUDA QISQA (foydalanuvchi so'ragan). Asosiy video
    # juda qisqa bo'lsa, fade shundan oshib ketmasligi uchun moslashtirib
    # qisqartiramiz.
    fade_dur = 0.4
    main_duration = _probe_duration_sync(input_path)
    if main_duration > 0:
        fade_dur = min(fade_dur, max(main_duration - 0.1, 0.1))
    offset = max(main_duration - fade_dur, 0.0)

    # Video yo'nalishiga qarab mos outroni tanlaymiz (9:16 yoki 16:9;
    # kvadrat video -> 16:9).
    mw, mh, _d = _probe_video_meta_sync(input_path)
    portrait = bool(mw and mh and mh > mw * 1.05)
    outro_file = _pick_outro_for_orientation(outro_file, portrait)
    if mw and mh:
        W, H = mw - (mw % 2), mh - (mh % 2)
    else:
        W, H = (1080, 1920) if portrait else (1920, 1080)

    cmd = [
        "ffmpeg", "-y",
        "-i", input_path,
        "-i", outro_file,
        "-filter_complex",
        # Outro'ni cho'zmasdan, asosiy video o'lchamiga SIG'DIRAMIZ
        # (nisbat mos kelmasa — qora chiziqlar bilan).
        "[0:v]setsar=1,fps=30[main_v2];"
        f"[1:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
        f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=30[outro_v2];"
        "[0:a]aformat=sample_rates=44100:channel_layouts=stereo[main_a];"
        "[1:a]aformat=sample_rates=44100:channel_layouts=stereo[outro_a];"
        f"[main_v2][outro_v2]xfade=transition=fadeblack:duration={fade_dur:.2f}:offset={offset:.2f}[outv];"
        f"[main_a][outro_a]acrossfade=d={fade_dur:.2f}[outa]",
        "-map", "[outv]", "-map", "[outa]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
        "-pix_fmt", "yuv420p", "-profile:v", "main", "-level", "4.0",
        "-r", "30", "-fps_mode", "cfr",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart",
        output_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg xato (outro): {result.stderr[-500:]}")


# Kim /setlogo buyrug'ini yuborib, hozir yangi logo GIF yuborishini kutayotganini
# saqlaydi (bitta oddiy to'plam — alohida FSM kutubxonasi shart emas).
_awaiting_logo_from: set = set()

# Xuddi shunday — kim /setoutro yuborib, hozir yangi outro VIDEO yuborishini
# kutayotganini saqlaydi.
_awaiting_outro_from: set = set()

# Kim /setcookies_ig yoki /setcookies_yt yuborib, hozir yangi cookies.txt
# yuborishini kutayotganini saqlaydi. Qiymati "ig" yoki "yt".
_awaiting_cookies_from: dict = {}


@router.message(F.text == "/setcookies_ig")
async def cmd_setcookies_ig(message: Message):
    """Bot egasi yangi Instagram cookies.txt faylini o'rnatishni boshlaydi."""
    if not OWNER_CHAT_IDS or message.from_user.id not in OWNER_CHAT_IDS:
        return
    _awaiting_cookies_from[message.from_user.id] = "ig"
    await message.answer(
        "\U0001F36A Yangi Instagram cookies.txt faylini hozir menga yuboring "
        "(hujjat/fayl sifatida)."
    )


@router.message(F.text == "/setcookies_yt")
async def cmd_setcookies_yt(message: Message):
    """Bot egasi yangi YouTube cookies.txt faylini o'rnatishni boshlaydi."""
    if not OWNER_CHAT_IDS or message.from_user.id not in OWNER_CHAT_IDS:
        return
    _awaiting_cookies_from[message.from_user.id] = "yt"
    await message.answer(
        "\U0001F36A Yangi YouTube cookies.txt faylini hozir menga yuboring "
        "(hujjat/fayl sifatida)."
    )


# Telegram oddiy Bot API botga 20 MB dan katta faylni yuklab bermaydi.
TG_DOWNLOAD_LIMIT = 20 * 1024 * 1024
TOO_BIG_TEXT = "\u274C Video juda katta. Iltimos, 20 MB dan kichik video yuboring."


def _ig_cookie_problem(path: str) -> str:
    """Instagram cookies.txt'da login belgisi (sessionid) bormi? Muammo bo'lsa
    sababini matn qilib qaytaradi, hammasi joyida bo'lsa bo'sh satr."""
    try:
        raw = open(path, "r", encoding="utf-8", errors="ignore").read()
    except Exception:
        return "Faylni o'qib bo'lmadi."
    found = {}
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("#HttpOnly_"):  # sessionid odatda shunday yoziladi
            line = line[len("#HttpOnly_"):]
        elif line.startswith("#") or not line:
            continue
        parts = line.split("\t")
        if len(parts) >= 7 and "instagram.com" in parts[0]:
            found[parts[5]] = parts[6]
    if not found:
        return "Faylda instagram.com cookie'lari topilmadi (Netscape cookies.txt formatida eksport qiling)."
    if not found.get("sessionid"):
        return ("Faylda `sessionid` yo'q, ya'ni Instagram'ga LOGIN qilinmagan "
                "(faqat mehmon cookie'lari). Bot akkaunti bilan to'liq kirib "
                "(bosh sahifa ochilgach) qayta eksport qiling.")
    return ""


async def _handle_cookies_upload(message: Message, bot: Bot, kind: str):
    """/setcookies_ig yoki /setcookies_yt buyrug'idan keyin yuborilgan
    cookies.txt faylini doimiy joyga saqlaydi va darhol ishlatishni boshlaydi.
    Instagram uchun avval faylda login (sessionid) borligi tekshiriladi —
    yo'q bo'lsa eski (ishlayotgan) cookie'lar ustiga yozilmaydi."""
    filename = "ig_cookies.txt" if kind == "ig" else "yt_cookies.txt"
    target_path = os.path.join(PERSIST_DIR, filename)
    tmp_path = target_path + ".new"
    try:
        file_info = await bot.get_file(message.document.file_id)
        os.makedirs(PERSIST_DIR, exist_ok=True)
        await bot.download_file(file_info.file_path, destination=tmp_path)
        if kind == "ig":
            problem = _ig_cookie_problem(tmp_path)
            if problem:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
                await message.answer(
                    "\u274C Bu cookies.txt qabul qilinmadi.\n" + problem
                    + "\n\nAvvalgi cookie'lar o'zgarmadi.")
                return
        os.replace(tmp_path, target_path)
        global IG_COOKIES_FILE, YT_COOKIES_FILE
        if kind == "ig":
            IG_COOKIES_FILE = target_path
        else:
            YT_COOKIES_FILE = target_path
        label = "Instagram" if kind == "ig" else "YouTube"
        await message.answer(f"\u2705 {label} cookies yangilandi! Darhol ishlatiladi.")
    except Exception as e:
        log.error(f"Cookies saqlashda xato: {e}")
        await message.answer("\u274C Cookies saqlashda xatolik yuz berdi, qayta urinib ko'ring.")


async def _remove_user_logo(user_id: int) -> bool:
    """Foydalanuvchining shaxsiy logotipini o'chiradi. Biror narsa
    o'chirilgan bo'lsa True qaytaradi."""
    user_dir = os.path.join(USER_LOGOS_DIR, str(user_id))
    removed = False
    for ext in (".webm", ".apng", ".gif"):
        p = os.path.join(user_dir, f"logo{ext}")
        if os.path.exists(p):
            os.remove(p)
            removed = True
    return removed


async def _do_logooff(user_id: int, lang: str) -> str:
    """Logoni o'chiradi va foydalanuvchiga ko'rsatiladigan matnni qaytaradi
    (/logooff buyrug'i va '🚫 Logoni o'chirish' tugmasi ikkalasi ham shuni
    ishlatadi). Outro rejimiga (agar yoqilgan bo'lsa) TEGMAYDI — ikkalasi
    mustaqil."""
    removed = await _remove_user_logo(user_id)
    set_user_logo_enabled(user_id, False)
    return t("logo_removed" if removed else "no_logo_to_remove", lang)


@router.message(F.text == "/logooff")
async def cmd_logooff(message: Message, state: FSMContext):
    """Foydalanuvchining shaxsiy logotipini bitta oddiy buyruq bilan
    o'chiradi."""
    lang = get_user_lang(message.from_user.id) or DEFAULT_LANG
    text = await _do_logooff(message.from_user.id, lang)
    await state.clear()
    await message.answer(text)


@router.callback_query(F.data == "logo_off")
async def cb_logo_off(callback: CallbackQuery, state: FSMContext):
    """Logo bo'limidagi '🚫 Logoni o'chirish' tugmasi — /logooff bilan bir xil."""
    lang = get_user_lang(callback.from_user.id) or DEFAULT_LANG
    await callback.answer()
    text = await _do_logooff(callback.from_user.id, lang)
    await state.clear()
    await callback.message.answer(text)


async def _remove_user_outro(user_id: int) -> bool:
    """Foydalanuvchining shaxsiy outro videosini o'chiradi. Biror narsa
    o'chirilgan bo'lsa True qaytaradi."""
    removed = False
    for name in (OUTRO_LANDSCAPE, OUTRO_PORTRAIT, OUTRO_LEGACY):
        p = os.path.join(USER_OUTROS_DIR, str(user_id), name)
        if os.path.exists(p):
            os.remove(p)
            removed = True
    return removed


async def _do_outrooff(user_id: int, lang: str) -> str:
    """Outro'ni o'chiradi va foydalanuvchiga ko'rsatiladigan matnni
    qaytaradi (/outrooff buyrug'i va '🚫 Outro'ni o'chirish' tugmasi
    ikkalasi ham shuni ishlatadi). Logo rejimiga (agar yoqilgan bo'lsa)
    TEGMAYDI — ikkalasi mustaqil."""
    removed = await _remove_user_outro(user_id)
    set_user_outro_enabled(user_id, False)
    return t("outro_removed" if removed else "no_outro_to_remove", lang)


@router.message(F.text == "/outrooff")
async def cmd_outrooff(message: Message, state: FSMContext):
    """Foydalanuvchining shaxsiy outro videosini bitta oddiy buyruq bilan
    o'chiradi."""
    lang = get_user_lang(message.from_user.id) or DEFAULT_LANG
    text = await _do_outrooff(message.from_user.id, lang)
    await state.clear()
    await message.answer(text)


@router.callback_query(F.data == "outro_off")
async def cb_outro_off(callback: CallbackQuery, state: FSMContext):
    """Outro bo'limidagi '🚫 Outro'ni o'chirish' tugmasi — /outrooff bilan bir xil."""
    lang = get_user_lang(callback.from_user.id) or DEFAULT_LANG
    await callback.answer()
    text = await _do_outrooff(callback.from_user.id, lang)
    await state.clear()
    await callback.message.answer(text)


@router.message(F.text == "/setoutro")
async def cmd_setoutro(message: Message):
    """Agar shaxsiy outro allaqachon bor bo'lsa — davom etish yoki
    almashtirish o'rtasida tanlov beradi; bo'lmasa, yangi outro sozlashni
    so'raydi."""
    lang = get_user_lang(message.from_user.id) or DEFAULT_LANG
    if _find_user_outro(message.from_user.id):
        await message.answer(t("outro_exists_choice", lang), reply_markup=outro_choice_keyboard(lang))
    else:
        _awaiting_outro_from.add(message.from_user.id)
        await message.answer(t("setoutro_prompt", lang))


@router.message(F.text == "/setlogo")
async def cmd_setlogo(message: Message):
    """Agar shaxsiy logo allaqachon bor bo'lsa — davom etish yoki
    almashtirish o'rtasida tanlov beradi; bo'lmasa, yangi logo sozlashni
    so'raydi."""
    lang = get_user_lang(message.from_user.id) or DEFAULT_LANG
    if _find_user_logo(message.from_user.id):
        await message.answer(t("logo_exists_choice", lang), reply_markup=logo_choice_keyboard(lang))
    else:
        _awaiting_logo_from.add(message.from_user.id)
        await message.answer(t("setlogo_prompt", lang))


@router.message(F.text == "/setposition")
async def cmd_setposition(message: Message):
    """Foydalanuvchi o'z logotipi videoning qaysi qismida chiqishini
    tugmalar orqali tanlaydi (shaxsiy sozlama)."""
    lang = get_user_lang(message.from_user.id) or DEFAULT_LANG
    labels = POSITION_LABELS.get(lang, POSITION_LABELS[DEFAULT_LANG])
    current = get_user_logo_position(message.from_user.id)
    buttons = []
    row = []
    for key in LOGO_POSITIONS:
        mark = "\u2705 " if key == current else ""
        row.append(InlineKeyboardButton(text=f"{mark}{labels[key]}", callback_data=f"logopos:{key}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    await message.answer(
        t("setposition_prompt", lang),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data.startswith("logopos:"))
async def cb_set_position(callback: CallbackQuery):
    lang = get_user_lang(callback.from_user.id) or DEFAULT_LANG
    key = callback.data.split(":", 1)[1]
    if key not in LOGO_POSITIONS:
        await callback.answer(t("unknown_position", lang))
        return
    set_user_logo_position(callback.from_user.id, key)
    label = POSITION_LABELS.get(lang, POSITION_LABELS[DEFAULT_LANG])[key]
    await safe_edit(callback.message, t("position_changed", lang).format(label=label))
    await callback.answer()


def _convert_tgs_to_apng_sync(tgs_path: str, apng_path: str) -> bool:
    """Eski turdagi (.tgs, Lottie/vektor) Telegram stikerini rlottie
    kutubxonasi orqali APNG'ga o'giradi (GIF EMAS — GIF faqat ikkilik
    shaffoflikni qo'llab-quvvatlaydi, shuning uchun so'nib-ketuvchi
    animatsiyalarda orqa fon "qattiq" bo'lib ko'rinib qoladi; APNG esa
    to'liq (256 daraja) alfa-kanalni saqlaydi). Bloklaydigan (sinxron)
    funksiya — alohida threadda ishga tushiriladi."""
    try:
        from rlottie_python import LottieAnimation
        with LottieAnimation.from_tgs(tgs_path) as anim:
            anim.save_animation(apng_path)
        return os.path.exists(apng_path) and os.path.getsize(apng_path) > 0
    except Exception as e:
        log.warning(f"TGS->APNG konvertatsiyasida xato: {e}")
        return False


@router.message(F.animation | F.document | F.sticker)
async def handle_logo_upload(message: Message, bot: Bot, state: FSMContext):
    """/setlogo, /setcookies_ig yoki /setcookies_yt buyrug'idan keyin
    yuborilgan faylni tegishli joyga saqlaydi. GIF/video-stiker/hujjat
    (logo uchun — HAR KIM) va cookies.txt (cookies uchun — FAQAT bot
    egasi) qabul qilinadi. Eski turdagi (.tgs, vektor) stikerlar FFmpeg
    tomonidan o'qib bo'lmagani uchun rad etiladi."""
    # Cookies — faqat bot egasi uchun (bu maxfiy, hisobga oid ma'lumot).
    cookies_kind = _awaiting_cookies_from.get(message.from_user.id)

    # ZAXIRA ANIQLASH: agar bot egasi /setcookies_ig yoki /setcookies_yt
    # buyrug'ini oldindan yubormagan bo'lsa (yoki Railway o'sha vaqt
    # oralig'ida qayta ishga tushib, xotiradagi "kutilmoqda" holati
    # o'chib ketgan bo'lsa — _awaiting_cookies_from doimiy saqlanmaydi),
    # fayl nomidan ("cookies", "instagram"/"ig", "youtube"/"yt" so'zlari)
    # kelib chiqib ANIQLASHGA harakat qilamiz, shunda cookies fayli
    # tasodifan logo sifatida ishlov olib, sezilmay yo'qolib qolmaydi.
    if not cookies_kind and message.document and OWNER_CHAT_IDS and message.from_user.id in OWNER_CHAT_IDS:
        fname = (message.document.file_name or "").lower()
        if "cookie" in fname or fname.endswith(".txt"):
            if "yt" in fname or "youtube" in fname:
                cookies_kind = "yt"
            elif "ig" in fname or "insta" in fname:
                cookies_kind = "ig"
            elif "cookie" in fname:
                # Nomi aniq ko'rsatmasa — standart ravishda Instagram deb
                # qabul qilamiz (eng tez-tez yangilanadigan cookie shu).
                cookies_kind = "ig"
            if cookies_kind:
                log.info(
                    f"Cookies fayli /setcookies buyrug'isiz aniqlandi "
                    f"(fayl nomi: {fname!r}) -> {cookies_kind}"
                )

    if cookies_kind and message.document:
        if not OWNER_CHAT_IDS or message.from_user.id not in OWNER_CHAT_IDS:
            return
        _awaiting_cookies_from.pop(message.from_user.id, None)
        await _handle_cookies_upload(message, bot, cookies_kind)
        return

    # Outro kutilayotgan bo'lsa-yu, foydalanuvchi VIDEO o'rniga GIF/hujjat/
    # stiker yuborsa — buni tushunarli aytamiz (outro FAQAT oddiy video
    # bo'lishi kerak, handle_outro_upload buni F.video orqali kutadi).
    if message.from_user.id in _awaiting_outro_from:
        lang = get_user_lang(message.from_user.id) or DEFAULT_LANG
        await message.answer(t("outro_not_video", lang))
        return

    # Logo — endi HAR KIM o'zi uchun sozlashi mumkin.
    if message.from_user.id not in _awaiting_logo_from:
        # ESLATMA: avval bu yerda hech narsa javob qaytarmasdan jim
        # to'xtalardi — shu sababli, masalan, bot egasi /setcookies_ig
        # buyrug'ini YUBORMASDAN to'g'ridan-to'g'ri cookies.txt yuborsa
        # (yoki buyruqdan keyin bot qayta ishga tushib ulgurgan bo'lsa),
        # fayl HECH QANDAY xabarsiz e'tiborsiz qoldirilardi va bot egasi
        # cookies yangilanmaganini darhol bilolmasdi. Endi bot egasiga
        # kamida tushuntirish beramiz.
        if (
            message.document
            and OWNER_CHAT_IDS
            and message.from_user.id in OWNER_CHAT_IDS
        ):
            await message.answer(
                "ℹ️ Bu faylni cookies sifatida qabul qilolmadim — "
                "avval /setcookies_ig yoki /setcookies_yt buyrug'ini yuboring, "
                "SO'NG cookies.txt faylini yuboring."
            )
        return
    lang = get_user_lang(message.from_user.id) or DEFAULT_LANG

    # Stiker bo'lsa: "video-stiker" (.webm) to'g'ridan-to'g'ri, eski turdagi
    # (".tgs", vektor/Lottie) esa rlottie orqali APNG'ga o'girilib olinadi
    # (GIF emas — APNG to'liq alfa-kanalni saqlaydi, so'nish animatsiyalari
    # to'g'ri, shaffof ko'rinishi uchun).
    needs_tgs_convert = False
    if message.sticker:
        if message.sticker.is_video:
            file_id = message.sticker.file_id
            ext = ".webm"
        else:
            file_id = message.sticker.file_id
            ext = ".apng"
            needs_tgs_convert = True
    elif message.animation:
        file_id = message.animation.file_id
        ext = ".gif"
    else:
        file_id = message.document.file_id
        ext = ".webm" if (message.document.mime_type or "").endswith("webm") else ".gif"

    _awaiting_logo_from.discard(message.from_user.id)
    user_dir = os.path.join(USER_LOGOS_DIR, str(message.from_user.id))
    new_path = os.path.join(user_dir, f"logo{ext}")
    try:
        file_info = await bot.get_file(file_id)
        os.makedirs(user_dir, exist_ok=True)

        if needs_tgs_convert:
            tgs_temp = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}.tgs")
            await bot.download_file(file_info.file_path, destination=tgs_temp)
            ok = await asyncio.to_thread(_convert_tgs_to_apng_sync, tgs_temp, new_path)
            os.remove(tgs_temp)
            if not ok:
                await message.answer(t("tgs_convert_failed", lang))
                return
        else:
            await bot.download_file(file_info.file_path, destination=new_path)
        # Eski (boshqa kengaytmali) logo faylini tozalab qo'yamiz, chalkashmasin.
        for old_ext in (".gif", ".webm", ".apng"):
            old_path = os.path.join(user_dir, f"logo{old_ext}")
            if old_path != new_path and os.path.exists(old_path):
                os.remove(old_path)
        await message.answer(t("logo_saved", lang), parse_mode="HTML", reply_markup=logo_active_keyboard(lang))
        # Logo yangi sozlandi — darhol KEYINGI video shu logo bilan qaytishi
        # uchun, qayta tugma bosmasdan, rejimni yoqamiz (Outro'dan mustaqil).
        set_user_logo_enabled(message.from_user.id, True)
        await state.set_state(WatermarkStates.waiting_video)
    except Exception as e:
        log.error(f"Logo saqlashda xato: {e}")
        await message.answer(t("logo_save_error", lang))


@router.message(F.video, lambda message: message.from_user.id in _awaiting_outro_from)
async def handle_outro_upload(message: Message, bot: Bot, state: FSMContext):
    """/setoutro (yoki menyudagi tugma) bosilgandan keyin yuborilgan
    VIDEO faylni shaxsiy outro sifatida doimiy joyga saqlaydi. MUHIM: bu
    handler pastdagi 'handle_owner_video'dan OLDIN ro'yxatdan o'tkazilgan
    — shunda outro kutilayotgan foydalanuvchining videosi noto'g'ri
    ravishda "logo qo'yiladigan video" sifatida ishlov olmaydi."""
    lang = get_user_lang(message.from_user.id) or DEFAULT_LANG
    if message.video.file_size and message.video.file_size > TG_DOWNLOAD_LIMIT:
        await message.answer(TOO_BIG_TEXT)
        return
    _awaiting_outro_from.discard(message.from_user.id)
    user_dir = os.path.join(USER_OUTROS_DIR, str(message.from_user.id))
    tmp_path = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}_outro_up.mp4")
    try:
        file_info = await bot.get_file(message.video.file_id)
        os.makedirs(user_dir, exist_ok=True)
        await bot.download_file(file_info.file_path, destination=tmp_path)
        # Yo'nalishni aniqlaymiz: vertikal -> 9:16 uyasi, aks holda 16:9.
        ow, oh, _d = await asyncio.to_thread(_probe_video_meta_sync, tmp_path)
        is_portrait = bool(ow and oh and oh > ow * 1.05)
        slot = OUTRO_PORTRAIT if is_portrait else OUTRO_LANDSCAPE
        shutil.move(tmp_path, os.path.join(user_dir, slot))
        # Eski yagona outro endi keraksiz — ikki turli uyaga o'tdi.
        legacy = os.path.join(user_dir, OUTRO_LEGACY)
        if os.path.exists(legacy):
            os.remove(legacy)
        have_l = os.path.exists(os.path.join(user_dir, OUTRO_LANDSCAPE))
        have_p = os.path.exists(os.path.join(user_dir, OUTRO_PORTRAIT))
        kind = "9:16 (vertikal)" if is_portrait else "16:9 (gorizontal)"
        note = f"\U0001F4CC {kind} outro saqlandi."
        if have_l and have_p:
            note += "\nEndi ikkala outro ham bor: bot video formatiga qarab o'zi tanlaydi (kvadrat video uchun 16:9)."
        else:
            missing = "16:9 (gorizontal)" if is_portrait else "9:16 (vertikal)"
            note += f"\n\u2795 Xohlasangiz, {missing} outroni ham yuboring \u2014 hozir shu videoni yuboring. Yubormasangiz, mavjud outro hamma videoga ishlatiladi."
            _awaiting_outro_from.add(message.from_user.id)
        await message.answer(note)
        await message.answer(t("outro_saved", lang), parse_mode="HTML", reply_markup=outro_active_keyboard(lang))
        # Outro yangi sozlandi — darhol KEYINGI video HAVOLASI shu outro
        # bilan qaytishi uchun, qayta tugma bosmasdan, rejimni yoqamiz
        # (Logo'dan mustaqil — bazada saqlanadi).
        set_user_outro_enabled(message.from_user.id, True)
    except Exception as e:
        log.error(f"Outro saqlashda xato: {e}")
        await message.answer(t("outro_save_error", lang))


@router.message(
    F.video,
    lambda message: (
        get_user_logo_enabled(message.from_user.id) or get_user_outro_enabled(message.from_user.id)
    ),
)
async def handle_owner_video(message: Message, bot: Bot):
    """Logo va/yoki Outro rejimi YOQILGAN bo'lsa (bazada saqlangan,
    mustaqil sozlamalar — /start bilan o'chmaydi, faqat /logooff yoki
    /outrooff bilan), foydalanuvchi TO'G'RIDAN-TO'G'RI (link EMAS) video
    FAYL yuborganda ham xuddi shu effekt(lar) qo'llaniladi — link orqali
    yuklab olingan videoga qo'llanadigan mantiq bilan BIR XIL. Ikkalasi
    ham yoqilgan bo'lsa, avval logo (watermark), so'ng outro qo'llanadi.
    Majburiy obunani ham talab qiladi."""
    log.info(f"WMARK: handler boshlandi, user={message.from_user.id}")
    lang = get_user_lang(message.from_user.id) or DEFAULT_LANG
    logo_file = _find_user_logo(message.from_user.id) if get_user_logo_enabled(message.from_user.id) else None
    outro_file = _find_user_outro(message.from_user.id) if get_user_outro_enabled(message.from_user.id) else None
    if not logo_file and not outro_file:
        log.info("WMARK: logo/outro fayli topilmadi, to'xtatildi")
        await message.answer(t("no_personal_logo", lang))
        return
    position = get_user_logo_position(message.from_user.id)
    track_user(message.from_user.id, message.from_user.username)

    if not await is_subscribed(bot, message.from_user.id):
        log.info("WMARK: obuna emas, to'xtatildi")
        await message.answer(t("subscribe", lang), reply_markup=subscribe_keyboard(lang))
        return

    if message.video.file_size and message.video.file_size > TG_DOWNLOAD_LIMIT:
        log.info(f"WMARK: video katta, hajmi={message.video.file_size}")
        await message.answer(TOO_BIG_TEXT)
        return

    status = await message.answer("\U0001F3A8 Ishlov berilmoqda...")
    log.info("WMARK: status xabari yuborildi, yuklab olish boshlanmoqda")
    input_path = None
    current_path = None
    temp_files = []  # finally'da o'chiriladigan barcha oraliq fayllar
    try:
        file_info = await bot.get_file(message.video.file_id)
        log.info(f"WMARK: file_info olindi, hajmi={message.video.file_size}")
        input_path = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}.mp4")
        await bot.download_file(file_info.file_path, destination=input_path)
        current_path = input_path
        log.info("WMARK: video yuklab olindi, ishlov boshlanmoqda")

        if logo_file:
            wm_output = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}_logo.mp4")
            await asyncio.wait_for(
                asyncio.to_thread(_add_watermark_sync, current_path, wm_output, logo_file, position),
                timeout=180,
            )
            temp_files.append(wm_output)
            current_path = wm_output
            log.info("WMARK: logo qo'yildi")

        if outro_file:
            outro_output = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4()}_outro.mp4")
            await asyncio.wait_for(
                asyncio.to_thread(_append_outro_sync, current_path, outro_output, outro_file),
                timeout=180,
            )
            temp_files.append(outro_output)
            current_path = outro_output
            log.info("WMARK: outro qo'shildi")

        _w, _h, _d = await asyncio.to_thread(_probe_video_meta_sync, current_path)
        _extra = {}
        if _w and _h:
            _extra.update(width=_w, height=_h)
        if _d:
            _extra["duration"] = _d
        _thumb = await asyncio.to_thread(_make_thumbnail_sync, current_path)
        if _thumb:
            temp_files.append(_thumb)
            _extra["thumbnail"] = FSInputFile(_thumb)
        await bot.send_video(
            chat_id=message.chat.id, video=FSInputFile(current_path),
            supports_streaming=True, **_extra,
        )
        log.info("WMARK: video muvaffaqiyatli yuborildi")
        await status.delete()
    except asyncio.TimeoutError:
        log.error("WMARK: TIMEOUT xatosi")
        await safe_edit(status, "\u274C Vaqt tugadi (video juda uzun bo'lishi mumkin).")
    except Exception as e:
        log.error(f"WMARK: XATO -> {type(e).__name__}: {e}")
        await safe_edit(status, "\u274C Ishlov berishda xatolik yuz berdi.")
    finally:
        for p in {input_path, current_path, *temp_files}:
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

def _probe_video_meta_sync(path: str):
    """(width, height, duration) — aylantirish (rotation) hisobga olingan.
    Xato bo'lsa (None, None, None)."""
    try:
        import json as _json
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height:stream_tags=rotate:stream_side_data=rotation:format=duration",
             "-of", "json", path],
            capture_output=True, text=True, timeout=30,
        ).stdout
        data = _json.loads(out or "{}")
        st = (data.get("streams") or [{}])[0]
        w, h = int(st.get("width") or 0), int(st.get("height") or 0)
        rot = 0
        try:
            rot = int(float((st.get("tags") or {}).get("rotate", 0)))
        except Exception:
            pass
        for sd in st.get("side_data_list") or []:
            if "rotation" in sd:
                try:
                    rot = int(float(sd["rotation"]))
                except Exception:
                    pass
        if abs(rot) % 360 in (90, 270):
            w, h = h, w
        dur = int(float((data.get("format") or {}).get("duration") or 0))
        if w <= 0 or h <= 0:
            return None, None, None
        return w, h, (dur or None)
    except Exception:
        return None, None, None


def _make_thumbnail_sync(path: str):
    """Videodan muqova (JPEG, ~320px, <200 KB) yasaydi. Telegram'ga aniq
    `thumbnail` berilmasa, ba'zi videolarda (ayniqsa yuklab olinmagan
    holatda) muqova ko'rinmay, kulrang bo'sh kvadrat chiqadi."""
    out = path.rsplit(".", 1)[0] + "_thumb.jpg"
    try:
        dur = _probe_duration_sync(path)
        ss = "1" if dur and dur > 3 else "0"
        for q in ("4", "8", "14"):
            r = subprocess.run(
                ["ffmpeg", "-y", "-ss", ss, "-i", path, "-frames:v", "1",
                 "-vf", "scale=320:320:force_original_aspect_ratio=decrease",
                 "-q:v", q, out],
                capture_output=True, timeout=30,
            )
            if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) < 190_000:
                return out
    except Exception as e:
        log.warning(f"thumbnail yasab bo'lmadi: {e}")
    return None


def _faststart_remux_sync(path: str) -> str:
    """Qayta kodlamasdan moov atomni fayl boshiga ko'chiradi (tez).
    Telegram o'lcham/formatni to'g'ri aniqlashi uchun kerak."""
    out = path.rsplit(".", 1)[0] + "_fs.mp4"
    try:
        r = subprocess.run(
            ["ffmpeg", "-y", "-i", path, "-map", "0:v:0", "-map", "0:a?",
             "-c", "copy", "-avoid_negative_ts", "make_zero",
             "-movflags", "+faststart", out],
            capture_output=True, timeout=300,
        )
        if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 0:
            os.remove(path)
            return out
    except Exception as e:
        log.warning(f"faststart remux xato: {e}")
    if os.path.exists(out):
        try:
            os.remove(out)
        except OSError:
            pass
    return path


def _ensure_telegram_compatible_sync(path: str) -> str:
    """Video kodeki Telegram bilan mos (H.264) emasligini tekshiradi, va
    FAQAT shunday bo'lsa qayta kodlaydi — mos bo'lsa, TEZLIK uchun
    faylga tegilmaydi (logo qo'yilmagan hollarda tezroq yuboriladi).
    Muammo bo'lsa, ASL faylni qaytaradi (xavfsiz)."""
    import subprocess

    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name,pix_fmt,level,profile",
             "-of", "json", path],
            capture_output=True, text=True, timeout=15,
        )
        _st = (json.loads(probe.stdout or "{}").get("streams") or [{}])[0]
        vcodec = (_st.get("codec_name") or "").lower()
        pix_fmt = (_st.get("pix_fmt") or "").lower()
        profile = (_st.get("profile") or "").lower()
        try:
            level = int(_st.get("level") or 0)
        except Exception:
            level = 0
    except Exception as e:
        log.warning(f"ffprobe xato (asl fayl qaytariladi): {e}")
        return path

    # Eski telefonlar ham o'ynashi uchun: H.264, 8-bit yuv420p, Baseline/
    # Main/High profil va level <= 4.2 bo'lsa — faylga tegilmaydi.
    compatible = (
        vcodec == "h264"
        and pix_fmt in ("yuv420p", "yuvj420p")
        and profile in ("baseline", "constrained baseline", "main", "high", "")
        and (level == 0 or level <= 42)
    )
    if compatible:
        return path

    fixed_path = path.rsplit(".", 1)[0] + "_fixed.mp4"
    try:
        result = subprocess.run(
            ["ffmpeg", "-y", "-i", path,
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
             "-pix_fmt", "yuv420p", "-profile:v", "main", "-level", "4.0",
             "-c:a", "aac", "-movflags", "+faststart", fixed_path],
            capture_output=True, text=True, timeout=180,
        )
        if result.returncode == 0 and os.path.exists(fixed_path):
            os.remove(path)
            return fixed_path
        log.warning(f"Qayta kodlashda xato (asl fayl qaytariladi): {result.stderr[-300:]}")
        return path
    except Exception as e:
        log.warning(f"Qayta kodlashda kutilmagan xato (asl fayl qaytariladi): {e}")
        return path



# Oldingi filtr (F.text.startswith("http")) faqat matn AYNAN "http" bilan
# boshlansagina ishlar edi — agar foydalanuvchi havolani ilovadan
# ulashganda oldiga sarlavha/matn qo'shilib kelsa, katta harf bilan
# yozilsa (masalan "Https://..."), yoki oldida bo'shliq/yangi qator
# bo'lsa, bot uni link deb tanimay, hech qanday javobsiz o'tkazib
# yuborardi ("Update is not handled"). Endi matn ICHIDA qayerda bo'lishidan
# qat'i nazar (katta-kichik harfga qaramasdan) havolani qidiramiz.
URL_IN_TEXT_RE = re.compile(r"https?://\S+", re.IGNORECASE)


@router.message(F.text.regexp(r"(?i)https?://\S+"))
async def handle_link(message: Message, bot: Bot, state: FSMContext):
    track_user(message.from_user.id, message.from_user.username)
    lang = get_user_lang(message.from_user.id) or DEFAULT_LANG

    if not await is_subscribed(bot, message.from_user.id):
        await message.answer(t("subscribe", lang), reply_markup=subscribe_keyboard(lang))
        return

    match = URL_IN_TEXT_RE.search(message.text)
    url = match.group(0) if match else message.text.strip()

    # Logo/outro yoqilgan bo'lsa natija foydalanuvchiga xos — kesh ishlatilmaydi.
    _uid = message.from_user.id
    has_custom = bool(
        (get_user_logo_enabled(_uid) and _find_user_logo(_uid))
        or (get_user_outro_enabled(_uid) and _find_user_outro(_uid))
    )
    if not has_custom:
        hit = cache_get(url)
        if hit:
            _kind, _fid, _cap = hit
            try:
                if _kind == "photo":
                    await bot.send_photo(chat_id=message.chat.id, photo=_fid, caption=_cap)
                else:
                    await bot.send_video(chat_id=message.chat.id, video=_fid, caption=_cap,
                                         supports_streaming=True, reply_markup=find_music_keyboard(lang))
                log.info(f"Kesh: {_kind} darhol yuborildi ({url})")
                return
            except Exception as e:
                log.warning(f"Kesh file_id ishlamadi, qayta yuklanadi: {e}")
                cache_delete(url)

    status = await message.answer(t("downloading", lang))

    tmp_dir = tempfile.mkdtemp()
    out_template = os.path.join(tmp_dir, f"{uuid.uuid4().hex}.%(ext)s")

    ydl_opts = {
        "outtmpl": out_template,
        "format": (
            # Telegram VP9/AV1 kabi kodeklarni ba'zan to'g'ri ko'rsatmaydi —
            # shuning uchun avval aynan H.264 (avc1) + AAC (m4a) ni afzal
            # ko'ramiz. Sifat chegarasi "format_sort" ("res:720", pastda) orqali
            # beriladi: u videoning KICHIK tomonini o'lchaydi, shuning uchun
            # vertikal videolarda ham to'g'ri ishlaydi (oddiy height filtri
            # vertikal 720x1280 ni "1280" deb hisoblab tashlab yuborardi).
            f"bestvideo[vcodec^=avc1][filesize_approx<?{MAX_TELEGRAM_MB - 6}M]+bestaudio[acodec^=mp4a]/"
            f"bestvideo[vcodec^=avc1][filesize_approx<?{MAX_TELEGRAM_MB - 6}M]+bestaudio/"
            f"best[vcodec^=avc1][filesize_approx<?{MAX_TELEGRAM_MB}M]/"
            f"bestvideo[filesize_approx<?{MAX_TELEGRAM_MB - 6}M]+bestaudio[ext=m4a]/"
            f"bestvideo[filesize_approx<?{MAX_TELEGRAM_MB - 6}M]+bestaudio/"
            f"best[ext=mp4][filesize_approx<?{MAX_TELEGRAM_MB}M]/"
            "best[ext=mp4]/best"
        ),
        "format_sort": [f"res:{MAX_VIDEO_RES}", "vcodec:h264"],
        "merge_output_format": "mp4",
        "postprocessor_args": {
            # "faststart" — MP4'ning meta-ma'lumotini (moov atom) fayl BOSHIGA
            # ko'chiradi, shunda Telegram videoni oqim sifatida darhol to'g'ri
            # ko'rsata oladi ("qotgan kadr, faqat ovoz" muammosining yechimi.
            "merger": ["-movflags", "+faststart"],
            "videoconvert": ["-movflags", "+faststart"],
        },
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "max_filesize": MAX_TELEGRAM_MB * 1024 * 1024,
        # Osilib qolgan ulanish navbatni abadiy band qilmasin.
        "socket_timeout": 30,
        # Jonli efir (live) cheksiz yuklanadi — uni o'tkazib yuboramiz.
        "match_filter": yt_dlp.utils.match_filter_func("!is_live"),
    }
    if IG_COOKIES_FILE and "instagram.com" in url:
        ydl_opts["cookiefile"] = IG_COOKIES_FILE
    if YT_COOKIES_FILE and ("youtube.com" in url or "youtu.be" in url):
        ydl_opts["cookiefile"] = YT_COOKIES_FILE
    # PROXY_URL Railway environment variable orqali sozlansa — barcha
    # so'rovlar shu proxy orqali o'tadi (masalan Instagram cookie sessiyasi
    # tezroq eskirib qolmasligi uchun statik rezidensial/ISP proxy).
    # Format: http://user:pass@host:port yoki socks5://user:pass@host:port
    is_yt = "youtube.com" in url or "youtu.be" in url
    # YouTube uchun proxy rejimi (Railway Variables: YT_PROXY_MODE):
    #   "proxy"  (standart) — PROXY_URL orqali;
    #   "direct" — proxysiz, Railway IP'dan to'g'ridan-to'g'ri.
    # Cookie qaysi IP'dan olingan bo'lsa, shu IP'dan ishlatilgani ma'qul.
    if is_yt:
        yt_apply_route(ydl_opts)
    elif PROXY_URL:
        ydl_opts["proxy"] = PROXY_URL
    if is_yt:
        # YouTube uchun alohida sifat qoidasi: balandlik chegarasi
        # YT_MAX_VIDEO_HEIGHT (standart 720) va Telegram 50 MB limitiga
        # SIG'ADIGAN eng yaxshi sifat tanlanadi (hajmi noma'lum bo'lsa ham
        # ruxsat — "?" belgisi). Instagram va boshqalarga ta'sir qilmaydi.
        _yh = os.environ.get("YT_MAX_VIDEO_HEIGHT", "1080").strip() or "1080"
        _vmb = max(MAX_TELEGRAM_MB - 6, 10)  # video qismi uchun joy (audio uchun ~6 MB)
        # MUHIM: YouTube Shorts vertikal (1080x1920) — yt-dlp'da "height" 1920
        # bo'ladi, shuning uchun [height<=720] kabi filtr Shorts'ning FAQAT
        # eng past (360p) variantlarini qoldirardi. Buning o'rniga "res"
        # saralash maydoni ishlatiladi: u videoning KICHIK tomonini o'lchaydi
        # (vertikal va gorizontal videolar uchun to'g'ri).
        ydl_opts["format_sort"] = [f"res:{_yh}", "fps", "vcodec:h264"]
        ydl_opts["format"] = (
            f"bestvideo[vcodec^=avc1][filesize_approx<?{_vmb}M]+bestaudio[acodec^=mp4a]/"
            f"bestvideo[vcodec^=avc1][filesize_approx<?{_vmb}M]+bestaudio/"
            f"bestvideo[filesize_approx<?{_vmb}M]+bestaudio/"
            f"best[filesize_approx<?{MAX_TELEGRAM_MB}M]/"
            "bestvideo[vcodec^=avc1]+bestaudio/best"
        )
        # Yangi YouTube "n-challenge"ni yechish uchun JavaScript runtime
        # (Deno yoki Node.js) kerak — bo'lmasa "Requested format is not
        # available" xatosi chiqadi (faqat rasmlar ko'rinadi, video yo'q).
        _rt = None
        for _name in ("deno", "node", "bun"):
            _p = shutil.which(_name)
            if _p:
                _rt = (_name, _p)
                break
        if _rt:
            ydl_opts["js_runtimes"] = {_rt[0]: {"path": _rt[1]}}
            ydl_opts["remote_components"] = ["ejs:github"]
        else:
            log.warning("YT: JavaScript runtime (deno/node) topilmadi — YouTube formatlari chiqmasligi mumkin")
        log.info(
            "YT sozlamalari: cookies=" + ("bor" if ydl_opts.get("cookiefile") else "YOQ")
            + " (" + _yt_cookie_summary(YT_COOKIES_FILE) + "), proxy="
            + ("ha" if ydl_opts.get("proxy") else "yoq")
            + ", pot=" + ("ha" if POT_PROVIDER_URL else "YOQ")
            + ", js=" + (_rt[0] if _rt else "YOQ")
        )
    if POT_PROVIDER_URL and ("youtube.com" in url or "youtu.be" in url):
        # yt-dlp'ning o'zi mos client'ni tanlashiga ruxsat beramiz — faqat
        # POT provider manzilini beramiz, majburlab client tanlamaymiz.
        ydl_opts["extractor_args"] = {
            "youtubepot-bgutilhttp": {"base_url": [POT_PROVIDER_URL]}
        }
    if "instagram.com" in url or "facebook.com" in url or "fb.watch" in url:
        try:
            from yt_dlp.networking.impersonate import ImpersonateTarget
            ydl_opts["impersonate"] = ImpersonateTarget("chrome")
        except Exception as _e:
            log.warning(f"ImpersonateTarget sozlashda xato (o'tkazib yuborildi): {_e}")

    downloaded_path = None
    try:
        was_queued = download_semaphore.locked()
        if was_queued:
            await safe_edit(status, t("queued", lang))

        api_paths = None
        async with _JobSlot():
            if was_queued:
                await safe_edit(status, t("downloading", lang))
            # Instagram tartibi:
            #   1) ESKI usul — yt-dlp (cookie bilan): post IZOHI ham shu yerdan keladi;
            #   2) u yuklay olmasa — cookie'siz Apify API (APIFY_TOKEN bo'lsa);
            #   3) API ham ishlamasa — pastdagi gallery-dl zaxiralari.
            # API ulangan bo'lsa yt-dlp'ning kutishli 3 marta urinishi o'rniga
            # bir urinish + tezkor variantlar ishlatiladi (foydalanuvchi uzoq
            # kutmasligi uchun) — baribir keyin API bor.
            is_ig = "instagram.com" in url
            use_api = is_ig and ig_api.enabled()
            if is_ig:
                await _throttle_instagram()
            try:
                result = await _download_with_retry(url, ydl_opts, attempts=1 if use_api else 3)
            except yt_dlp.utils.DownloadError as old_err:
                if not use_api:
                    raise
                log.warning(f"Eski usul (yt-dlp) ishlamadi, IG API'ga o'tiladi: {old_err}")
                await ig_api.report_proxy_error(str(old_err))
                # Cookie sessiyasi bekor bo'lgan bo'lsa (login sahifasiga
                # yo'naltirish / login_required / rate-limit) — Apify videoni
                # baribir yuklasa ham adminga cookie'ni yangilash haqida xabar
                # (avval bu holatda ogohlantirish kelmay qolardi).
                _oe = str(old_err).lower()
                if any(p in _oe for p in ("login page", "login required", "login_required",
                                          "rate-limit", "--cookies for the authentication")):
                    await _maybe_alert_owner_ig_cookie_issue(bot, str(old_err))
                # API izoh bermaydi — embed sahifadan PARALLEL urinib ko'ramiz.
                ig_caption_task = asyncio.create_task(ig_api.fetch_caption(url, PROXY_URL))
                try:
                    api_media = await ig_api.fetch_media(url)
                    # Story havolasi bo'lsa API butun story'larni qaytaradi —
                    # faqat havoladagi aynan o'sha story'ni qoldiramiz.
                    _sm = re.search(r"/stories/[^/]+/(\d+)", url)
                    if _sm and len(api_media) > 1:
                        _only = [it for it in api_media if _sm.group(1) in json.dumps(it)]
                        if _only:
                            api_media = _only
                        log.info(f"Story: {len(api_media)} ta media tanlandi")
                except Exception as api_err:
                    ig_caption_task.cancel()
                    log.warning(f"IG API ham ishlamadi: {api_err}")
                    await ig_api.report_api_error(api_err)
                    raise old_err  # -> pastdagi gallery-dl zaxiralari
                try:
                    ig_izoh = await asyncio.wait_for(ig_caption_task, timeout=(75 if ig_api.APIFY_CAPTION_ON else 20))
                except Exception:
                    ig_izoh = ""
                # TEZ YO'L: bitta video, logo/outro yo'q — havolani Telegram'ning
                # o'ziga beramiz (Railway'ga yuklab, qayta yuklash shart emas).
                if (len(api_media) == 1 and ig_api.is_video_item(api_media[0]) and not has_custom):
                    try:
                        await safe_edit(status, t("uploading", lang))
                        _cap = _build_caption({"description": ig_izoh})
                        _sent = await bot.send_video(
                            chat_id=message.chat.id, video=api_media[0]["url"], caption=_cap,
                            supports_streaming=True, reply_markup=find_music_keyboard(lang),
                        )
                        cache_put(url, "video", _sent.video.file_id, _cap)
                        await status.delete()
                        log.info(f"IG API: URL orqali yuborildi ({url})")
                        return
                    except Exception as e:
                        log.info(f"URL orqali yuborish bo'lmadi, yuklab olinadi: {type(e).__name__}: {e}")
                try:
                    api_paths = await ig_api.download_items(api_media, tmp_dir, MAX_TELEGRAM_MB)
                except Exception as api_err:
                    log.warning(f"IG API fayllarni yuklay olmadi: {api_err}")
                    await ig_api.report_api_error(api_err)
                    raise old_err
                result = {"path": api_paths[0], "description": ig_izoh}
            downloaded_path = result.get("path")

        # Karusel (bir nechta rasm/video) — albom qilib yuboramiz.
        if api_paths and len(api_paths) > 1:
            await safe_edit(status, t("uploading", lang))
            video_exts = (".mp4", ".mov", ".webm")
            first_is_video = api_paths[0].lower().endswith(video_exts)
            _izoh = result.get("description") or ""
            album_caption = _build_caption({"description": _izoh}) if first_is_video else _build_image_caption(_izoh)
            await _send_media_album(bot, message.chat.id, api_paths, album_caption)
            await status.delete()
            return

        if not downloaded_path or not os.path.exists(downloaded_path):
            await safe_edit(status, t("not_found", lang))
            return

        # Agar yuklangan fayl VIDEO emas, RASM bo'lsa (masalan Instagram'dagi
        # oddiy surat post/story) — watermark/kodek ishlovisiz, to'g'ridan-to'g'ri
        # rasm sifatida yuboramiz.
        image_exts = (".jpg", ".jpeg", ".png", ".webp", ".heic")
        if downloaded_path.lower().endswith(image_exts):
            size_mb = os.path.getsize(downloaded_path) / (1024 * 1024)
            if size_mb > MAX_TELEGRAM_MB:
                await safe_edit(status, t("too_large", lang).format(size=size_mb, max=MAX_TELEGRAM_MB))
                return
            await safe_edit(status, t("uploading", lang))
            _pcap = _build_image_caption(result.get("description") or result.get("title") or "")
            _psent = await bot.send_photo(
                chat_id=message.chat.id,
                photo=FSInputFile(downloaded_path),
                caption=_pcap,
            )
            try:
                cache_put(url, "photo", _psent.photo[-1].file_id, _pcap)
            except Exception:
                pass
            await status.delete()
            return

        # Logo va Outro — endi BIR-BIRIDAN MUSTAQIL, bazada saqlangan
        # doimiy sozlamalar (FSM holatiga bog'liq emas). Xohlagan
        # foydalanuvchi faqat bittasini, xohlagan ikkovini BIRDAN yoqib
        # qo'yishi mumkin — ikkalasi ham yoqilgan bo'lsa, avval logo
        # (watermark) qo'yiladi, so'ng natijaning OXIRIGA outro ulanadi.
        user_logo = _find_user_logo(message.from_user.id) if get_user_logo_enabled(message.from_user.id) else None
        user_outro = _find_user_outro(message.from_user.id) if get_user_outro_enabled(message.from_user.id) else None
        applied_something = False

        if user_logo:
            wm_output = downloaded_path.rsplit(".", 1)[0] + "_wm.mp4"
            try:
                position = get_user_logo_position(message.from_user.id)
                await asyncio.to_thread(
                    _add_watermark_sync, downloaded_path, wm_output, user_logo, position,
                    ("youtube.com" in url or "youtu.be" in url),
                )
                os.remove(downloaded_path)
                downloaded_path = wm_output
                applied_something = True
            except Exception as e:
                log.warning(f"Havola-yuklashda shaxsiy logo qo'yishda xato (logosiz yuboriladi): {e}")

        if user_outro:
            outro_output = downloaded_path.rsplit(".", 1)[0] + "_outro.mp4"
            try:
                await asyncio.to_thread(
                    _append_outro_sync, downloaded_path, outro_output, user_outro
                )
                os.remove(downloaded_path)
                downloaded_path = outro_output
                applied_something = True
            except Exception as e:
                log.warning(f"Outro qo'shishda xato (outrosiz yuboriladi): {e}")

        if not applied_something:
            # Logo ham, outro ham qo'llanmadi — TEZLIK uchun: agar
            # yt-dlp'ning o'zi allaqachon H.264 (avc1) formatni tanlagan
            # bo'lsa (bizning "format" sozlamamiz buni afzal ko'radi), bu
            # ma'lumot yt-dlp'dan olingan (ffprobe subprocess'ini QAYTA
            # ishga tushirmasdan) — kodek allaqachon mos ekani ma'lum,
            # shuning uchun tekshiruvni butunlay o'tkazib yuboramiz. Faqat
            # noaniq/boshqa kodek bo'lgandagina ffprobe orqali tekshirib,
            # kerak bo'lsa tuzatamiz.
            vcodec = (result.get("vcodec") or "").lower()
            # (profil/level/pix_fmt ham tekshiriladi — eski telefonlar uchun;
            # ffprobe juda tez, faqat mos bo'lmasa qayta kodlanadi)
            downloaded_path = await asyncio.to_thread(_ensure_telegram_compatible_sync, downloaded_path)
        else:
            # Logo yoki outro qo'llanganida ffmpeg allaqachon libx264'ga
            # qayta kodlagan — qo'shimcha moslik tekshiruvi shart emas.
            pass

        size_mb = os.path.getsize(downloaded_path) / (1024 * 1024)
        if size_mb > MAX_TELEGRAM_MB:
            await safe_edit(status, t("too_large", lang).format(size=size_mb, max=MAX_TELEGRAM_MB))
            return

        if not applied_something:
            # moov atom fayl oxirida bo'lsa Telegram o'lchamni noto'g'ri
            # (kvadrat/qora chiziqli) ko'rsatadi — tez remux bilan tuzatamiz.
            downloaded_path = await asyncio.to_thread(_faststart_remux_sync, downloaded_path)

        vw, vh, vdur = await asyncio.to_thread(_probe_video_meta_sync, downloaded_path)
        extra = {}
        if vw and vh:
            extra.update(width=vw, height=vh)
        if vdur:
            extra["duration"] = vdur

        thumb_path = await asyncio.to_thread(_make_thumbnail_sync, downloaded_path)
        if thumb_path:
            extra["thumbnail"] = FSInputFile(thumb_path)

        await safe_edit(status, t("uploading", lang))
        _vcap = _build_caption(result)
        _vsent = await bot.send_video(
            chat_id=message.chat.id,
            video=FSInputFile(downloaded_path),
            caption=_vcap,
            supports_streaming=True,
            reply_markup=find_music_keyboard(lang),
            **extra,
        )
        if not applied_something:
            try:
                cache_put(url, "video", _vsent.video.file_id, _vcap)
            except Exception:
                pass
        await status.delete()

    except yt_dlp.utils.DownloadError as e:
        log.warning(f"Download xato: {e}")
        err_text = str(e).lower()

        # RASM post/karusel bo'lsa (Instagram, Twitter/X va h.k.), yt-dlp
        # "no video" turidagi xato beradi (u faqat video uchun mo'ljallangan).
        # Bunday holda gallery-dl orqali (rasm uchun mos vosita) qayta urinamiz.
        no_video_patterns = (
            "no video formats",
            "no video could be found",
            "there is no video in this post",
            "no video found",  # Facebook: post video emas (rasm) yoki yopiq
        )
        if any(p in err_text for p in no_video_patterns):
            try:
                # tmp_dir ICHIDA — finally'dagi rmtree bilan albatta tozalanadi.
                img_dir = tempfile.mkdtemp(dir=tmp_dir)
                image_paths = await asyncio.to_thread(
                    _download_images_gallery_dl_sync, url, img_dir
                )
                if image_paths:
                    await safe_edit(status, t("uploading", lang))
                    gd_caption = _build_image_caption(_extract_gallery_dl_caption(image_paths[0]))
                    if len(image_paths) == 1:
                        await bot.send_photo(
                            chat_id=message.chat.id, photo=FSInputFile(image_paths[0]),
                            caption=gd_caption,
                        )
                    else:
                        media = [InputMediaPhoto(media=FSInputFile(p)) for p in image_paths[:10]]
                        media[0].caption = gd_caption
                        await bot.send_media_group(chat_id=message.chat.id, media=media)
                    await status.delete()
                    for p in image_paths:
                        os.remove(p)
                    shutil.rmtree(img_dir, ignore_errors=True)
                    return
                shutil.rmtree(img_dir, ignore_errors=True)
            except Exception as ge:
                log.warning(f"gallery-dl zaxira usuli ham ishlamadi: {ge}")
                # gallery-dl "login sahifasiga qaytarish" xatosini bersa —
                # bu HAR DOIM ham post yopiq (private) degani emas (tajriba
                # shuni ko'rsatdi — ochiq postlarda ham chiqishi mumkin,
                # ko'pincha cookie/sessiya muammosi tufayli). Shuning uchun
                # aniq "profil yopiq" da'vosi o'rniga, umumiyroq
                # "tizimga kirish talab qilinadi" xabarini ko'rsatamiz.
                if "login" in str(ge).lower():
                    await safe_edit(status, t("login_required", lang))
                    await _maybe_alert_owner_ig_cookie_issue(bot, str(ge))
                    return
            await safe_edit(status, t("generic_error", lang))
            return

        # Instagram ba'zan bo'sh/noto'g'ri JSON qaytaradi va yt-dlp'ning
        # o'z extractori uni tushunolmay xato beradi ("Failed to parse
        # JSON"). Bu holatda gallery-dl'ning mustaqil scraper mexanizmi
        # orqali (rasm ham, video ham) qayta urinib ko'ramiz — u yt-dlp'dan
        # butunlay boshqacha ishlagani uchun ko'pincha muvaffaqiyatli bo'ladi.
        json_error_patterns = ("failed to parse json", "jsondecodeerror", "expecting value")
        # Story'larda yt-dlp ko'pincha "You need to log in" deb to'xtaydi —
        # bunda ham gallery-dl bilan qayta urinib ko'ramiz.
        ig_story_login = (
            "instagram.com" in url
            and "/stories/" in url
            and ("log in" in err_text or "login" in err_text)
        )
        # Instagram "HTTP Error 400: Bad Request" / "login required" — yt-dlp
        # extractori (yoki uning sessiyasi) Instagram tomonidan rad etilgan.
        # gallery-dl boshqa API yo'li bilan ishlagani uchun ko'pincha baribir
        # yuklay oladi — avval UNI sinaymiz, faqat u ham yiqilsa xato beramiz.
        ig_rejected = "instagram.com" in url and any(
            p in err_text for p in ("http error 400", "bad request", "login required",
                                     "rate-limit", "--cookies for the authentication")
        )
        # TikTok RASM postlari (tiktok.com/@user/photo/...) — yt-dlp ularni
        # umuman qo'llab-quvvatlamaydi ("Unsupported URL"), gallery-dl esa
        # rasmlarni yuklay oladi.
        tiktok_photo = "tiktok.com" in url and ("/photo/" in url or "unsupported url" in err_text)
        if tiktok_photo or (
            "instagram.com" in url
            and (ig_story_login or ig_rejected or any(p in err_text for p in json_error_patterns))
        ):
            try:
                media_dir = tempfile.mkdtemp(dir=tmp_dir)
                media_paths = await asyncio.to_thread(
                    _download_media_gallery_dl_sync, url, media_dir
                )
                if media_paths:
                    await safe_edit(status, t("uploading", lang))
                    video_exts = (".mp4", ".mov", ".webm")
                    gd_izoh = _extract_gallery_dl_caption(media_paths[0])
                    if len(media_paths) == 1:
                        p = media_paths[0]
                        if p.lower().endswith(video_exts):
                            gd_caption = _build_caption({"description": gd_izoh})
                            await bot.send_video(chat_id=message.chat.id, video=FSInputFile(p), caption=gd_caption)
                        else:
                            gd_caption = _build_image_caption(gd_izoh)
                            await bot.send_photo(chat_id=message.chat.id, photo=FSInputFile(p), caption=gd_caption)
                    else:
                        # Telegram albomida ko'pi bilan 10 ta fayl bo'ladi —
                        # TikTok rasm postlarida ko'proq bo'lishi mumkin, shuning
                        # uchun 10 tadan bo'lib yuboramiz (jami 30 tagacha).
                        first_is_video = media_paths[0].lower().endswith(video_exts)
                        album_caption = (
                            _build_caption({"description": gd_izoh}) if first_is_video
                            else _build_image_caption(gd_izoh)
                        )
                        for i in range(0, min(len(media_paths), 30), 10):
                            chunk = media_paths[i:i + 10]
                            media = [
                                InputMediaVideo(media=FSInputFile(p)) if p.lower().endswith(video_exts)
                                else InputMediaPhoto(media=FSInputFile(p))
                                for p in chunk
                            ]
                            if i == 0:
                                media[0].caption = album_caption
                            if len(media) == 1:
                                p = chunk[0]
                                if p.lower().endswith(video_exts):
                                    await bot.send_video(chat_id=message.chat.id, video=FSInputFile(p),
                                                         caption=media[0].caption)
                                else:
                                    await bot.send_photo(chat_id=message.chat.id, photo=FSInputFile(p),
                                                         caption=media[0].caption)
                            else:
                                await bot.send_media_group(chat_id=message.chat.id, media=media)
                    await status.delete()
                    for p in media_paths:
                        os.remove(p)
                    shutil.rmtree(media_dir, ignore_errors=True)
                    return
                shutil.rmtree(media_dir, ignore_errors=True)
            except Exception as ge:
                log.warning(f"gallery-dl zaxira usuli ham ishlamadi: {ge}")
                if "instagram.com" in url and (ig_rejected or "login" in str(ge).lower()):
                    await safe_edit(status, t("login_required", lang))
                    await _maybe_alert_owner_ig_cookie_issue(bot, str(ge))
                    return
            await safe_edit(status, t("generic_error", lang))
            return

        if "login" in err_text or "rate-limit" in err_text or "restricted" in err_text:
            await safe_edit(status, t("login_required", lang))
            if "instagram.com" in url:
                await _maybe_alert_owner_ig_cookie_issue(bot, str(e))
        else:
            await safe_edit(status, t("generic_error", lang))
    except Exception as e:
        import traceback
        log.error(f"Kutilmagan xato: turi={type(e).__name__}, tafsilot={e!r}")
        log.error(traceback.format_exc())
        await safe_edit(status, t("unexpected_error", lang))
    finally:
        # Vaqtinchalik fayllarni tozalash — serverda joy to'lib qolmasligi uchun.
        # MUHIM: avval faqat asosiy fayl o'chirilib, so'ng os.rmdir() chaqirilardi —
        # lekin papkada muqova (_thumb.jpg), gallery-dl metadata/.json va
        # yt-dlp qoldiqlari qolgani uchun rmdir jim muvaffaqiyatsiz bo'lib,
        # har bir so'rovdan keyin serverda papka to'planib borardi.
        if downloaded_path and os.path.exists(downloaded_path) and not downloaded_path.startswith(tmp_dir):
            try:
                os.remove(downloaded_path)
            except OSError:
                pass
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def main():
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=None))
    dp = Dispatcher()

    # MUHIM: caption_router `router`dan OLDIN include qilinishi shart —
    # shunda /caption va CaptionStates jarayonidagi xabarlar avval
    # caption_mode.py'dagi handlerlarga tekshiriladi.
    # clip_router eng birinchi: u faqat "YouTube havola + vaqt oralig'i" yoki
    # /clip jarayonidagi xabarlarni ushlaydi, oddiy havolalarga tegmaydi.
    # keys_router ENG BIRINCHI: u faqat aniq "key" so'zi va admin kalit
    # buyruqlarini (/addkey, /keys, /delkey, /clearkeys) ushlaydi —
    # kalit ichida havola bo'lsa ham boshqa bo'limlar uni olib ketmaydi.
    # wifi_router: faqat "/start wifi", /wifi, kontakt (raqam) va wifi_check'ni ushlaydi.
    dp.include_router(wifi_router)
    dp.include_router(keys_router)
    dp.include_router(clip_router)
    dp.include_router(caption_router)
    dp.include_router(router)
    dp.include_router(music_router)  # eng oxirida — qarang: music_mode.py

    from aiogram.types import BotCommand, BotCommandScopeDefault, BotCommandScopeChat
    default_commands = [
        BotCommand(command="start", description="Botni ishga tushirish / yordam"),
        BotCommand(command="setlogo", description="Watermark uchun yangi GIF logo o'rnatish"),
        BotCommand(command="logooff", description="Shaxsiy logoni o'chirish"),
        BotCommand(command="setoutro", description="Video oxiriga ulanadigan outro o'rnatish"),
        BotCommand(command="outrooff", description="Shaxsiy outro'ni o'chirish"),
        BotCommand(command="setposition", description="Logo videoda qayerda chiqishini tanlash"),
        BotCommand(command="caption", description="Videoga o'zbekcha titr qo'shish"),
        BotCommand(command="captionoff", description="Titr qo'shishni o'chirish"),
        BotCommand(command="clip", description="YouTube videodan kerakli qismni qirqib olish"),
        BotCommand(command="music", description="Musiqa qidirish va videodagi musiqani aniqlash"),
        BotCommand(command="wifi", description="Namcity Free WiFi uchun bepul kod olish"),
    ]
    # Hamma foydalanuvchi uchun umumiy (standart) buyruqlar ro'yxati —
    # cookies buyruqlari BU YERDA YO'Q, shuning uchun oddiy foydalanuvchilar
    # menyusida ko'rinmaydi.
    await bot.set_my_commands(default_commands, scope=BotCommandScopeDefault())

    # Faqat OWNER_CHAT_IDS'dagi shaxslar uchun — yuqoridagi ro'yxat +
    # cookies buyruqlari. Har bir admin uchun ALOHIDA (chat-scope) sozlanadi,
    # chunki Telegram bunday "faqat ma'lum shaxslarga" qamrovni global emas,
    # har bir chat_id uchun alohida talab qiladi.
    owner_commands = default_commands + [
        BotCommand(command="setcookies_ig", description="Instagram cookies'ni yangilash"),
        BotCommand(command="setcookies_yt", description="YouTube cookies'ni yangilash"),
        BotCommand(command="apify", description="Instagram API (Apify) krediti qancha qoldi"),
        BotCommand(command="addkey", description="Kalit qabul qilish rejimi (keyin kalitlarni ketma-ket yuboring)"),
        BotCommand(command="done", description="Kalit qabul qilishni tugatish"),
        BotCommand(command="keys", description="Kalitlar ro'yxati"),
        BotCommand(command="delkey", description="Kalitni o'chirish: /delkey RAQAM"),
        BotCommand(command="clearkeys", description="Barcha kalitlarni o'chirish"),
        BotCommand(command="pause", description="Kalit berishni to'xtatish (\"KEYlar yangilanmoqda\")"),
        BotCommand(command="resume", description="Kalit berishni qayta yoqish"),
        BotCommand(command="wifistat", description="WiFi: bugun berilgan kodlar"),
        BotCommand(command="wifilog", description="WiFi: kim qachon ulangan (raqam/MAC bo'yicha qidirish)"),
    ]
    for owner_id in OWNER_CHAT_IDS:
        try:
            await bot.set_my_commands(owner_commands, scope=BotCommandScopeChat(chat_id=owner_id))
        except Exception as e:
            log.warning(f"Admin ({owner_id}) uchun buyruqlar menyusini sozlashda xato: {e}")

    try:
        log.info(f"yt-dlp versiyasi: {yt_dlp.version.__version__}")
    except Exception as e:
        log.warning(f"yt-dlp versiyasini aniqlab bo'lmadi: {e}")

    # Apify krediti 80% / 100% ga yetganda yoki API pul/token xatosi
    # bersa — adminlarga (OWNER_CHAT_IDS) xabar.
    async def _alert_owners(text: str) -> None:
        for owner_id in OWNER_CHAT_IDS:
            try:
                await bot.send_message(owner_id, text)
            except Exception as e:
                log.warning(f"Adminga ({owner_id}) Apify xabarini yuborib bo'lmadi: {e}")

    _apify_monitor = ig_api.start_monitor(_alert_owners, os.path.dirname(os.path.abspath(DB_PATH)))

    # Namcity WiFi: router kodlarni shu HTTP server orqali oladi.
    try:
        await start_wifi_web()
    except Exception as e:
        log.warning(f"WiFi HTTP serverni ishga tushirib bo'lmadi: {e}")

    log.info("Video bot ishga tushmoqda...")
    await dp.start_polling(bot, allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    asyncio.run(main())