"""Тесты RateLimiter: интервал между стартами, домены, общий лимит, неверные параметры.

Тесты замеряют реальное время. Допуск EPS нужен из-за грубого таймера Windows (~15 мс):
asyncio.sleep может проснуться чуть раньше или позже заказанного момента.
"""

import asyncio
import time

import pytest

from rate_limiter import RateLimiter

RPS = 10  # интервал 0.1 с — тесты быстрые, но разница «ждал / не ждал» хорошо видна
INTERVAL = 1 / RPS
EPS = 0.03


async def timed(coro) -> float:
    """Сколько секунд выполнялась корутина."""
    start = time.monotonic()
    await coro
    return time.monotonic() - start


async def acquire_all(limiter: RateLimiter, domains: list[str | None]) -> list[float]:
    """Одновременно вызвать acquire для каждого домена; вернуть моменты, когда каждый получил разрешение."""
    starts: list[float] = []

    async def one(domain: str | None) -> None:
        await limiter.acquire(domain)
        starts.append(time.monotonic())

    await asyncio.gather(*(one(d) for d in domains))
    return sorted(starts)


def gaps(starts: list[float]) -> list[float]:
    return [b - a for a, b in zip(starts, starts[1:])]


# ---------- один домен ----------


async def test_first_acquire_does_not_wait():
    limiter = RateLimiter(RPS)
    assert await timed(limiter.acquire("a")) < EPS


async def test_same_domain_is_limited():
    """5 одновременных запросов: первый сразу, остальные 4 — через интервал."""
    limiter = RateLimiter(RPS)
    elapsed = await timed(asyncio.gather(*(limiter.acquire("a") for _ in range(5))))

    assert 4 * INTERVAL - EPS <= elapsed < 4 * INTERVAL + 0.2


async def test_starts_are_spaced_by_interval():
    """Соблюдение задержек: между любыми двумя соседними стартами не меньше интервала."""
    limiter = RateLimiter(RPS)
    starts = await acquire_all(limiter, ["a"] * 5)

    assert all(gap >= INTERVAL - EPS for gap in gaps(starts))


async def test_sequential_calls_are_limited():
    """Не только gather: последовательные await тоже ждут интервал."""
    limiter = RateLimiter(RPS)

    async def three_in_a_row() -> None:
        for _ in range(3):
            await limiter.acquire("a")

    assert await timed(three_in_a_row()) >= 2 * INTERVAL - EPS


async def test_pause_is_not_accumulated():
    """После простоя дольше интервала следующий запрос идёт сразу — «кредит» не копится в долг."""
    limiter = RateLimiter(RPS)
    await limiter.acquire("a")
    await asyncio.sleep(INTERVAL * 3)

    assert await timed(limiter.acquire("a")) < EPS


@pytest.mark.parametrize(("rps", "expected"), [(1, 1.0), (2, 0.5), (4, 0.25), (0.5, 2.0)])
def test_interval(rps, expected):
    assert RateLimiter(rps).interval == pytest.approx(expected)


# ---------- разные домены ----------


async def test_different_domains_do_not_wait_for_each_other():
    limiter = RateLimiter(RPS)
    elapsed = await timed(asyncio.gather(*(limiter.acquire(d) for d in "abcde")))

    assert elapsed < EPS


async def test_domains_are_limited_independently():
    """a, b, a, b: каждый домен получает свой второй слот через интервал, а не через два."""
    limiter = RateLimiter(RPS)
    elapsed = await timed(asyncio.gather(*(limiter.acquire(d) for d in ["a", "b", "a", "b"])))

    assert INTERVAL - EPS <= elapsed < 2 * INTERVAL - EPS


async def test_none_domain_has_its_own_queue():
    """Вызовы без домена делят одну общую очередь (так написано в докстринге)."""
    limiter = RateLimiter(RPS)
    elapsed = await timed(asyncio.gather(*(limiter.acquire() for _ in range(3))))

    assert elapsed >= 2 * INTERVAL - EPS


# ---------- общий лимит ----------


async def test_global_limit_when_per_domain_false():
    """per_domain=False: разные домены стоят в одной очереди."""
    limiter = RateLimiter(RPS, per_domain=False)
    starts = await acquire_all(limiter, list("abcde"))

    assert starts[-1] - starts[0] >= 4 * INTERVAL - EPS
    assert all(gap >= INTERVAL - EPS for gap in gaps(starts))


async def test_global_limit_mixes_none_and_domains():
    limiter = RateLimiter(RPS, per_domain=False)
    elapsed = await timed(asyncio.gather(limiter.acquire("a"), limiter.acquire(None), limiter.acquire("b")))

    assert elapsed >= 2 * INTERVAL - EPS


# ---------- параметры ----------


@pytest.mark.parametrize("rps", [0, -1, -0.5])
def test_invalid_rps(rps):
    with pytest.raises(ValueError, match="requests_per_second"):
        RateLimiter(rps)


def test_defaults():
    limiter = RateLimiter()
    assert limiter.requests_per_second == 1.0
    assert limiter.per_domain is True
