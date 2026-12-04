"""Выдача пака: ссылка (Happ / INCY) или JSON.

Подключается из handlers_user._send_vless_config и send_config_to.
Не трогает WireGuard-путь.
"""

from __future__ import annotations

import html as _html
from datetime import datetime

from aiogram.types import BufferedInputFile
from aiogram.utils.keyboard import InlineKeyboardBuilder

try:
    from utils import happ_open_url, sub_token
except Exception:  # pragma: no cover
    happ_open_url = None
    sub_token = None

try:
    from config import WEBAPP_URL, PACK_REGION
except Exception:
    WEBAPP_URL = ""
    PACK_REGION = "Pack"


def is_sub_link(text: str | None) -> bool:
    t = (text or "").strip()
    return t.startswith("http://") or t.startswith("https://")


def pack_public_url(cfg: dict) -> str | None:
    """URL, который отдаём пользователю.

    1) Если в config_text уже https-ссылка панели (WireCat и т.п.) — её.
    2) Иначе, если это JSON и есть наш /sub/ — публичная sub-ссылка.
    """
    text = (cfg.get("config_text") or "").strip()
    if is_sub_link(text):
        return text

    # Свой subscription endpoint (если WEBAPP_URL и token доступны)
    cid = cfg.get("id")
    if not cid or not WEBAPP_URL:
        return None
    try:
        from utils import sub_token as _st
        tok = _st(int(cid))
        base = WEBAPP_URL.rstrip("/")
        return f"{base}/sub/{int(cid)}/{tok}"
    except Exception:
        return None


def _tt(lang: str, ru: str, en: str) -> str:
    return en if lang == "en" else ru


def delivery_caption(cfg: dict, expires: datetime, idx: int, total: int, lang: str = "ru") -> str:
    exp = expires.strftime("%d.%m.%Y %H:%M UTC") if expires else "—"
    n = f" ({idx}/{total})" if total and total > 1 else ""
    if lang == "en":
        return (
            f"✅ <b>Subscription ready</b>{n}\n"
            f"⏳ Until: <code>{exp}</code>\n\n"
            f"Open the link → choose <b>Happ</b> or <b>INCY</b> → "
            f"<b>Add subscription</b>. The full server pack will appear in the app."
        )
    return (
        f"✅ <b>Подписка готова</b>{n}\n"
        f"⏳ До: <code>{exp}</code>\n\n"
        f"Открой ссылку → выбери <b>Happ</b> или <b>INCY</b> → "
        f"<b>Добавить подписку</b>. Весь пак серверов подтянется в приложение."
    )


def delivery_kb(url: str, cfg: dict, lang: str = "ru"):
    kb = InlineKeyboardBuilder()
    kb.button(
        text=_tt(lang, "🔗 Открыть кабинет / ссылку", "🔗 Open subscription link"),
        url=url,
    )
    # Happ open через нашу промежуточную страницу (если config — не внешняя панель)
    if happ_open_url and cfg.get("id") and not is_sub_link(cfg.get("config_text")):
        try:
            kb.button(
                text=_tt(lang, "📲 Открыть в Happ", "📲 Open in Happ"),
                url=happ_open_url(int(cfg["id"])),
            )
        except Exception:
            pass
    kb.adjust(1)
    return kb.as_markup()


async def send_pack(target, cfg: dict, expires: datetime, idx: int = 1, total: int = 1, lang: str = "ru"):
    """Главная выдача VLESS/пака: приоритет — ссылка, иначе JSON как раньше."""
    text = (cfg.get("config_text") or "").strip()
    url = pack_public_url(cfg)
    caption = delivery_caption(cfg, expires, idx, total, lang)

    if url:
        body = (
            f"{caption}\n\n"
            f"🔗 <code>{_html.escape(url)}</code>"
        )
        await target.answer(body, reply_markup=delivery_kb(url, cfg, lang), disable_web_page_preview=True)
        return

    # Fallback: сырой JSON (старое поведение)
    if lang == "en":
        hint = "👇 <b>Your config</b> — tap to copy"
        howto = (
            "📲 <b>Setup — Happ / INCY</b>\n"
            "1) Copy the config\n"
            "2) Open the app → Add from clipboard / Import"
        )
    else:
        hint = "👇 <b>Твой конфиг</b> — нажми, чтобы скопировать"
        howto = (
            "📲 <b>Настройка — Happ / INCY</b>\n"
            "1) Скопируй конфиг\n"
            "2) Открой приложение → Импорт из буфера"
        )
    await target.answer(f"{caption}\n\n{howto}")
    if len(text) <= 3500:
        await target.answer(f"{hint}\n<code>{_html.escape(text)}</code>")
    else:
        filename = f"pack_{cfg.get('id', 0)}.json"
        await target.answer_document(
            BufferedInputFile(text.encode(), filename=filename),
            caption=hint,
        )
