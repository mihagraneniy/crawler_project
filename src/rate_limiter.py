import asyncio
import time


class RateLimiter:
    def __init__(self, requests_per_second=1.0, per_domain=True):
        self.requests_per_second: float = requests_per_second
        self.per_domain: bool = per_domain

        # Интервал между запросами
        self.interval = 1.0 / requests_per_second

        # Словарь: ключ → время следующего разрешённого запроса
        self.next_allowed = {}

        # Блокировка для безопасного доступа из нескольких корутин
        self.lock = asyncio.Lock()

    async def acquire(self, domain=None):
        # 1. Выбираем ключ
        key = domain if self.per_domain else "global"

        # 2. Текущее время
        async with self.lock:
            now = time.monotonic()

            # 3. Определяем момент запроса
            allowed_time = max(
                now,
                self.next_allowed.get(key, now)
            )

            # 4. Резервируем следующий интервал
            self.next_allowed[key] = allowed_time + self.interval

        # 5. Ждём разрешённого момента
        delay = allowed_time - time.monotonic()

        if delay > 0:
            await asyncio.sleep(delay)