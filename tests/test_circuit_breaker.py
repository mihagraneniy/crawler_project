"""Тесты CircuitBreaker: открытие после неудач подряд, блокировка, восстановление через recovery_timeout."""

import logging

import pytest

from circuit_breaker import CLOSED, HALF_OPEN, OPEN, CircuitBreaker


class Clock:
    """Подменяемые часы: время двигаем вручную, тесты не ждут."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def breaker(clock) -> CircuitBreaker:
    return CircuitBreaker(failure_threshold=3, recovery_timeout=10.0, clock=clock)


def fail(breaker: CircuitBreaker, domain: str = "a.ru", times: int = 1) -> None:
    for _ in range(times):
        breaker.record_failure(domain)


def test_new_domain_closed(breaker):
    assert breaker.state("a.ru") == CLOSED
    assert breaker.allow("a.ru") is True
    assert breaker.retry_in("a.ru") == 0.0


def test_opens_after_threshold(breaker):
    fail(breaker, times=2)
    assert breaker.allow("a.ru") is True

    fail(breaker)
    assert breaker.state("a.ru") == OPEN
    assert breaker.allow("a.ru") is False
    assert breaker.trips == 1
    assert breaker.open_domains == ["a.ru"]


def test_success_resets_counter(breaker):
    """Считаются неудачи ПОДРЯД: удача между ними обнуляет счётчик."""
    fail(breaker, times=2)
    breaker.record_success("a.ru")
    fail(breaker, times=2)

    assert breaker.state("a.ru") == CLOSED


def test_domains_independent(breaker):
    fail(breaker, "a.ru", times=3)

    assert breaker.allow("a.ru") is False
    assert breaker.allow("b.ru") is True


def test_half_open_after_timeout(breaker, clock):
    fail(breaker, times=3)
    clock.now += 9.9
    assert breaker.state("a.ru") == OPEN
    assert breaker.retry_in("a.ru") == pytest.approx(0.1)

    clock.now += 0.1
    assert breaker.state("a.ru") == HALF_OPEN
    assert breaker.allow("a.ru") is True
    assert breaker.retry_in("a.ru") == 0.0
    assert breaker.open_domains == []


def test_half_open_success_closes(breaker, clock):
    fail(breaker, times=3)
    clock.now += 10
    breaker.record_success("a.ru")

    assert breaker.state("a.ru") == CLOSED
    fail(breaker, times=2)  # счётчик начался заново
    assert breaker.allow("a.ru") is True


def test_half_open_failure_reopens_immediately(breaker, clock):
    """Проба не удалась — одной неудачи достаточно, чтобы снова заблокировать (на новые 10 с)."""
    fail(breaker, times=3)
    clock.now += 10
    fail(breaker)

    assert breaker.state("a.ru") == OPEN
    assert breaker.retry_in("a.ru") == pytest.approx(10.0)
    assert breaker.trips == 2


def test_failures_while_open_ignored(breaker, clock):
    """Запросы, начатые до открытия, не продлевают блокировку."""
    fail(breaker, times=3)
    clock.now += 5
    fail(breaker, times=5)

    assert breaker.retry_in("a.ru") == pytest.approx(5.0)
    assert breaker.trips == 1


def test_threshold_one(clock):
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=1, clock=clock)
    fail(breaker)
    assert breaker.allow("a.ru") is False


def test_logs_open_and_recover(breaker, clock, caplog):
    caplog.set_level(logging.INFO, logger="circuit_breaker")
    fail(breaker, times=3)
    clock.now += 10
    breaker.record_success("a.ru")

    messages = [r.getMessage() for r in caplog.records if r.name == "circuit_breaker"]
    assert any("a.ru" in m and "заблокирован" in m for m in messages)
    assert any("a.ru" in m and "закрыта" in m for m in messages)


@pytest.mark.parametrize(
    ("kwargs", "name"),
    [({"failure_threshold": 0}, "failure_threshold"), ({"recovery_timeout": -1}, "recovery_timeout")],
)
def test_invalid_params(kwargs, name):
    with pytest.raises(ValueError, match=name):
        CircuitBreaker(**kwargs)


def test_defaults():
    breaker = CircuitBreaker()
    assert (breaker.failure_threshold, breaker.recovery_timeout) == (5, 30.0)
