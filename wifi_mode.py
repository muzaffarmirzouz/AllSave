# -*- coding: utf-8 -*-
"""
📶 Namcity Free WiFi — bepul Wi-Fi uchun kod berish bo'limi.

Mijoz yo'li:
    1. Klubdagi "Namcity Free WiFi" ga ulanadi — MikroTik kirish sahifasi chiqadi.
    2. Sahifadagi tugma orqali botga keladi:  /start wifi  (yoki /wifi deb yozadi).
    3. Bot telefon raqamini so'raydi ("Raqamni yuborish" tugmasi — faqat O'Z raqami).
    4. Bot WIFI_CHANNELS dagi kanallarga a'zolikni tekshiradi.
    5. Hammasi joyida bo'lsa — 6 xonali kod beradi (kuniga WIFI_DAILY_LIMIT marta).
    6. Mijoz kodni kirish sahifasiga yozadi — internet WIFI_MINUTES daqiqaga ochiladi.

Router bilan bog'lanish (klub internetida tashqi IP yo'q — CGNAT, shuning
uchun server routerga ulana olmaydi; router o'zi serverdan so'raydi):
    GET /wifi/pending?key=WIFI_ROUTER_KEY
        -> so'nggi 15 daqiqada berilgan kodlar, "123456;654321;" ko'rinishida.
           Router har 10 soniyada so'raydi va yangi kodlarni hotspot
           foydalanuvchisi qilib qo'shadi (bor bo'lsa — o'tkazib yuboradi).
    GET /wifi/login.html  -> routerga yuklanadigan kirish sahifasi.
    GET /health           -> "ok" (Railway tekshiruvi uchun).

Muhit o'zgaruvchilari (Railway → Variables):
    WIFI_CHANNELS     = @kanal1,@kanal2   (bo'sh bo'lsa REQUIRED_CHANNEL ishlatiladi)
                        Bot har bir kanalda ADMIN bo'lishi shart.
    WIFI_ROUTER_KEY   = uzun maxfiy so'z (routerdagi skriptda ham xuddi shu)
    WIFI_DAILY_LIMIT  = 1     (bir raqamga kuniga necha marta)
    WIFI_MINUTES      = 60
    PORT              = Railway o'zi beradi

Har bir berilgan kod bazada telefon raqami, Telegram ID va vaqt bilan
saqlanadi (wifi_codes jadvali) — qonun talab qiladigan foydalanuvchi qaydi.
"""

import html
import logging
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from aiogram import Router, F, Bot
from aiogram.types import (
    Message, CallbackQuery, KeyboardButton, ReplyKeyboardMarkup,
    ReplyKeyboardRemove, InlineKeyboardMarkup, InlineKeyboardButton,
)
from aiohttp import web

from bot_ref import bot_mod

logger = logging.getLogger(__name__)

wifi_router = Router(name="wifi_mode")

TZ = timezone(timedelta(hours=5))  # Toshkent vaqti
PENDING_WINDOW_MIN = 15


def _env_channels() -> list:
    raw = os.environ.get("WIFI_CHANNELS", "").strip()
    if not raw:
        raw = os.environ.get("REQUIRED_CHANNEL", "").strip()
    out = []
    for c in raw.split(","):
        c = c.strip()
        if not c:
            continue
        if not c.startswith("@") and not c.lstrip("-").isdigit():
            c = "@" + c
        out.append(c)
    return out


def _router_key() -> str:
    return os.environ.get("WIFI_ROUTER_KEY", "").strip()


def _daily_limit() -> int:
    try:
        return max(1, int(os.environ.get("WIFI_DAILY_LIMIT", "1")))
    except ValueError:
        return 1


def _minutes() -> int:
    try:
        return max(5, int(os.environ.get("WIFI_MINUTES", "60")))
    except ValueError:
        return 60


# ------------------------------------------------------------------ matnlar

TEXTS = {
    "uz": {
        "ask_phone": (
            "📶 <b>Namcity Free WiFi</b>\n\n"
            "Bepul internet olish uchun telefon raqamingizni yuboring — "
            "pastdagi <b>«📱 Raqamni yuborish»</b> tugmasini bosing."
        ),
        "btn_phone": "📱 Raqamni yuborish",
        "not_own": "❗️ Iltimos, o'zingizning raqamingizni pastdagi tugma orqali yuboring.",
        "subscribe": (
            "Deyarli tayyor! Kodni olish uchun quyidagi kanallarga a'zo bo'ling, "
            "keyin <b>«✅ Tekshirish»</b> tugmasini bosing:"
        ),
        "btn_check": "✅ Tekshirish",
        "still_not": "Hali hamma kanallarga a'zo bo'lmadingiz 🙂",
        "limit": (
            "⏳ Bugungi bepul vaqtingizdan foydalangansiz.\n"
            "Ertaga yana {limit} marta bepul olishingiz mumkin."
        ),
        "code": (
            "✅ <b>Sizning Wi-Fi kodingiz:</b>\n\n"
            "<code>{code}</code>\n\n"
            "Kirish sahifasiga shu kodni yozing — internet <b>{minutes} daqiqaga</b> ochiladi.\n"
            "Kod 15 daqiqa ichida ishlatilishi kerak.\n\n"
            "Sahifa yopilib qolgan bo'lsa: Wi-Fi'dan uzilib, qayta ulaning."
        ),
        "error": "😕 Xatolik yuz berdi. Birozdan keyin /wifi deb qayta yozing.",
        "rules": (
            "⚠️ <b>Namcity Free WiFi qoidalari</b>\n\n"
            "🚫 Kattalar (18+) va diniy-ekstremistik saytlar bloklangan.\n"
            "📝 Har bir ulanish telefon raqamingiz bilan qayd etiladi.\n\n"
            "Kodni ishlatish bilan siz shu qoidalarga rozilik bildirasiz."
        ),
    },
    "ru": {
        "ask_phone": (
            "📶 <b>Namcity Free WiFi</b>\n\n"
            "Чтобы получить бесплатный интернет, отправьте свой номер телефона — "
            "нажмите кнопку <b>«📱 Отправить номер»</b> ниже."
        ),
        "btn_phone": "📱 Отправить номер",
        "not_own": "❗️ Пожалуйста, отправьте СВОЙ номер кнопкой ниже.",
        "subscribe": (
            "Почти готово! Чтобы получить код, подпишитесь на каналы ниже, "
            "затем нажмите <b>«✅ Проверить»</b>:"
        ),
        "btn_check": "✅ Проверить",
        "still_not": "Вы ещё не подписались на все каналы 🙂",
        "limit": (
            "⏳ Сегодня вы уже использовали бесплатное время.\n"
            "Завтра можно снова — {limit} раз(а) в день."
        ),
        "code": (
            "✅ <b>Ваш Wi-Fi код:</b>\n\n"
            "<code>{code}</code>\n\n"
            "Введите этот код на странице входа — интернет откроется на <b>{minutes} минут</b>.\n"
            "Код нужно использовать в течение 15 минут.\n\n"
            "Если страница закрылась: отключитесь от Wi-Fi и подключитесь снова."
        ),
        "error": "😕 Произошла ошибка. Попробуйте позже, написав /wifi.",
        "rules": (
            "⚠️ <b>Правила Namcity Free WiFi</b>\n\n"
            "🚫 Сайты для взрослых (18+) и религиозно-экстремистские сайты заблокированы.\n"
            "📝 Каждое подключение записывается вместе с вашим номером телефона.\n\n"
            "Используя код, вы соглашаетесь с этими правилами."
        ),
    },
}


def _lang(user_id: int) -> str:
    try:
        lang = bot_mod().get_user_lang(user_id)
    except Exception:
        lang = None
    return "ru" if lang == "ru" else "uz"


def wt(name: str, lang: str, **kw) -> str:
    text = (TEXTS.get(lang) or TEXTS["uz"]).get(name) or TEXTS["uz"][name]
    return text.format(**kw) if kw else text


# ------------------------------------------------------------------ baza

def _conn():
    conn = sqlite3.connect(bot_mod().DB_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS wifi_users ("
        " user_id INTEGER PRIMARY KEY,"
        " phone TEXT NOT NULL,"
        " username TEXT,"
        " first_name TEXT,"
        " created TEXT DEFAULT (datetime('now')))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS wifi_codes ("
        " code TEXT PRIMARY KEY,"
        " user_id INTEGER NOT NULL,"
        " phone TEXT NOT NULL,"
        " day TEXT NOT NULL,"
        " created_ts INTEGER NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS wifi_codes_ts ON wifi_codes(created_ts)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS wifi_sessions ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " ts INTEGER NOT NULL,"
        " code TEXT, phone TEXT, user_id INTEGER,"
        " mac TEXT, ip TEXT, event TEXT, cause TEXT)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS wifi_sessions_ts ON wifi_sessions(ts)")
    return conn


def _save_phone(user_id: int, phone: str, username, first_name):
    conn = _conn()
    conn.execute(
        "INSERT INTO wifi_users (user_id, phone, username, first_name) VALUES (?,?,?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET phone=excluded.phone, "
        "username=excluded.username, first_name=excluded.first_name",
        (user_id, phone, username, first_name),
    )
    conn.commit()
    conn.close()


def _get_phone(user_id: int):
    conn = _conn()
    row = conn.execute("SELECT phone FROM wifi_users WHERE user_id = ?", (user_id,)).fetchone()
    conn.close()
    return row[0] if row else None


def _today() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d")


def _used_today(user_id: int, phone: str) -> int:
    conn = _conn()
    n = conn.execute(
        "SELECT COUNT(*) FROM wifi_codes WHERE day = ? AND (user_id = ? OR phone = ?)",
        (_today(), user_id, phone),
    ).fetchone()[0]
    conn.close()
    return n


def _new_code(user_id: int, phone: str) -> str:
    conn = _conn()
    try:
        for _ in range(20):
            code = f"{secrets.randbelow(1000000):06d}"
            try:
                conn.execute(
                    "INSERT INTO wifi_codes (code, user_id, phone, day, created_ts) VALUES (?,?,?,?,?)",
                    (code, user_id, phone, _today(), int(datetime.now(timezone.utc).timestamp())),
                )
                conn.commit()
                return code
            except sqlite3.IntegrityError:
                continue  # shu kod oldin berilgan — boshqasini olamiz
        raise RuntimeError("bo'sh kod topilmadi")
    finally:
        conn.close()


def _pending_codes() -> list:
    since = int(datetime.now(timezone.utc).timestamp()) - PENDING_WINDOW_MIN * 60
    conn = _conn()
    rows = conn.execute(
        "SELECT code FROM wifi_codes WHERE created_ts >= ? ORDER BY created_ts", (since,)
    ).fetchall()
    conn.close()
    return [r[0] for r in rows]


def _log_session(code: str, mac: str, ip: str, event: str, cause: str):
    conn = _conn()
    row = conn.execute("SELECT user_id, phone FROM wifi_codes WHERE code = ?", (code,)).fetchone()
    uid, phone = (row[0], row[1]) if row else (None, None)
    conn.execute(
        "INSERT INTO wifi_sessions (ts, code, phone, user_id, mac, ip, event, cause) VALUES (?,?,?,?,?,?,?,?)",
        (int(datetime.now(timezone.utc).timestamp()), code, phone, uid, mac, ip, event, cause),
    )
    # 1 yildan eski yozuvlarni tozalaymiz
    conn.execute("DELETE FROM wifi_sessions WHERE ts < ?",
                 (int(datetime.now(timezone.utc).timestamp()) - 366 * 86400,))
    conn.commit()
    conn.close()


def _session_rows(query: str = "", limit: int = 30) -> list:
    conn = _conn()
    if query:
        q = "%" + query.replace("+", "").replace(" ", "") + "%"
        rows = conn.execute(
            "SELECT ts, code, phone, mac, ip, event, cause FROM wifi_sessions "
            "WHERE replace(phone,'+','') LIKE ? OR mac LIKE ? OR code LIKE ? "
            "ORDER BY id DESC LIMIT ?", (q, "%" + query.upper() + "%", q, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT ts, code, phone, mac, ip, event, cause FROM wifi_sessions "
            "ORDER BY id DESC LIMIT ?", (limit,),
        ).fetchall()
    conn.close()
    return rows


def _stats_today():
    conn = _conn()
    n = conn.execute("SELECT COUNT(*) FROM wifi_codes WHERE day = ?", (_today(),)).fetchone()[0]
    total_users = conn.execute("SELECT COUNT(*) FROM wifi_users").fetchone()[0]
    conn.close()
    return n, total_users


# ------------------------------------------------------------------ obuna

_ALERTED = {}


async def _alert_owners(bot: Bot, ch: str, err: str):
    now = datetime.now(timezone.utc).timestamp()
    if now - _ALERTED.get(ch, 0) < 3600:
        return
    _ALERTED[ch] = now
    for oid in getattr(bot_mod(), "OWNER_CHAT_IDS", []):
        try:
            await bot.send_message(
                oid,
                f"⚠️ WiFi: {ch} kanaliga obunani tekshirib bo'lmadi, mijozlar obunasiz kod olyapti.\n"
                f"Sabab: {err[:200]}\n\nBotni shu kanalga admin qiling yoki kanal nomini tekshiring.",
            )
        except Exception:
            pass


async def _missing_channels(bot: Bot, user_id: int) -> list:
    missing = []
    for ch in _env_channels():
        try:
            m = await bot.get_chat_member(chat_id=ch, user_id=user_id)
            if m.status in ("left", "kicked"):
                missing.append(ch)
        except Exception as e:
            # Bot kanalda admin emas yoki kanal nomi xato — mijozni to'xtatmaymiz,
            # lekin logga yozamiz (egasi tuzatishi uchun).
            logger.warning(f"WiFi: {ch} a'zoligini tekshirib bo'lmadi: {e}")
            await _alert_owners(bot, ch, str(e))
    return missing


def _subscribe_kb(channels: list, lang: str) -> InlineKeyboardMarkup:
    rows = []
    for i, ch in enumerate(channels, 1):
        url = f"https://t.me/{ch.lstrip('@')}"
        rows.append([InlineKeyboardButton(text=f"📢 {i}. {ch}", url=url)])
    rows.append([InlineKeyboardButton(text=wt("btn_check", lang), callback_data="wifi_check")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _issue_or_ask(message_target: Message, bot: Bot, user, lang: str):
    """Telefon bor deb hisoblanadi: obunani tekshiradi va kod beradi."""
    phone = _get_phone(user.id)
    if not phone:
        await _ask_phone(message_target, lang)
        return
    missing = await _missing_channels(bot, user.id)
    if missing:
        await message_target.answer(
            wt("subscribe", lang), parse_mode="HTML",
            reply_markup=_subscribe_kb(missing, lang),
        )
        return
    limit = _daily_limit()
    if _used_today(user.id, phone) >= limit:
        await message_target.answer(wt("limit", lang, limit=limit), parse_mode="HTML",
                                    reply_markup=ReplyKeyboardRemove())
        return
    try:
        code = _new_code(user.id, phone)
    except Exception as e:
        logger.error(f"WiFi kod yaratishda xato: {e}")
        await message_target.answer(wt("error", lang))
        return
    logger.info(f"WiFi kod berildi: user={user.id} phone={phone} code={code}")
    await message_target.answer(wt("rules", lang), parse_mode="HTML",
                                reply_markup=ReplyKeyboardRemove())
    await message_target.answer(
        wt("code", lang, code=html.escape(code), minutes=_minutes()),
        parse_mode="HTML", reply_markup=ReplyKeyboardRemove(),
    )


async def _ask_phone(message: Message, lang: str):
    kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=wt("btn_phone", lang), request_contact=True)]],
        resize_keyboard=True, one_time_keyboard=True,
    )
    await message.answer(wt("ask_phone", lang), parse_mode="HTML", reply_markup=kb)


# ------------------------------------------------------------------ handlerlar

@wifi_router.message(F.text.in_({"/start wifi", "/wifi", "/start WIFI"}))
async def cmd_wifi(message: Message, bot: Bot):
    try:
        bot_mod().track_user(message.from_user.id, message.from_user.username)
    except Exception:
        pass
    lang = _lang(message.from_user.id)
    if not _get_phone(message.from_user.id):
        await _ask_phone(message, lang)
        return
    await _issue_or_ask(message, bot, message.from_user, lang)


@wifi_router.message(F.contact)
async def on_contact(message: Message, bot: Bot):
    lang = _lang(message.from_user.id)
    c = message.contact
    if not c or c.user_id != message.from_user.id:
        await message.answer(wt("not_own", lang))
        return
    phone = c.phone_number if c.phone_number.startswith("+") else "+" + c.phone_number
    _save_phone(message.from_user.id, phone, message.from_user.username, message.from_user.first_name)
    await _issue_or_ask(message, bot, message.from_user, lang)


@wifi_router.callback_query(F.data == "wifi_check")
async def cb_check(callback: CallbackQuery, bot: Bot):
    lang = _lang(callback.from_user.id)
    missing = await _missing_channels(bot, callback.from_user.id)
    if missing:
        await callback.answer(wt("still_not", lang), show_alert=True)
        return
    await callback.answer()
    try:
        await callback.message.delete()
    except Exception:
        pass
    await _issue_or_ask(callback.message, bot, callback.from_user, lang)


@wifi_router.message(F.text == "/wifistat")
async def cmd_wifistat(message: Message):
    owners = getattr(bot_mod(), "OWNER_CHAT_IDS", [])
    if message.from_user.id not in owners:
        return
    n, total = _stats_today()
    ch = ", ".join(_env_channels()) or "—"
    await message.answer(
        f"📶 Namcity Free WiFi\n\nBugun berilgan kodlar: {n}\n"
        f"Raqam qoldirganlar (jami): {total}\nKanallar: {ch}\n"
        f"Router kaliti: {'bor ✅' if _router_key() else 'YO‘Q ❌'}"
    )


@wifi_router.message(F.text.startswith("/wifilog"))
async def cmd_wifilog(message: Message):
    owners = getattr(bot_mod(), "OWNER_CHAT_IDS", [])
    if message.from_user.id not in owners:
        return
    parts = (message.text or "").split(maxsplit=1)
    query = parts[1].strip() if len(parts) > 1 else ""
    rows = _session_rows(query, 40 if query else 30)
    if not rows:
        await message.answer("📶 WiFi jurnali: hech narsa topilmadi.")
        return
    lines = []
    for ts, code, phone, mac, ip, event, cause in rows:
        t = datetime.fromtimestamp(ts, TZ).strftime("%d.%m %H:%M")
        mark = "🟢 kirdi" if event == "in" else "🔴 chiqdi"
        extra = f" ({cause})" if event != "in" and cause else ""
        lines.append(f"{t} {mark}{extra}\n   {phone or '?'} · {mac or '?'} · kod {code}")
    head = f"📶 WiFi jurnali" + (f" — «{html.escape(query)}»" if query else " (oxirgi 30)")
    text = head + "\n\n" + "\n".join(html.escape(l) for l in lines)
    await message.answer(text[:4000])


# ------------------------------------------------------------------ HTTP (router uchun)

LOGIN_HTML = """<!DOCTYPE html>
<html lang="uz"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="pragma" content="no-cache">
<meta http-equiv="expires" content="-1">
<title>Namcity Free WiFi</title>
<style>
*{box-sizing:border-box}
body{margin:0;min-height:100vh;font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;
background:#0d0f14;color:#f2f2f2;display:flex;align-items:center;justify-content:center;padding:20px}
.card{width:100%;max-width:380px;background:#171a22;border:1px solid #262a35;border-radius:18px;padding:28px 22px;text-align:center}
h1{margin:0 0 4px;font-size:26px;letter-spacing:.5px}
h1 span{color:#ff3b4f}
.sub{margin:0 0 22px;color:#9aa0ad;font-size:15px}
.step{background:#0f1218;border-radius:12px;padding:14px;margin:0 0 14px;text-align:left;font-size:15px;line-height:1.45}
.step b{color:#fff}
a.tg{display:block;background:#2aa3e0;color:#fff;text-decoration:none;font-weight:600;
border-radius:12px;padding:14px;margin:0 0 18px;font-size:16px}
input{width:100%;font-size:26px;letter-spacing:8px;text-align:center;padding:14px;border-radius:12px;
border:1px solid #333a48;background:#0f1218;color:#fff;margin:0 0 12px}
button{width:100%;background:#ff3b4f;color:#fff;border:0;border-radius:12px;padding:15px;font-size:17px;font-weight:700}
.err{color:#ff6b7a;margin:0 0 12px;font-size:14px}
.foot{margin-top:18px;color:#6b7280;font-size:12px}
</style></head>
<body><div class="card">
<h1>NAMCITY <span>FREE</span> WIFI</h1>
<p class="sub">2 soat bepul internet</p>
<div class="step"><b>1.</b> Telegram'da kod oling — botga <b>/wifi</b> deb yozing yoki pastdagi tugmani bosing.</div>
<a class="tg" href="https://t.me/__BOT__?start=wifi">📲 Telegram'da kod olish</a>
<div class="step"><b>2.</b> Botdan kelgan 6 xonali kodni shu yerga yozing:</div>
$(if error)<p class="err">Kod noto'g'ri yoki eskirgan. Yangi kod oling.</p>$(endif)
<form name="login" action="$(link-login-only)" method="post" onsubmit="return go()">
<input type="hidden" name="dst" value="$(link-orig)">
<input type="hidden" name="popup" value="false">
<input type="hidden" name="username" value="">
<input type="hidden" name="password" value="">
<input id="code" inputmode="numeric" pattern="[0-9]*" maxlength="6" placeholder="••••••" autocomplete="one-time-code">
<button type="submit">Internetga ulanish</button>
</form>
<p class="foot">Namcity Games · Telegram ochilmasa, ilovani o'zingiz oching va @__BOT__ ga /wifi yozing</p>
</div>
<script>
function go(){var c=document.getElementById('code').value.replace(/\\D/g,'');
if(c.length!==6){alert('6 xonali kodni yozing');return false;}
document.login.username.value=c;document.login.password.value=c;return true;}
</script>
</body></html>
"""


def _login_html() -> str:
    tag = getattr(bot_mod(), "BOT_USERNAME_TAG", "@AllSaveUz_Bot").lstrip("@")
    return LOGIN_HTML.replace("__BOT__", tag)


async def _h_pending(request: web.Request):
    key = _router_key()
    if not key or request.query.get("key") != key:
        return web.Response(status=403, text="forbidden")
    codes = _pending_codes()
    return web.Response(text="".join(c + ";" for c in codes), content_type="text/plain")


async def _h_log(request: web.Request):
    key = _router_key()
    q = request.query
    if not key or q.get("key") != key:
        return web.Response(status=403, text="forbidden")
    code = (q.get("code") or "")[:20]
    if code:
        try:
            _log_session(code, (q.get("mac") or "")[:20].upper(), (q.get("ip") or "")[:40],
                         "in" if q.get("ev") == "in" else "out", (q.get("cause") or "")[:60])
        except Exception as e:
            logger.error(f"WiFi jurnal xatosi: {e}")
    return web.Response(text="ok")


async def _h_login(request: web.Request):
    return web.Response(text=_login_html(), content_type="text/html", charset="utf-8")


async def _h_health(request: web.Request):
    return web.Response(text="ok")


async def start_wifi_web():
    """Bot bilan bir jarayonda kichik HTTP server (Railway PORT)."""
    app = web.Application()
    app.router.add_get("/wifi/pending", _h_pending)
    app.router.add_get("/wifi/login.html", _h_login)
    app.router.add_get("/wifi/log", _h_log)
    app.router.add_get("/health", _h_health)
    app.router.add_get("/", _h_health)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    port = int(os.environ.get("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info(f"WiFi HTTP server {port}-portda ishga tushdi")
    return runner
