"""Ограничение одновременных запросов: общий лимит и лимит на домен."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from url_filter import get_domain


class SemaphoreManager:
    """Общий семафор на max_concurrent запросов плюс по семафору на домен (per_domain запросов).

    Семафоры доменов создаются лениво — при первом запросе к домену.
    Счётчики active_total и active_by_domain показывают, сколько запросов выполняется прямо сейчас.
    """

    def __init__(self, max_concurrent: int, per_domain: int) -> None:
        if max_concurrent < 1 or per_domain < 1:
            raise ValueError("max_concurrent и per_domain должны быть больше 0")

        self.per_domain = per_domain
        self.global_semaphore = asyncio.Semaphore(max_concurrent)
        self.domain_semaphores: dict[str, asyncio.Semaphore] = {}

        self.active_total = 0
        self.active_by_domain: defaultdict[str, int] = defaultdict(int)

    def _get_domain_semaphore(self, domain: str) -> asyncio.Semaphore:
        if domain not in self.domain_semaphores:
            self.domain_semaphores[domain] = asyncio.Semaphore(self.per_domain)
        return self.domain_semaphores[domain]

    @asynccontextmanager
    async def acquire(self, url: str) -> AsyncIterator[None]:
        """Занять слот домена, затем общий слот.

        Порядок важен: если сначала брать общий слот, запросы, ждущие занятый домен,
        держали бы общие слоты впустую, и остальные домены простаивали бы.
        """
        domain = get_domain(url)
        async with self._get_domain_semaphore(domain), self.global_semaphore:
            self.active_total += 1
            self.active_by_domain[domain] += 1
            try:
                yield
            finally:
                self.active_total -= 1
                self.active_by_domain[domain] -= 1
