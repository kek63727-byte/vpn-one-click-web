"""Хендлеры режима «пак без локаций».

Подключение в bot.py / handlers:

    from handlers_pack import router as pack_router
    dp.include_router(pack_router)

Или скопируй колбэки в handlers_user.py (имена cb_period_pack / cb_packbuy).

Требует: db, texts, price_rub, _lang, _rate, _loyalty_pct, _switch_floor,
_resolve_discount, _consume_promo, _edit, balance_kb, main_menu_kb (из вашего проекта).
"""

from __future__ import annotations

import logging
from datetime import datetime

from aiogram import F, Router, Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

log = logging.getLogger(__name__)
router = Router(name="pack")

# --- подтягиваем общие зависимости проекта ---
import db
import texts
from payments import price_rub

try:
    from handlers_user import (
        _lang,
        _rate,
        _loyalty_pct,
        _switch_floor,
        _resolve_discount,
        _consume_promo,
        _edit,
        _tt,
        balance_kb,
    )
except ImportError:
    # минимальные заглушки, если подключаете иначе
    async def _lang(uid): return "ru"
    async def _rate(lang): return 1.0
    async def _loyalty_pct(uid): return 0
    def _switch_floor(data, plan): return 0
    async def _resolve_discount(uid, full, code, pct, floor):
        return 0, code, 0
    async def _consume_promo(code, uid): pass
    async def _edit(call, text, kb=None):
        try:
            await call.message.edit_text(text, reply_markup=kb)
        except Exception:
            await call.message.answer(text, reply_markup=kb)
    def _tt(lang, ru, en): return en if lang == "en" else ru
    def balance_kb(lang): return None


def _skip_location() -> bool:
    try:
        from config import SKIP_LOCATION_PICK
        return bool(SKIP_LOCATION_PICK)
    except Exception:
        return True


@router.callback_query(F.data.startswith("per:"))
async def cb_period_pack(call: CallbackQuery, state: FSMContext):
    """После выбора периода — сразу кнопка оплаты пака (без стран)."""
    if not _skip_location():
        await call.answer()
        return  # пусть сработает старый handlers_user.cb_period (если не вырезан)

    lang = await _lang(call.from_user.id)
    rate = await _rate(lang)
    _, plan, devices, period = call.data.split(":")
    devices = int(devices)
    full = price_rub(plan, devices, period)
    loy = await _loyalty_pct(call.from_user.id)
    floor = _switch_floor(await state.get_data(), plan)
    disc = full * max(loy, floor) // 100
    to_show = full - disc

    kb = InlineKeyboardBuilder()
    kb.button(
        text=_tt(lang, f"💳 Купить — {texts.money(to_show, lang, rate)}",
                 f"💳 Buy — {texts.money(to_show, lang, rate)}"),
        callback_data=f"packbuy:{plan}:{devices}:{period}",
    )
    kb.button(
        text=_tt(lang, "🎟 Промокод", "🎟 Promo code"),
        callback_data=f"promoask:{plan}:{devices}:{period}",
    )
    kb.button(text=_tt(lang, "⬅️ Назад", "⬅️ Back"), callback_data=f"dev:{plan}:{devices}")
    kb.adjust(1)

    try:
        summary = texts.order_summary(plan, devices, period, full, disc, lang, rate)
    except Exception:
        summary = f"{plan} × {devices} / {period}\n{full} ₽"
    note = _tt(
        lang,
        "\n\n🌐 <i>Пак серверов (Happ / INCY). После оплаты придёт ссылка.</i>",
        "\n\n🌐 <i>Server pack (Happ / INCY). You'll get a link after payment.</i>",
    )
    await _edit(call, summary + note, kb.as_markup())
    await call.answer()


@router.callback_query(F.data.startswith("packbuy:"))
async def cb_packbuy(call: CallbackQuery, bot: Bot, state: FSMContext):
    lang = await _lang(call.from_user.id)
    rate = await _rate(lang)
    _, plan, devices, period = call.data.split(":")
    devices = int(devices)
    full = price_rub(plan, devices, period)
    data = await state.get_data()
    promo_code = data.get("promo_code")
    promo_percent = data.get("promo_percent", 0)
    if data.get("promo_ctx") != f"{plan}:{devices}:{period}":
        promo_code, promo_percent = None, 0
    promo_disc, promo_code, _eff = await _resolve_discount(
        call.from_user.id, full, promo_code, promo_percent, _switch_floor(data, plan)
    )
    to_pay = full - promo_disc
    bal = await db.get_balance(call.from_user.id)

    if bal < to_pay:
        await state.update_data(pending={
            "type": "pack", "plan": plan, "devices": devices, "period": period,
            "promo_code": promo_code, "full": full, "promo_disc": promo_disc, "to_pay": to_pay,
        })
        await call.answer()
        try:
            msg = texts.need_topup(texts.money(to_pay, lang, rate), texts.money(bal, lang, rate), lang)
        except Exception:
            msg = _tt(lang, f"Нужно пополнить баланс: {to_pay} ₽ (сейчас {bal} ₽)",
                      f"Top up required: {to_pay} (balance {bal})")
        await _edit(call, msg, balance_kb(lang))
        return

    await call.answer(_tt(lang, "⏳ Выдаём подписку…", "⏳ Provisioning…"))

    try:
        from provision import fulfill_pack_purchase, send_links_to_user
        result = await fulfill_pack_purchase(
            user_id=call.from_user.id,
            plan=plan,
            devices=devices,
            period=period,
            full_rub=full,
            discount_rub=promo_disc,
            to_pay=to_pay,
            promo_code=promo_code,
            deduct=True,
        )
        if promo_code:
            await _consume_promo(promo_code, call.from_user.id)
        await state.clear()
        await send_links_to_user(bot, call.from_user.id, result["config_ids"], lang)
    except RuntimeError as e:
        code = str(e)
        if code == "insufficient_balance":
            await call.message.answer(_tt(lang, "Недостаточно средств.", "Not enough balance."))
        elif code == "no_stock":
            await call.message.answer(
                _tt(lang, "😔 Нет свободных паков. Напиши в поддержку.",
                    "😔 No free packs. Contact support.")
            )
        else:
            await call.message.answer(_tt(lang, f"Ошибка: {e}", f"Error: {e}"))
        return
    except Exception as e:
        log.exception("packbuy failed")
        await call.message.answer(
            _tt(lang, f"Ошибка выдачи: {e}", f"Provision error: {e}")
        )
        return

    try:
        from config import WEBAPP_URL
    except Exception:
        WEBAPP_URL = ""
    if WEBAPP_URL:
        kb = InlineKeyboardBuilder()
        kb.button(
            text=_tt(lang, "📲 Открыть мини апп", "📲 Open app"),
            web_app=WebAppInfo(url=WEBAPP_URL),
        )
        await call.message.answer(
            _tt(lang, "✅ <b>Готово!</b> Ссылка выше.", "✅ <b>Done!</b> Link above."),
            reply_markup=kb.as_markup(),
        )
    else:
        await call.message.answer(_tt(lang, "✅ <b>Готово!</b>", "✅ <b>Done!</b>"))
