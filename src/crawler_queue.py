from __future__ import annotations

import asyncio
from typing import Optional


class CrawlerQueue:
    """
    Асинхронная очередь URL с приоритетами и отслеживанием статусов.

    Приоритет: чем больше число, тем раньше URL будет получен.
    Внутри очереди хранится настройка (-priority, seq, url), где seq —
    монотонный счётчик, обеспечивающий FIFO среди одинаковых приоритетов.
    """
   
    # ---------- инициализация ----------
    def __init__(self) -> None:
        self._queue: asyncio.PriorityQueue[tuple[int, int, str]] = asyncio.PriorityQueue()
        self._seq: int = 0

        self._queued: set[str] = set()
        self._in_flight: set[str] = set()
        self._processed: set[str] = set()
        self._failed: dict[str, str] = {}

    # ---------- добавление ----------

    def add_url(self, url: str, priority: int = 0) -> bool:
        """
        Добавить URL в очередь.
        Возвращает False, если URL уже стоит в очереди, обрабатывается
        или уже успешно обработан.
        """
        if url in self._queued or url in self._in_flight or url in self._processed:
            return False

        self._seq += 1
        self._queue.put_nowait((-priority, self._seq, url))
        self._queued.add(url)
        return True

    # ---------- получение ----------

    async def get_next(self) -> Optional[str]:
        """Вернуть следующий URL или None, если очередь пуста."""
        try:
            _, _, url = self._queue.get_nowait()
        except asyncio.QueueEmpty:
            return None

        self._queued.discard(url)
        self._in_flight.add(url)
        return url

    # ---------- статусы ----------

    def mark_processed(self, url: str) -> None:
        self._in_flight.discard(url)
        self._processed.add(url)
        self._failed.pop(url, None)

    def mark_failed(self, url: str, error: str) -> None:
        self._in_flight.discard(url)
        self._failed[url] = error

    # ---------- статистика ----------

    def get_stats(self) -> dict:
        return {
            "queued": len(self._queued),
            "in_flight": len(self._in_flight),
            "processed": len(self._processed),
            "failed": len(self._failed),
            "total_added": self._seq,
            "total_failed_errors": sum(1 for _ in self._failed),
        }

    # ---------- утилиты ----------

    def retry_failed(self, priority: int = 0) -> int:
        """Переотправить все неудачные URL в очередь. Возвращает кол-во."""
        urls = list(self._failed.keys())
        count = 0
        for url in urls:
            self._failed.pop(url, None)
            if self.add_url(url, priority=priority):
                count += 1
        return count