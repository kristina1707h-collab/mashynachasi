"""Захист від повторного запуску polling.

Telegram дозволяє лише ОДИН активний getUpdates на токен, інакше виникає
TelegramConflictError. На Render таке трапляється, коли під час деплою нова копія
сервісу вже стартує, а стара ще працює. Тут використовується session-level
advisory lock у PostgreSQL: другий екземпляр чекає, доки перший завершиться
(і база звільнить блокування), і лише потім починає polling.

Увага: блокування прив'язане до з'єднання, тому воно має бути ПРЯМИМ підключенням
до PostgreSQL (Render Postgres це забезпечує; пулер у режимі transaction — ні).
"""
import asyncio
import hashlib
import logging

import asyncpg

from .config import BOT_TOKEN, DATABASE_URL

logger = logging.getLogger(__name__)


def _lock_key() -> int:
    # Ключ залежить від токена: різні боти в одній базі не блокують один одного.
    digest = hashlib.sha256(("mashyna-chasiv-polling:" + BOT_TOKEN).encode()).digest()
    return int.from_bytes(digest[:8], "big") & 0x7FFFFFFFFFFFFFFF


class InstanceLock:
    def __init__(self):
        self.key = _lock_key()
        self.conn = None

    async def _drop(self):
        conn, self.conn = self.conn, None
        if conn is not None:
            try:
                await asyncio.wait_for(conn.close(), timeout=5)
            except Exception:
                conn.terminate()

    async def acquire(self, stop: asyncio.Event, retry_every: float = 2.0, log_every: float = 20.0) -> bool:
        """Чекає на блокування. Повертає False, якщо під час очікування прийшов сигнал зупинки."""
        waited = 0.0
        next_log = 0.0
        while not stop.is_set():
            try:
                if self.conn is None or self.conn.is_closed():
                    self.conn = await asyncpg.connect(DATABASE_URL, timeout=15)
                if await self.conn.fetchval("SELECT pg_try_advisory_lock($1)", self.key):
                    logger.info("Блокування отримано — цей екземпляр єдиний, що читає оновлення Telegram.")
                    return True
            except Exception as e:
                logger.warning("Не вдалося перевірити блокування: %s", e)
                await self._drop()
            if waited >= next_log:
                logger.info("Інший екземпляр бота ще працює — очікую його завершення (%.0f с)…", waited)
                next_log = waited + log_every
            try:
                await asyncio.wait_for(stop.wait(), timeout=retry_every)
            except asyncio.TimeoutError:
                pass
            waited += retry_every
        return False

    async def is_held(self) -> bool:
        """Блокування живе рівно стільки, скільки живе з'єднання, тому достатньо перевірити його."""
        if self.conn is None or self.conn.is_closed():
            return False
        try:
            return (await self.conn.fetchval("SELECT 1", timeout=10)) == 1
        except Exception:
            return False

    async def watch(self, stop: asyncio.Event, interval: float = 15.0) -> None:
        """Завершується, коли блокування втрачено (обрив з'єднання з базою) або прийшов сигнал зупинки."""
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
                return
            except asyncio.TimeoutError:
                pass
            if not await self.is_held():
                logger.error("З'єднання з блокуванням втрачено — зупиняюсь, Render перезапустить сервіс.")
                return

    async def release(self):
        if self.conn is not None and not self.conn.is_closed():
            try:
                await asyncio.wait_for(self.conn.execute("SELECT pg_advisory_unlock_all()"), timeout=5)
            except Exception:
                pass
        await self._drop()
