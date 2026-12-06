from __future__ import annotations

import asyncio
import heapq
from typing import Optional


class CrawlerQueue:
    """
    Асинхронная очередь URL с приоритетами и отслеживанием статусов.

    Приоритет: чем больше число, тем раньше URL будет получен.
    Внутри очереди хранится кортеж (-priority, seq, url), где seq —
    монотонный счётчик, обеспечивающий FIFO среди одинаковых приоритетов.
    """
   
    # ---------- инициализация ----------
    def __init__(self) -> None:
        # куча
        self._heap: list[tuple[int, int, str]] = []
        self._seq: int = 0
        self._cond = asyncio.Condition()

        #синхронизация воркеров
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._notify_tasks: set[asyncio.Task] = set()
        self._stopped = False
        
        # состояние
        self._queued: set[str] = set()
        self._in_flight: set[str] = set()
        self._processed: set[str] = set()
        self._failed: dict[str, str] = {}

        # глубина
        self._depth: dict[str, int] = {}

    # ---------- добавление ----------

    def add_url(self, url: str, priority: int = 0, depth: int = 0) -> bool:
        """
        Добавить URL в очередь.
        Возвращает False, если URL уже стоит в очереди, обрабатывается,
        обработан или упал (повторить упавшие — retry_failed).
        """
        if url in self._queued or url in self._in_flight or url in self._processed or url in self._failed:
            return False

        heapq.heappush(self._heap, (-priority, self._seq, url))
        self._seq += 1
        self._queued.add(url)
        self._depth[url] = depth
        self._wake()
        return True

    def get_depth(self, url: str) -> int:
        """ Возвращает глубину для URL. Для неизвестного URL возвращает 0"""
        return self._depth.get(url, 0)

    # ---------- получение ----------
    def stop(self) -> None:
        """Остановить выдачу: get_next во всех воркерах вернёт None, даже если в очереди есть URL."""
        self._stopped = True
        self._wake()

    def _may_proceed(self) -> bool:
        return (bool(self._heap) 
                or not self._in_flight 
                or self._stopped)

    def _wake(self) -> None:
        loop = self._loop
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return 
            self._loop = loop
        try:
            loop.call_soon_threadsafe(self._schedule_notify)
        except RuntimeError:
            self._loop = None

    def _schedule_notify(self) -> None:
        task = asyncio.ensure_future(self._notify())
        self._notify_tasks.add(task)
        task.add_done_callback(self._notify_tasks.discard)


    async def _notify(self) -> None:
        async with self._cond:
            self._cond.notify_all()

    async def get_next(self) -> Optional[str]:
        """
        Вернуть следующий URL (по убыванию приоритета, FIFO внутри равных).
        Если куча пуста, но есть in-flight задачи — ждёт
        """

        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop

        async with self._cond:
            await self._cond.wait_for(self._may_proceed)
            if not self._heap or self._stopped:
                return None
            
            _, _, url = heapq.heappop(self._heap)
            
            self._queued.discard(url)
            self._in_flight.add(url)
            return url

    # ---------- статусы ----------

    def mark_processed(self, url: str) -> None:
        self._in_flight.discard(url)
        self._processed.add(url)
        self._failed.pop(url, None)
        self._wake()

    def mark_failed(self, url: str, error: str) -> None:
        self._in_flight.discard(url)
        self._failed[url] = error
        self._wake()

    # ---------- статистика ----------

    def get_stats(self) -> dict:
        return {
            "queued": len(self._queued),
            "in_flight": len(self._in_flight),
            "processed": len(self._processed),
            "failed": len(self._failed),
            "total_added": self._seq,
        }

    @property
    def processed(self) -> frozenset[str]:
        """Успешно обработанные URL (копия, изменения не влияют на очередь)."""
        return frozenset(self._processed)

    @property
    def failed(self) -> dict[str, str]:
        """Неудачные URL: {url: текст ошибки} (копия)."""
        return dict(self._failed)

    # ---------- утилиты ----------

    def retry_failed(self, priority: int = 0) -> int:
        """Переотправить все неудачные URL в очередь. Возвращает кол-во."""
        urls = list(self._failed.keys())
        count = 0
        for url in urls:
            depth = self._depth.get(url, 0)
            self._failed.pop(url, None)
            if self.add_url(url, priority=priority, depth=depth):
                count += 1
        return count