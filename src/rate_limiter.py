"""Ограничение частоты запросов (RateLimiter) и задержка перед повтором (backoff_delay).

RateLimiter работает по принципу «следующее разрешённое время»: каждый вызов acquire()
резервирует себе слот и сдвигает границу для следующего на interval (+ jitter).
Lock не нужен: между чтением и записью next_allowed нет await, другая корутина не вклинится.
"""

import asyncio
import random
import time


def backoff_delay(
    attempt: int,
    base: float = 1.0,
    max_delay: float = 30.0
) -> float:
    """
    Задержка перед повтором: base * 2**attempt,
    но не больше max_delay.
    """
    if attempt < 0:
        raise ValueError("attempt must be greater than or equal to 0")

    return min(base * 2**attempt, max_delay)


class RateLimiter:
    """
    Асинхронный ограничитель частоты запросов.

    Если per_domain=True, ограничение применяется отдельно
    к каждому домену.

    Если domain=None, все вызовы без домена используют
    общую очередь None.

    Если per_domain=False, используется одна общая очередь.

    min_delay — минимальный интервал между запросами в секундах.
    jitter — случайная дополнительная задержка в секундах
    от 0 до jitter, добавляемая к интервалу.

    set_crawl_delay(domain, seconds) — Crawl-delay из robots.txt: для этого домена
    интервал становится не меньше seconds (берётся самое строгое из ограничений).
    """

    def __init__(
        self,
        requests_per_second: float = 1.0,
        per_domain: bool = True,
        min_delay: float = 0.0,
        jitter: float = 0.0
    ) -> None:
        if requests_per_second <= 0:
            raise ValueError(
                "requests_per_second must be greater than 0"
            )

        if min_delay < 0:
            raise ValueError("min_delay must be non-negative")

        if jitter < 0:
            raise ValueError("jitter must be non-negative")

        self.requests_per_second = requests_per_second
        self.per_domain = per_domain
        self.min_delay = min_delay
        self.jitter = jitter

        # Интервал между запросами
        self.interval = max(
            1.0 / requests_per_second,
            min_delay
        )

        # Домен → время следующего разрешённого запроса
        self.next_allowed: dict[str | None, float] = {}

        # Домен → Crawl-delay из robots.txt
        self.crawl_delays: dict[str | None, float] = {}

    def _key(self, domain: str | None) -> str | None:
        return domain if self.per_domain else None

    def set_crawl_delay(self, domain: str | None, seconds: float) -> None:
        """Учитывать Crawl-delay домена. Задержка только растёт: из двух значений берётся большее.

        При per_domain=False очередь общая, поэтому Crawl-delay любого сайта действует на все запросы.
        """
        if seconds < 0:
            raise ValueError("seconds must be non-negative")

        key = self._key(domain)
        self.crawl_delays[key] = max(self.crawl_delays.get(key, 0.0), seconds)

    def interval_for(self, domain: str | None = None) -> float:
        """Интервал для домена: самое строгое из 1/rps, min_delay и Crawl-delay."""
        return max(self.interval, self.crawl_delays.get(self._key(domain), 0.0))

    async def acquire(self, domain: str | None = None) -> None:
        # 1. Выбираем ключ
        key = self._key(domain)

        # 2. Текущее время
        now = time.monotonic()

        # 3. Определяем момент запроса
        allowed_time = max(
            now,
            self.next_allowed.get(key, now)
        )

        # 4. Резервируем следующий интервал
        extra_delay = random.uniform(0, self.jitter)

        self.next_allowed[key] = (
            allowed_time + self.interval_for(domain) + extra_delay
        )

        # 5. Ждём разрешённого момента
        delay = allowed_time - time.monotonic()

        if delay > 0:
            await asyncio.sleep(delay)
