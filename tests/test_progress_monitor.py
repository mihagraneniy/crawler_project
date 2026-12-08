"""Тесты ProgressMonitor (день 7): полоска, длительность, скорость по окну, ETA, вывод в поток."""

import asyncio
import io

import pytest

from progress_monitor import ProgressMonitor, ProgressState, format_duration, render_bar


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(None, "?"), (-1, "?"), (0, "0:00"), (5.9, "0:05"), (75, "1:15"), (3725, "1:02:05")],
)
def test_format_duration(seconds, text):
    assert format_duration(seconds) == text


@pytest.mark.parametrize(
    ("fraction", "bar"),
    [(0, "[..........]"), (0.5, "[#####.....]"), (0.999, "[#########.]"), (1, "[##########]"), (2, "[##########]")],
)
def test_render_bar(fraction, bar):
    assert render_bar(fraction, width=10) == bar


def make(state: ProgressState, clock: Clock, **kwargs) -> ProgressMonitor:
    return ProgressMonitor(lambda: state, clock=clock, stream=io.StringIO(), **kwargs)


def test_speed_needs_two_samples():
    clock = Clock()
    monitor = make(ProgressState(0, 100), clock)
    assert monitor.speed() == 0.0
    monitor.sample(ProgressState(5, 100))
    assert monitor.speed() == 0.0


def test_speed_and_eta():
    clock = Clock()
    monitor = make(ProgressState(0, 100), clock)
    monitor.sample(ProgressState(0, 100))
    clock.now = 10
    monitor.sample(ProgressState(40, 100))

    assert monitor.speed() == pytest.approx(4.0)
    assert monitor.eta(ProgressState(40, 100)) == pytest.approx(15.0)


def test_speed_uses_window():
    """Окно из 3 замеров: старые замеры вытесняются, скорость — по последним."""
    clock = Clock()
    monitor = make(ProgressState(0, 100), clock, window=3)
    for t, done in [(0, 0), (1, 10), (2, 20), (3, 21), (4, 22)]:
        clock.now = t
        monitor.sample(ProgressState(done, 100))

    assert monitor.speed() == pytest.approx(1.0)  # (22 - 20) / (4 - 2)


def test_eta_edge_cases():
    monitor = make(ProgressState(0, 10), Clock())
    assert monitor.eta(ProgressState(10, 10)) == 0.0  # готово
    assert monitor.eta(ProgressState(3, 10)) is None  # скорость неизвестна


def test_render_line():
    clock = Clock()
    monitor = make(ProgressState(0, 100), clock, width=10)
    monitor.sample(ProgressState(0, 100))
    clock.now = 10
    line = monitor.render(ProgressState(45, 100, active=5, failed=2))

    assert line == "[####......]  45% 45/100 | 4.5 стр/с | осталось 0:12 | активных 5 | ошибок 2"


def test_render_zero_total():
    assert " 100%" in make(ProgressState(0, 0), Clock()).render(ProgressState(0, 0))


def test_print_once_uses_carriage_return():
    stream = io.StringIO()
    monitor = ProgressMonitor(lambda: ProgressState(1, 2), stream=stream)
    monitor.print_once()
    monitor.print_once()

    assert stream.getvalue().count("\r") == 2
    assert "\n" not in stream.getvalue()


async def test_start_stop_background():
    stream = io.StringIO()
    state = ProgressState(0, 10)
    monitor = ProgressMonitor(lambda: state, interval=0.01, stream=stream)
    monitor.start()
    await asyncio.sleep(0.05)
    state.done = 10
    await monitor.stop()

    output = stream.getvalue()
    assert output.count("\r") >= 2  # перерисовывался в фоне
    assert output.endswith("\n")  # финальный перевод строки
    assert "10/10" in output.splitlines()[-1].split("\r")[-1]  # последняя строка — финальное состояние


async def test_stop_without_start():
    stream = io.StringIO()
    await ProgressMonitor(lambda: ProgressState(0, 1), stream=stream).stop()
    assert stream.getvalue().endswith("\n")


@pytest.mark.parametrize(("kwargs", "name"), [({"interval": 0}, "interval"), ({"window": 1}, "window")])
def test_invalid_params(kwargs, name):
    with pytest.raises(ValueError, match=name):
        ProgressMonitor(lambda: ProgressState(0, 1), **kwargs)
