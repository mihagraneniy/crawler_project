import asyncio
from contextlib import asynccontextmanager
from collections import defaultdict
from urllib.parse import urlsplit
from url_filter import UrlFilter


class SemaphoreManager:

    def __init__(
        self,
        max_concurrent: int,
        per_domain: int,
    ):
        self.global_semaphore = asyncio.Semaphore(max_concurrent)
        self.per_domain = per_domain

        # Словарь семафоров по доменам
        self.domain_semaphores = {}

        # Счётчик всех активных запросов
        self.active_total = 0

        # Счётчики активных запросов по доменам
        self.active_by_domain = defaultdict(int)

    def _get_domain_semaphore(self, url: str) -> asyncio.Semaphore:
        domain = UrlFilter.domain(url)

        if domain not in self.domain_semaphores:
            self.domain_semaphores[domain] =  asyncio.Semaphore(self.per_domain)

        return self.domain_semaphores[domain]

    
    @asynccontextmanager
    async def acquire(self, url: str):
        
        domain = UrlFilter.domain(url)
        domain_semaphore = self._get_domain_semaphore(url)

        async with domain_semaphore:
            async with self.global_semaphore:

                self.active_total += 1
                self.active_by_domain[domain] += 1

                try:
                    yield
                finally:
                    self.active_total -= 1
                    self.active_by_domain[domain] -= 1