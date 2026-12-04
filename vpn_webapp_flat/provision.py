"""Выдача подписок: Remnawave API или склад.

Использование из handlers_user / app.py:

    from provision import fulfill_pack_purchase

    result = await fulfill_pack_purchase(
        user_id=telegram_id,
        plan="ultimate",
        devices=1,
        period="month",
        full_rub=...,
        discount_rub=...,
        to_pay=...,
        promo_code=None,
    )
    # result["config_ids"], result["order_id"], result["links"]
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

log = logging.getLogger("provision")


def _period_days(period: str) -> int:
    try:
        from config import PERIOD_DAYS
        return int(PERIOD_DAYS.get(period, 30))
    except Exception:
        return {"trial": 3, "month": 30, "year": 365}.get(period, 30)


def _pack_region() -> str:
    try:
        from config import PACK_REGION
        return PACK_REGION
    except Exception:
        return "Pack"


def _rw_enabled() -> bool:
    try:
        from config import REMNAWAVE_ENABLED
        return bool(REMNAWAVE_ENABLED)
    except Exception:
        return False


async def fulfill_pack_purchase(
    *,
    user_id: int,
    plan: str,
    devices: int,
    period: str,
    full_rub: int,
    discount_rub: int,
    to_pay: int,
    promo_code: str | None = None,
    deduct: bool = True,
) -> dict[str, Any]:
    """Списание (опционально) → создание пака(ов) → заказ paid.

    Возвращает:
      order_id, config_ids, links, source ('remnawave'|'stock')
    """
    import db

    devices = max(1, int(devices))
    days = _period_days(period)
    region = _pack_region()

    if deduct and to_pay > 0:
        ok = await db.deduct_balance(user_id, to_pay)
        if not ok:
            raise RuntimeError("insufficient_balance")

    config_ids: list[int] = []
    links: list[str] = []
    source = "stock"

    try:
        if _rw_enabled():
            source = "remnawave"
            from remnawave import provision_many

            slots = await provision_many(telegram_id=user_id, days=days, count=devices)
            for s in slots:
                row = await _save_sold_link(
                    user_id=user_id,
                    url=s["subscription_url"],
                    plan=plan,
                    period=period,
                    days=days,
                    region=region,
                    external_id=s.get("uuid"),
                )
                config_ids.append(row["id"])
                links.append(s["subscription_url"])
        else:
            reserved = await db.reserve_pack(devices, user_id, region)
            if not reserved:
                reserved = await db.reserve_pack(devices, user_id, region=None)
            if not reserved:
                if deduct and to_pay > 0:
                    await db.add_balance(user_id, to_pay)
                raise RuntimeError("no_stock")
            config_ids = [c["id"] for c in reserved]
            for cid in config_ids:
                await db.mark_sold(cid, user_id, plan, period)
                cfg = await db.get_config(cid)
                if cfg and cfg.get("config_text"):
                    links.append(cfg["config_text"])
    except Exception:
        if deduct and to_pay > 0 and source == "remnawave":
            try:
                await db.add_balance(user_id, to_pay)
            except Exception:
                log.exception("rollback balance failed")
        raise

    order_id = await db.create_order(
        user_id, plan, devices, period, region, config_ids,
        full_rub, discount_rub, to_pay,
    )
    if promo_code:
        try:
            await db.set_order_promo(order_id, promo_code)
        except Exception:
            pass
    await db.set_order_status(order_id, "paid")

    return {
        "order_id": order_id,
        "config_ids": config_ids,
        "links": links,
        "source": source,
        "days": days,
        "region": region,
    }


async def _save_sold_link(
    *,
    user_id: int,
    url: str,
    plan: str,
    period: str,
    days: int,
    region: str,
    external_id: str | None,
) -> dict:
    """Пишет sold-конфиг. Использует db.add_sold_subscription_link если есть, иначе raw SQL."""
    import db

    if hasattr(db, "add_sold_subscription_link"):
        return await db.add_sold_subscription_link(
            user_id,
            url,
            plan=plan,
            period=period,
            days=days,
            region=region,
            source="remnawave",
            external_id=external_id,
        )

    # fallback: прямой insert через db helpers
    import aiosqlite
    from db import DB_PATH, iso, now

    exp = now() + timedelta(days=max(1, int(days)))
    src = f"remnawave:{external_id}" if external_id else "remnawave"
    async with aiosqlite.connect(DB_PATH) as conn:
        cur = await conn.execute(
            "INSERT INTO configs(region, config_text, is_premium, is_trial, status, config_type, "
            "user_id, plan, period, source, created_at, sold_at, expires_at) "
            "VALUES(?,?,0,0,'sold','vless',?,?,?,?,?,?,?)",
            (region, url, user_id, plan, period, src, iso(now()), iso(now()), iso(exp)),
        )
        await conn.commit()
        cid = cur.lastrowid
        conn.row_factory = aiosqlite.Row
        row = await (await conn.execute("SELECT * FROM configs WHERE id=?", (cid,))).fetchone()
        return dict(row)


async def send_links_to_user(bot, user_id: int, config_ids: list[int], lang: str = "ru"):
    """Отправить ссылки в Telegram (через pack_delivery / _send_config)."""
    import db
    from pack_delivery import send_pack

    class _T:
        async def answer(self, *a, **kw):
            return await bot.send_message(user_id, *a, **kw)

        async def answer_document(self, document, caption=None, **kw):
            return await bot.send_document(user_id, document, caption=caption, **kw)

    target = _T()
    total = len(config_ids)
    for idx, cid in enumerate(config_ids, start=1):
        cfg = await db.get_config(cid)
        if not cfg:
            continue
        try:
            exp = datetime.fromisoformat(str(cfg.get("expires_at") or "").replace("Z", ""))
        except Exception:
            exp = datetime.utcnow()
        try:
            await send_pack(target, cfg, exp, idx, total, lang)
        except Exception:
            log.exception("send link cfg=%s", cid)
