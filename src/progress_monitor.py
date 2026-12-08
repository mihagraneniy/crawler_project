# ruff: noqa: F401
# ↑ каркас: часть импортов нужна только в TODO — удалите эти две строки, когда допишете
"""Прогресс обхода в реальном времени: полоска, процент, скорость, оставшееся время, активные задачи (день 7).

КАРКАС: всё, что помечено TODO, нужно дописать. Спецификация — tests/test_progress_monitor.py.

    [##########..........]  50% 50/100 | 4.2 стр/с | осталось 0:12 | активных 5 | ошибок 2

Монитор сам ничего не считает: раз в interval секунд спрашивает состояние у функции get_state()
(AdvancedCrawler отдаёт данные CrawlerStats и AsyncCrawler.active_tasks) и перерисовывает строку
через "\r" — курсор возвращается в начало строки, новая строка затирает старую.
"""

import asyncio
import sys
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Optional, TextIO


@dataclass
class ProgressState:
    done: int  # завершено страниц (успешно + с ошибкой + запрещено)
    total: int  # сколько всего планируется (max_pages)
    active: int = 0  # сколько страниц обрабатывается прямо сейчас
    failed: int = 0


def format_duration(seconds: Optional[float]) -> str:
    """75 → '1:15', 3725 → '1:02:05', 5.4 → '0:05' (округление вверх не нужно, отбрасываем дробь); None → '?'."""
    # TODO: None или отрицательное → "?"; total = int(seconds); h, rest = divmod(total, 3600); m, s = divmod(rest, 60)
    #       h > 0 → f"{h}:{m:02d}:{s:02d}", иначе f"{m}:{s:02d}"
    raise NotImplementedError("TODO: format_duration")


def render_bar(fraction: float, width: int = 30) -> str:
    """Полоска из width символов: '#' — сделано, '.' — осталось. fraction зажимается в [0, 1]."""
    # TODO: fraction = min(max(fraction, 0.0), 1.0); filled = int(fraction * width)  (вниз: 99.9% — ещё не полная)
    #       return "[" + "#" * filled + "." * (width - filled) + "]"
    raise NotImplementedError("TODO: render_bar")


class ProgressMonitor:
    """Периодический вывод прогресса.

    Скорость — «текущая», по скользящему окну последних window замеров, а не средняя с начала:
    если сайт начал тормозить, это видно сразу, и оценка оставшегося времени честнее.
    """

    def __init__(
        self,
        get_state: Callable[[], ProgressState],
        *,
        interval: float = 1.0,
        window: int = 10,
        width: int = 30,
        stream: Optional[TextIO] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if interval <= 0:
            raise ValueError("interval должен быть больше 0")
        if window < 2:
            raise ValueError("window должен быть не меньше 2")
        self.get_state = get_state
        self.interval = interval
        self.width = width
        self.stream = stream if stream is not None else sys.stderr
        self._clock = clock
        self._samples: deque[tuple[float, int]] = deque(maxlen=window)  # (время, done)
        self._task: Optional[asyncio.Task] = None

    # ------------------------------ расчёты ------------------------------ #

    def sample(self, state: ProgressState) -> None:
        """Запомнить замер (время, done) для расчёта скорости."""
        # TODO: self._samples.append((self._clock(), state.done))
        raise NotImplementedError("TODO: ProgressMonitor.sample")

    def speed(self) -> float:
        """Страниц в секунду по окну замеров: (done_последний - done_первый) / (t_последний - t_первый)."""
        # TODO: меньше 2 замеров или dt <= 0 → 0.0
        raise NotImplementedError("TODO: ProgressMonitor.speed")

    def eta(self, state: ProgressState) -> Optional[float]:
        """Оценка оставшегося времени, с: (total - done) / speed. Готово → 0.0; скорость 0 → None (неизвестно)."""
        # TODO
        raise NotImplementedError("TODO: ProgressMonitor.eta")

    def render(self, state: ProgressState) -> str:
        """Строка прогресса (без "\\r" и "\\n"). Сначала делает sample(state).

        Формат: '[####....]  45% 45/100 | 3.2 стр/с | осталось 0:17 | активных 5 | ошибок 2'
        Процент — целый, выровнен по ширине 3 (f"{percent:3d}%"); total == 0 → 100%.
        """
        # TODO 1. self.sample(state)
        # TODO 2. fraction = state.done / state.total if state.total else 1.0
        # TODO 3. Собрать строку по формату выше: render_bar(fraction, self.width), процент, done/total,
        #         f"{self.speed():.1f} стр/с", f"осталось {format_duration(self.eta(state))}",
        #         f"активных {state.active}", f"ошибок {state.failed}".
        raise NotImplementedError("TODO: ProgressMonitor.render")

    # ------------------------------ вывод ------------------------------ #

    def print_once(self) -> None:
        """Перерисовать строку: '\\r' + строка, flush — иначе буфер stderr/stdout может придержать вывод."""
        # TODO: self.stream.write("\r" + self.render(self.get_state())); self.stream.flush()
        raise NotImplementedError("TODO: ProgressMonitor.print_once")

    async def _run(self) -> None:
        # TODO: while True: self.print_once(); await asyncio.sleep(self.interval)
        raise NotImplementedError("TODO: ProgressMonitor._run")

    def start(self) -> None:
        """Запустить фоновую задачу вывода (повторный start, пока задача жива, ничего не делает)."""
        # TODO: if self._task is None or self._task.done(): self._task = asyncio.create_task(self._run())
        raise NotImplementedError("TODO: ProgressMonitor.start")

    async def stop(self) -> None:
        """Остановить задачу, нарисовать финальное состояние и перевести строку."""
        # TODO 1. Если задача есть: task.cancel(); try: await task except asyncio.CancelledError: pass
        #         (await после cancel — дождаться, пока задача действительно завершится)
        # TODO 2. self.print_once(); self.stream.write("\n"); self.stream.flush()
        raise NotImplementedError("TODO: ProgressMonitor.stop")
