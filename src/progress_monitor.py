"""Прогресс обхода в реальном времени: полоска, процент, скорость, оставшееся время, активные задачи (день 7).

    [##########..........]  50% 50/100 | 4.2 стр/с | осталось 0:12 | активных 5 | ошибок 2

Монитор сам ничего не считает: раз в interval секунд спрашивает состояние у функции get_state()
(AdvancedCrawler отдаёт данные CrawlerStats и AsyncCrawler.active_tasks) и перерисовывает строку
через "\r" — курсор возвращается в начало строки, новая строка затирает старую.
"""

import asyncio
import contextlib
import sys
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import TextIO


@dataclass
class ProgressState:
    done: int  # завершено страниц (успешно + с ошибкой + запрещено)
    total: int  # сколько всего планируется (max_pages)
    active: int = 0  # сколько страниц обрабатывается прямо сейчас
    failed: int = 0


def format_duration(seconds: float | None) -> str:
    """75 → '1:15', 3725 → '1:02:05', 5.4 → '0:05' (дробь отбрасываем); None → '?'."""
    if seconds is None or seconds < 0:
        return "?"
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def render_bar(fraction: float, width: int = 30) -> str:
    """Полоска из width символов: '#' — сделано, '.' — осталось. fraction зажимается в [0, 1]."""
    fraction = min(max(fraction, 0.0), 1.0)
    filled = int(fraction * width)  # вниз: 99.9% — ещё не полная полоска
    return "[" + "#" * filled + "." * (width - filled) + "]"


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
        stream: TextIO | None = None,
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
        self._task: asyncio.Task | None = None
        self._last_length = 0  # длина прошлой строки: короткая новая строка должна затереть хвост старой

    # ------------------------------ расчёты ------------------------------ #

    def sample(self, state: ProgressState) -> None:
        """Запомнить замер (время, done) для расчёта скорости."""
        self._samples.append((self._clock(), state.done))

    def speed(self) -> float:
        """Страниц в секунду по окну замеров: (done_последний - done_первый) / (t_последний - t_первый)."""
        if len(self._samples) < 2:
            return 0.0
        (t_first, done_first), (t_last, done_last) = self._samples[0], self._samples[-1]
        dt = t_last - t_first
        return (done_last - done_first) / dt if dt > 0 else 0.0

    def eta(self, state: ProgressState) -> float | None:
        """Оценка оставшегося времени, с: (total - done) / speed. Готово → 0.0; скорость 0 → None (неизвестно)."""
        remaining = state.total - state.done
        if remaining <= 0:
            return 0.0
        speed = self.speed()
        return remaining / speed if speed > 0 else None

    def render(self, state: ProgressState) -> str:
        """Строка прогресса (без "\\r" и "\\n"). Сначала делает sample(state).

        Формат: '[####....]  45% 45/100 | 3.2 стр/с | осталось 0:17 | активных 5 | ошибок 2'
        """
        self.sample(state)
        fraction = state.done / state.total if state.total else 1.0
        percent = int(min(max(fraction, 0.0), 1.0) * 100)
        return (
            f"{render_bar(fraction, self.width)} {percent:3d}% {state.done}/{state.total}"
            f" | {self.speed():.1f} стр/с"
            f" | осталось {format_duration(self.eta(state))}"
            f" | активных {state.active}"
            f" | ошибок {state.failed}"
        )

    # ------------------------------ вывод ------------------------------ #

    def print_once(self) -> None:
        """Перерисовать строку: '\\r' + строка, flush — иначе буфер stderr/stdout может придержать вывод."""
        line = self.render(self.get_state())
        padding = " " * max(self._last_length - len(line), 0)  # затереть остаток более длинной прошлой строки
        self._last_length = len(line)
        self.stream.write("\r" + line + padding)
        self.stream.flush()

    async def _run(self) -> None:
        while True:
            self.print_once()
            await asyncio.sleep(self.interval)

    def start(self) -> None:
        """Запустить фоновую задачу вывода (повторный start, пока задача жива, ничего не делает)."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        """Остановить задачу, нарисовать финальное состояние и перевести строку."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task  # дождаться, пока задача действительно завершится
            self._task = None
        self.print_once()
        self.stream.write("\n")
        self.stream.flush()
