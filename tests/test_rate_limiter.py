"""Тесты RateLimiter и backoff_delay: интервал, домены, общий лимит, min_delay, jitter, backoff.

Тесты замеряют реальное время. Допуск EPS нужен из-за грубого таймера Windows (~15 мс):
asyncio.sleep может проснуться чуть раньше или позже заказанного момента.
"""

import asyncio
import time

import pytest

from rate_limiter import RateLimiter, backoff_delay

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
    assert limiter.min_delay == 0.0
    assert limiter.jitter == 0.0


# ---------- min_delay ----------


@pytest.mark.parametrize(
    ("rps", "min_delay", "expected"),
    [
        pytest.param(10, 0.5, 0.5, id="min-delay-stricter"),
        pytest.param(10, 0.05, 0.1, id="rps-stricter"),
        pytest.param(10, 0.1, 0.1, id="equal"),
        pytest.param(2, 0.0, 0.5, id="no-min-delay"),
    ],
)
def test_interval_is_strictest_limit(rps, min_delay, expected):
    assert RateLimiter(rps, min_delay=min_delay).interval == pytest.approx(expected)


async def test_min_delay_is_respected():
    """rps=100 разрешил бы 0.01 с, но min_delay=0.1 строже — ждём его."""
    limiter = RateLimiter(100, min_delay=INTERVAL)
    starts = await acquire_all(limiter, ["a"] * 3)

    assert all(gap >= INTERVAL - EPS for gap in gaps(starts))


# ---------- jitter ----------


def fake_uniform(monkeypatch, values: list[float]) -> list[tuple[float, float]]:
    """Подменить random.uniform: возвращать values по очереди; вернуть список аргументов вызовов."""
    calls: list[tuple[float, float]] = []
    it = iter(values)

    def uniform(a: float, b: float) -> float:
        calls.append((a, b))
        return next(it)

    monkeypatch.setattr("rate_limiter.random.uniform", uniform)
    return calls


async def test_jitter_added_to_interval(monkeypatch):
    fake_uniform(monkeypatch, [0.2] * 3)  # «максимальный» jitter
    limiter = RateLimiter(RPS, jitter=0.2)
    starts = await acquire_all(limiter, ["a"] * 3)

    assert all(gap >= INTERVAL + 0.2 - EPS for gap in gaps(starts))


async def test_jitter_is_new_for_each_request(monkeypatch):
    """Случайная добавка выбирается на каждый запрос, а не один раз в __init__."""
    calls = fake_uniform(monkeypatch, [0.0, 0.2, 0.1, 0.0])
    limiter = RateLimiter(RPS, jitter=0.2)
    starts = await acquire_all(limiter, ["a"] * 4)

    assert calls == [(0, 0.2)] * 4  # uniform(0, jitter) на каждый acquire
    expected = [INTERVAL + 0.0, INTERVAL + 0.2, INTERVAL + 0.1]
    for gap, want in zip(gaps(starts), expected):
        assert want - EPS <= gap < want + 0.05


async def test_zero_jitter_keeps_exact_interval():
    limiter = RateLimiter(RPS)  # jitter=0 по умолчанию
    starts = await acquire_all(limiter, ["a"] * 4)

    assert all(INTERVAL - EPS <= gap < INTERVAL + 0.05 for gap in gaps(starts))


async def test_real_jitter_stays_in_range():
    """Без подмены random: паузы между interval и interval + jitter (с допуском на таймер)."""
    limiter = RateLimiter(RPS, jitter=0.1)
    starts = await acquire_all(limiter, ["a"] * 5)

    assert all(INTERVAL - EPS <= gap < INTERVAL + 0.1 + 0.05 for gap in gaps(starts))


async def test_jitter_does_not_delay_first_request(monkeypatch):
    """Jitter сдвигает следующий слот, а первый запрос идёт сразу."""
    fake_uniform(monkeypatch, [1.0])
    limiter = RateLimiter(RPS, jitter=1.0)

    assert await timed(limiter.acquire("a")) < EPS


@pytest.mark.parametrize(
    ("kwargs", "name"),
    [
        ({"min_delay": -0.1}, "min_delay"),
        ({"jitter": -0.1}, "jitter"),
    ],
)
def test_negative_delays_rejected(kwargs, name):
    with pytest.raises(ValueError, match=name):
        RateLimiter(**kwargs)


def test_zero_delays_allowed():
    limiter = RateLimiter(min_delay=0, jitter=0)
    assert (limiter.min_delay, limiter.jitter) == (0, 0)


# ---------- backoff_delay ----------


@pytest.mark.parametrize(
    ("attempt", "kwargs", "expected"),
    [
        pytest.param(0, {}, 1.0, id="first-retry"),
        pytest.param(1, {}, 2.0, id="doubles"),
        pytest.param(3, {}, 8.0, id="third"),
        pytest.param(4, {}, 16.0, id="fourth"),
        pytest.param(5, {}, 30.0, id="capped-by-default-max"),
        pytest.param(100, {}, 30.0, id="huge-attempt-capped"),
        pytest.param(2, {"base": 0.5}, 2.0, id="custom-base"),
        pytest.param(3, {"max_delay": 5}, 5.0, id="custom-max"),
        pytest.param(0, {"base": 0.1, "max_delay": 0.05}, 0.05, id="max-below-base"),
    ],
)
def test_backoff_delay(attempt, kwargs, expected):
    assert backoff_delay(attempt, **kwargs) == pytest.approx(expected)


def test_backoff_grows_until_cap():
    delays = [backoff_delay(n, max_delay=10) for n in range(6)]

    assert delays == sorted(delays)  # не убывает
    assert delays[-1] == 10


def test_backoff_negative_attempt():
    with pytest.raises(ValueError, match="attempt"):
        backoff_delay(-1)


# ---------- Crawl-delay (set_crawl_delay) ----------


def test_crawl_delay_raises_interval_for_domain_only():
    limiter = RateLimiter(RPS)
    limiter.set_crawl_delay("a", 2.0)

    assert limiter.interval_for("a") == 2.0
    assert limiter.interval_for("b") == pytest.approx(INTERVAL)
    assert limiter.interval == pytest.approx(INTERVAL)  # общий интервал не меняется


def test_crawl_delay_smaller_than_interval_ignored():
    limiter = RateLimiter(1)  # интервал 1 с
    limiter.set_crawl_delay("a", 0.5)

    assert limiter.interval_for("a") == 1.0


def test_crawl_delay_never_decreases():
    limiter = RateLimiter(RPS)
    limiter.set_crawl_delay("a", 2.0)
    limiter.set_crawl_delay("a", 1.0)

    assert limiter.interval_for("a") == 2.0


def test_crawl_delay_global_when_per_domain_false():
    limiter = RateLimiter(RPS, per_domain=False)
    limiter.set_crawl_delay("a", 2.0)

    assert limiter.interval_for("b") == 2.0


def test_negative_crawl_delay_rejected():
    with pytest.raises(ValueError, match="seconds"):
        RateLimiter().set_crawl_delay("a", -1)


async def test_crawl_delay_slows_acquire():
    limiter = RateLimiter(RPS)
    limiter.set_crawl_delay("a", 0.3)
    starts = await acquire_all(limiter, ["a", "a"])

    assert gaps(starts)[0] >= 0.3 - EPS
    assert await timed(limiter.acquire("b")) < EPS  # другой домен не задет
