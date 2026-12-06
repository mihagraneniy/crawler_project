import asyncio
import time


class RateLimiter:
    """
    Асинхронный ограничитель частоты запросов.

    Если per_domain=True, ограничение применяется отдельно
    к каждому домену.

    Если domain=None, все вызовы без домена используют
    общую очередь None.

    Если per_domain=False, используется одна общая очередь.
    """

    def __init__(
        self,
        requests_per_second: float = 1.0,
        per_domain: bool = True
    ) -> None:
        if requests_per_second <= 0:
            raise ValueError("requests_per_second must be greater than 0")

        self.requests_per_second = requests_per_second
        self.per_domain = per_domain

        # Интервал между запросами
        self.interval = 1.0 / requests_per_second

        # Домен → время следующего разрешённого запроса
        self.next_allowed: dict[str | None, float] = {}

    async def acquire(self, domain: str | None = None) -> None:
        # 1. Выбираем ключ
        key = domain if self.per_domain else None

        # 2. Текущее время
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