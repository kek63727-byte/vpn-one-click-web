"""Простая выдача: склад ссылок → если пусто, ручная выдача админом."""

from __future__ import annotations

import logging
from datetime import datetime

from aiogram import Bot
from aiogram.utils.keyboard import InlineKeyboardBuilder

import db
from config import ADMIN_IDS, PERIOD_DAYS, SALES_LOG_CHAT_ID

log = logging.getLogger("simple_fulfill")


def _days(period: str) -> int:
    return int(PERIOD_DAYS.get(period, 30))


def _is_trial(period: str) -> bool:
    return (period or "").lower() == "trial"


async def notify_admins(bot: Bot, text: str, reply_markup=None):
    targets = list(ADMIN_IDS)
    if SALES_LOG_CHAT_ID:
        try:
            targets.append(int(SALES_LOG_CHAT_ID))
        except Exception:
            pass
    for chat_id in targets:
        try:
            await bot.send_message(chat_id, text, reply_markup=reply_markup)
        except Exception as e:
            log.warning("notify %s failed: %s", chat_id, e)


async def deliver_link_to_user(bot: Bot, user_id: int, cfg: dict, lang: str = "ru"):
    """Отправить ссылку клиенту."""
    from pack_delivery import send_pack

    try:
        exp = datetime.fromisoformat(str(cfg.get("expires_at") or "").replace("Z", ""))
    except Exception:
        exp = datetime.utcnow()

    class _T:
        async def answer(self, *a, **kw):
            return await bot.send_message(user_id, *a, **kw)

        async def answer_document(self, document, caption=None, **kw):
            return await bot.send_document(user_id, document, caption=caption, **kw)

        async def answer_video(self, video, caption=None, **kw):
            return await bot.send_video(user_id, video, caption=caption, **kw)

    await send_pack(_T(), cfg, exp, 1, 1, lang)

    # короткое подтверждение после выдачи
    try:
        if _is_trial(cfg.get("period") or ""):
            msg = (
                "✅ <b>Твой триал готов</b> — ссылка выше 👆\nПриятного теста!"
                if lang != "en"
                else "✅ <b>Your trial is ready</b> — link above 👆\nEnjoy!"
            )
        else:
            msg = (
                "✅ <b>Готово!</b> Ссылка выше 👆"
                if lang != "en"
                else "✅ <b>Done!</b> Link above 👆"
            )
        await bot.send_message(user_id, msg)
    except Exception:
        pass


async def fulfill_after_payment(
    bot: Bot,
    *,
    user_id: int,
    plan: str,
    devices: int,
    period: str,
    amount_rub: int,
    order_id: int | None = None,
    lang: str = "ru",
) -> dict:
    """
    Главная точка после оплаты.
    1) Пытаемся взять ссылку со склада
    2) Если нет — создаём pending и просим админа вставить ссылку
    """
    devices = max(1, int(devices or 1))
    period = period or "month"
    plan = plan or "standard"
    amount_rub = int(amount_rub or 0)
    is_trial = _is_trial(period)

    taken_ids: list[int] = []
    links_cfg: list[dict] = []

    for _ in range(devices):
        row = await db.take_one_free_link(user_id)
        if not row:
            break
        sold = await db.mark_link_sold(row["id"], user_id, plan, period, _days(period))
        if sold:
            taken_ids.append(sold["id"])
            links_cfg.append(sold)

    # ── хватило со склада — выдаём сразу ──
    if len(links_cfg) >= devices:
        for cfg in links_cfg:
            try:
                await deliver_link_to_user(bot, user_id, cfg, lang)
            except Exception:
                log.exception("deliver failed cfg=%s", cfg.get("id"))

        label = "ТРИАЛ" if is_trial else "Автовыдача"
        await notify_admins(
            bot,
            f"✅ <b>{label}</b>\n"
            f"Клиент: <code>{user_id}</code>\n"
            f"Тариф: {plan} · {devices} устр · {period}\n"
            f"Сумма: {amount_rub} ₽\n"
            f"Заказ: {order_id or '—'}\n"
            f"Выдано ссылок: {len(links_cfg)}",
        )
        return {"mode": "auto", "config_ids": taken_ids}

    # ── частично взяли — откат в free ──
    for cfg in links_cfg:
        try:
            async with __import__("aiosqlite").connect(db.DB_PATH) as dbx:
                await dbx.execute(
                    "UPDATE configs SET status='free', user_id=NULL, reserved_at=NULL, "
                    "sold_at=NULL, expires_at=NULL, plan=NULL, period=NULL WHERE id=?",
                    (cfg["id"],),
                )
                await dbx.commit()
        except Exception:
            log.exception("rollback link %s", cfg.get("id"))

    # ── ручная выдача ──
    pid = await db.create_pending_fulfill(
        user_id, order_id, plan, devices, period, amount_rub
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="📤 Вставить ссылку", callback_data=f"mfulfill:{pid}")
    kb.button(text="👤 Карточка", callback_data=f"acard:{user_id}")
    kb.adjust(1)

    if is_trial:
        admin_text = (
            f"🎁 <b>НУЖНА ВЫДАЧА ТРИАЛА</b>\n"
            f"Заявка #{pid}\n"
            f"Клиент: <code>{user_id}</code>\n"
            f"Тариф: <b>{plan}</b> · {devices} устр · trial\n"
            f"Сумма: <b>{amount_rub} ₽</b>\n"
            f"Заказ: {order_id or '—'}\n\n"
            f"⏱ Клиент ждёт ссылку на триал (~15 мин).\n"
            f"Нажми «Вставить ссылку» и пришли https."
        )
        if lang == "en":
            user_text = (
                "🎁 <b>Trial payment received!</b>\n\n"
                "We'll send your trial link <b>in this chat</b> "
                "within <b>~15 minutes</b>.\n\n"
                "Please stay here — the message will arrive automatically."
            )
        else:
            user_text = (
                "🎁 <b>Оплата триала прошла!</b>\n\n"
                "Ссылку на пробный доступ пришлём <b>в этот чат</b> "
                "в течение <b>~15 минут</b>.\n\n"
                "Никуда уходить не нужно — сообщение придёт сюда само."
            )
    else:
        admin_text = (
            f"🛒 <b>НУЖНА РУЧНАЯ ВЫДАЧА</b>\n"
            f"Заявка #{pid}\n"
            f"Клиент: <code>{user_id}</code>\n"
            f"Тариф: <b>{plan}</b> · {devices} устр · {period}\n"
            f"Сумма: <b>{amount_rub} ₽</b>\n"
            f"Заказ: {order_id or '—'}\n\n"
            f"Склад пуст. Нажми «Вставить ссылку» и пришли https-ссылку."
        )
        if lang == "en":
            user_text = (
                "✅ <b>Payment received!</b>\n\n"
                "We're preparing your access — usually a few minutes.\n"
                "The link will arrive here as a message."
            )
        else:
            user_text = (
                "✅ <b>Оплата получена!</b>\n\n"
                "Сейчас готовим доступ — обычно это несколько минут.\n"
                "Ссылка придёт сюда сообщением."
            )

    await notify_admins(bot, admin_text, reply_markup=kb.as_markup())

    try:
        await bot.send_message(user_id, user_text)
    except Exception:
        pass

    return {"mode": "manual", "pending_id": pid}
