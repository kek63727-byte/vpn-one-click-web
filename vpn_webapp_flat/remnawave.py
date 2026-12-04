"""Клиент Remnawave Panel API (docs.rw).

Не требует сторонних SDK — только aiohttp (уже есть в проекте).
Документация: https://docs.rw/learn/quick-start/  ·  API: https://docs.rw/api/

.env:
  REMNAWAVE_BASE_URL=https://panel.example.com
  REMNAWAVE_TOKEN=...          # Remnawave Settings → API Tokens
  REMNAWAVE_SQUAD_UUIDS=uuid1,uuid2   # Internal Squad UUID(s), через запятую
  REMNAWAVE_TRAFFIC_LIMIT_GB=0        # 0 = без лимита
  REMNAWAVE_HWID_LIMIT=0              # 0 = не слать / без лимита устройств
  REMNAWAVE_ENABLED=true
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import aiohttp

log = logging.getLogger("remnawave")


class RemnawaveError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, body: Any = None):
        super().__init__(message)
        self.status = status
        self.body = body


class RemnawaveClient:
    def __init__(self, base_url: str, token: str, timeout: float = 30.0):
        self.base_url = (base_url or "").rstrip("/")
        self.token = token or ""
        self.timeout = timeout

    @property
    def enabled(self) -> bool:
        return bool(self.base_url and self.token)

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _request(self, method: str, path: str, json: dict | None = None) -> Any:
        if not self.enabled:
            raise RemnawaveError("Remnawave не настроен (BASE_URL / TOKEN)")
        url = f"{self.base_url}{path}"
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.request(method, url, headers=self._headers(), json=json) as resp:
                text = await resp.text()
                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    data = {"raw": text}
                if resp.status >= 400:
                    log.error("Remnawave %s %s → %s %s", method, path, resp.status, text[:500])
                    raise RemnawaveError(
                        f"Remnawave HTTP {resp.status}: {text[:300]}",
                        status=resp.status,
                        body=data,
                    )
                # Многие ответы панели обёрнуты в {"response": ...}
                if isinstance(data, dict) and "response" in data and len(data) <= 3:
                    return data["response"]
                return data

    async def health(self) -> bool:
        try:
            await self._request("GET", "/api/system/health")
            return True
        except Exception as e:
            log.warning("Remnawave health failed: %s", e)
            return False

    async def create_user(
        self,
        username: str,
        expire_at: datetime,
        *,
        telegram_id: int | None = None,
        traffic_limit_bytes: int = 0,
        traffic_limit_strategy: str = "NO_RESET",
        active_internal_squads: list[str] | None = None,
        hwid_device_limit: int | None = None,
        status: str = "ACTIVE",
    ) -> dict:
        """Создаёт пользователя. Возвращает dict с subscriptionUrl / uuid / shortUuid."""
        if expire_at.tzinfo is None:
            expire_at = expire_at.replace(tzinfo=timezone.utc)
        body: dict[str, Any] = {
            "username": username,
            "expireAt": expire_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "status": status,
            "trafficLimitStrategy": traffic_limit_strategy,
        }
        if traffic_limit_bytes and traffic_limit_bytes > 0:
            body["trafficLimitBytes"] = int(traffic_limit_bytes)
        else:
            body["trafficLimitBytes"] = 0
        if telegram_id:
            body["telegramId"] = int(telegram_id)
        if active_internal_squads:
            body["activeInternalSquads"] = list(active_internal_squads)
        if hwid_device_limit is not None and hwid_device_limit > 0:
            body["hwidDeviceLimit"] = int(hwid_device_limit)

        data = await self._request("POST", "/api/users", json=body)
        if not isinstance(data, dict):
            raise RemnawaveError(f"Неожиданный ответ create_user: {data!r}")
        return data

    async def update_user(self, payload: dict) -> dict:
        """PATCH /api/users — в payload обычно uuid + expireAt / status / squads."""
        data = await self._request("PATCH", "/api/users", json=payload)
        return data if isinstance(data, dict) else {"raw": data}

    async def extend_expire(self, uuid: str, expire_at: datetime) -> dict:
        if expire_at.tzinfo is None:
            expire_at = expire_at.replace(tzinfo=timezone.utc)
        return await self.update_user({
            "uuid": uuid,
            "expireAt": expire_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "status": "ACTIVE",
        })

    async def disable_user(self, uuid: str) -> dict:
        # Предпочитаем action endpoint; fallback — PATCH status
        try:
            return await self._request("POST", f"/api/users/{uuid}/actions/disable")
        except RemnawaveError:
            return await self.update_user({"uuid": uuid, "status": "DISABLED"})

    async def enable_user(self, uuid: str) -> dict:
        try:
            return await self._request("POST", f"/api/users/{uuid}/actions/enable")
        except RemnawaveError:
            return await self.update_user({"uuid": uuid, "status": "ACTIVE"})

    async def get_by_username(self, username: str) -> dict | None:
        try:
            data = await self._request("GET", f"/api/users/by-username/{username}")
            return data if isinstance(data, dict) else None
        except RemnawaveError as e:
            if e.status == 404:
                return None
            raise


def _cfg():
    from config import (
        REMNAWAVE_BASE_URL,
        REMNAWAVE_TOKEN,
        REMNAWAVE_SQUAD_UUIDS,
        REMNAWAVE_TRAFFIC_LIMIT_GB,
        REMNAWAVE_HWID_LIMIT,
        REMNAWAVE_ENABLED,
    )
    return {
        "enabled": REMNAWAVE_ENABLED,
        "base_url": REMNAWAVE_BASE_URL,
        "token": REMNAWAVE_TOKEN,
        "squads": [x.strip() for x in (REMNAWAVE_SQUAD_UUIDS or "").split(",") if x.strip()],
        "traffic_gb": int(REMNAWAVE_TRAFFIC_LIMIT_GB or 0),
        "hwid": int(REMNAWAVE_HWID_LIMIT or 0),
    }


def get_client() -> RemnawaveClient | None:
    c = _cfg()
    if not c["enabled"]:
        return None
    client = RemnawaveClient(c["base_url"], c["token"])
    return client if client.enabled else None


def subscription_url_of(user: dict) -> str:
    return (
        user.get("subscriptionUrl")
        or user.get("subscription_url")
        or ""
    )


def uuid_of(user: dict) -> str:
    return str(user.get("uuid") or user.get("id") or "")


async def provision_subscription(
    *,
    telegram_id: int,
    days: int,
    slot: int = 1,
    username_prefix: str = "tg",
) -> dict:
    """Создаёт пользователя в Remnawave на `days` дней.

    Возвращает:
      {
        "subscription_url": "https://...",
        "uuid": "...",
        "username": "...",
        "expire_at": datetime,
        "raw": {...},
      }
    """
    client = get_client()
    if not client:
        raise RemnawaveError("Remnawave выключен или не настроен")

    c = _cfg()
    expire = datetime.now(timezone.utc).replace(microsecond=0)
    from datetime import timedelta
    expire = expire + timedelta(days=max(1, int(days)))

    # username: tg_<id>_<slot>_<rand> — только [a-zA-Z0-9_-], 3–36
    import secrets
    suffix = secrets.token_hex(2)
    base = f"{username_prefix}_{telegram_id}_{slot}_{suffix}"
    username = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in base)[:36]
    if len(username) < 3:
        username = f"u_{telegram_id}"[:36]

    traffic_bytes = int(c["traffic_gb"]) * 1024 * 1024 * 1024 if c["traffic_gb"] > 0 else 0
    hwid = c["hwid"] if c["hwid"] > 0 else None

    user = await client.create_user(
        username,
        expire,
        telegram_id=telegram_id,
        traffic_limit_bytes=traffic_bytes,
        active_internal_squads=c["squads"] or None,
        hwid_device_limit=hwid,
    )
    url = subscription_url_of(user)
    if not url:
        raise RemnawaveError(f"Нет subscriptionUrl в ответе: {user!r}")
    return {
        "subscription_url": url,
        "uuid": uuid_of(user),
        "username": user.get("username") or username,
        "expire_at": expire,
        "raw": user,
    }


async def provision_many(
    *,
    telegram_id: int,
    days: int,
    count: int,
) -> list[dict]:
    """Создаёт `count` подписок (по одной на «устройство»)."""
    out = []
    for i in range(1, max(1, count) + 1):
        out.append(await provision_subscription(telegram_id=telegram_id, days=days, slot=i))
    return out
