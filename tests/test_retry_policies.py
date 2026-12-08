"""Тесты шага 3 дня 5: RetryPolicy, политики по типу и статусу, Retry-After, логирование попыток.

Написаны ДО кода — фиксируют интерфейс:
    RetryPolicy(max_retries=3, base_delay=1.0, backoff_factor=2.0, max_delay=30.0)  — frozen dataclass
    RetryStrategy(..., policies={тип: RetryPolicy}, status_policies={статус: RetryPolicy})
    strategy.default_policy, strategy.policy_for(error), strategy.get_delay(attempt, error=None)
    CrawlerError(message, url=None, status=None, retry_after=None)

Счётчик попыток общий, лимит — из политики текущей ошибки (вариант «а»).
"""

import dataclasses
import logging
import time

import pytest

from errors import CrawlerError, NetworkError, ParseError, PermanentError, TransientError
from retry_strategy import RetryPolicy, RetryStrategy

EPS = 0.03
URL = "https://site.ru/page"
TINY = 0.001  # почти нулевая пауза, чтобы тесты не ждали


class Flaky:
    """Корутинная функция: сначала бросает ошибки по очереди, потом возвращает result."""

    def __init__(self, *errors: BaseException, result: str = "ok") -> None:
        self.errors = list(errors)
        self.result = result
        self.calls = 0

    async def __call__(self, *args, **kwargs) -> str:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return self.result


def http(status: int, retry_after: float | None = None) -> CrawlerError:
    """Ошибка, как её вернул бы classify_status: 5xx/429 — Transient, остальные — Permanent."""
    cls = TransientError if status in (408, 425, 429, 500, 502, 503, 504) else PermanentError
    return cls(f"HTTP {status}", url=URL, status=status, retry_after=retry_after)


def fast_policy(**kwargs) -> RetryPolicy:
    kwargs.setdefault("base_delay", TINY)
    return RetryPolicy(**kwargs)


# ---------- CrawlerError.retry_after ----------


def test_retry_after_defaults_to_none():
    assert CrawlerError("x").retry_after is None
    assert TransientError("HTTP 503", url=URL, status=503).retry_after is None


def test_retry_after_stored():
    assert http(429, retry_after=7.5).retry_after == 7.5


# ---------- RetryPolicy ----------


def test_policy_defaults():
    policy = RetryPolicy()

    assert (policy.max_retries, policy.base_delay, policy.backoff_factor, policy.max_delay) == (3, 1.0, 2.0, 30.0)


@pytest.mark.parametrize(
    ("kwargs", "attempt", "expected"),
    [
        ({}, 0, 1.0),
        ({}, 3, 8.0),
        ({}, 10, 30.0),
        ({"base_delay": 5.0}, 1, 10.0),
        ({"backoff_factor": 1.0}, 4, 1.0),
        ({"max_delay": 3.0}, 5, 3.0),
    ],
)
def test_policy_get_delay(kwargs, attempt, expected):
    assert RetryPolicy(**kwargs).get_delay(attempt) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("kwargs", "name"),
    [
        ({"max_retries": -1}, "max_retries"),
        ({"backoff_factor": 0.5}, "backoff_factor"),
        ({"base_delay": -1}, "base_delay"),
        ({"max_delay": -1}, "max_delay"),
    ],
)
def test_policy_validation(kwargs, name):
    with pytest.raises(ValueError, match=name):
        RetryPolicy(**kwargs)


def test_policy_is_frozen():
    """Политика неизменяема: одну и ту же можно безопасно отдать многим стратегиям."""
    with pytest.raises(dataclasses.FrozenInstanceError):
        RetryPolicy().max_retries = 10  # type: ignore[misc]


def test_policy_equality():
    assert RetryPolicy(max_retries=1) == RetryPolicy(max_retries=1)


# ---------- default_policy ----------


def test_default_policy_built_from_params():
    strategy = RetryStrategy(max_retries=5, backoff_factor=3.0, base_delay=0.5, max_delay=10.0)

    assert strategy.default_policy == RetryPolicy(max_retries=5, base_delay=0.5, backoff_factor=3.0, max_delay=10.0)


def test_old_attributes_kept():
    """Атрибуты шага 2 остаются — на них есть тесты и они удобны для логов."""
    strategy = RetryStrategy(max_retries=5)
    assert strategy.max_retries == 5


def test_strategy_validation_still_works():
    with pytest.raises(ValueError, match="max_retries"):
        RetryStrategy(max_retries=-1)


# ---------- policy_for ----------


def test_policy_for_without_overrides_is_default():
    strategy = RetryStrategy()
    assert strategy.policy_for(http(503)) is strategy.default_policy


def test_policy_for_by_type():
    network = RetryPolicy(max_retries=5)
    strategy = RetryStrategy(policies={NetworkError: network})

    assert strategy.policy_for(NetworkError("refused", url=URL)) is network
    assert strategy.policy_for(http(503)) is strategy.default_policy


def test_policy_for_by_status():
    limited = RetryPolicy(max_retries=1)
    strategy = RetryStrategy(status_policies={500: limited})

    assert strategy.policy_for(http(500)) is limited
    assert strategy.policy_for(http(503)) is strategy.default_policy


def test_status_wins_over_type():
    by_type = RetryPolicy(max_retries=5)
    by_status = RetryPolicy(max_retries=1)
    strategy = RetryStrategy(policies={TransientError: by_type}, status_policies={500: by_status})

    assert strategy.policy_for(http(500)) is by_status
    assert strategy.policy_for(http(503)) is by_type


class RateLimitedError(TransientError):
    """Подкласс для проверки «самая точная политика побеждает»."""


@pytest.mark.parametrize("base_first", [True, False], ids=["base-listed-first", "subclass-listed-first"])
def test_most_specific_type_wins(base_first):
    """Если есть политика и для TransientError, и для её подкласса, побеждает подкласс — независимо от порядка."""
    base = RetryPolicy(max_retries=2)
    special = RetryPolicy(max_retries=7)
    items = [(TransientError, base), (RateLimitedError, special)]
    policies = dict(items if base_first else reversed(items))
    strategy = RetryStrategy(policies=policies)

    assert strategy.policy_for(RateLimitedError("HTTP 429", url=URL)) is special
    assert strategy.policy_for(http(503)) is base


def test_policy_for_subclass_uses_parent_policy():
    parent = RetryPolicy(max_retries=4)
    strategy = RetryStrategy(policies={TransientError: parent})

    assert strategy.policy_for(RateLimitedError("HTTP 429")) is parent


def test_policy_for_foreign_error_without_status():
    """У чужой ошибки нет .status — это не должно падать."""
    strategy = RetryStrategy(status_policies={500: RetryPolicy(max_retries=1)})
    assert strategy.policy_for(ValueError("x")) is strategy.default_policy


# ---------- should_retry с политиками ----------


def test_should_retry_uses_policy_limit():
    strategy = RetryStrategy(max_retries=3, status_policies={500: RetryPolicy(max_retries=1)})

    assert strategy.should_retry(http(500), 0) is True
    assert strategy.should_retry(http(500), 1) is False
    assert strategy.should_retry(http(503), 1) is True
    assert strategy.should_retry(http(503), 3) is False


def test_retry_on_is_still_the_filter():
    """Политика для 404 не делает 404 повторяемой: PermanentError нет в retry_on."""
    strategy = RetryStrategy(status_policies={404: RetryPolicy(max_retries=5)})
    assert strategy.should_retry(http(404), 0) is False


def test_policy_with_zero_retries_disables_retry():
    strategy = RetryStrategy(policies={NetworkError: RetryPolicy(max_retries=0)})
    assert strategy.should_retry(NetworkError("refused"), 0) is False


# ---------- get_delay с политиками и Retry-After ----------


def test_get_delay_without_error_uses_default():
    assert RetryStrategy(base_delay=2.0).get_delay(1) == pytest.approx(4.0)


def test_get_delay_uses_error_policy():
    """429 — увеличенная задержка."""
    strategy = RetryStrategy(status_policies={429: RetryPolicy(base_delay=5.0)})

    assert strategy.get_delay(0, http(429)) == pytest.approx(5.0)
    assert strategy.get_delay(1, http(429)) == pytest.approx(10.0)
    assert strategy.get_delay(0, http(503)) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("retry_after", "expected"),
    [
        pytest.param(10.0, 10.0, id="server-asks-longer"),
        pytest.param(0.5, 1.0, id="policy-longer"),
        pytest.param(100.0, 30.0, id="capped-by-max-delay"),
        pytest.param(None, 1.0, id="no-header"),
    ],
)
def test_retry_after(retry_after, expected):
    strategy = RetryStrategy()  # пауза перед первым повтором — 1 с, max_delay — 30 с
    assert strategy.get_delay(0, http(429, retry_after=retry_after)) == pytest.approx(expected)


def test_retry_after_capped_by_error_policy_max():
    strategy = RetryStrategy(status_policies={429: RetryPolicy(max_delay=5.0)})
    assert strategy.get_delay(0, http(429, retry_after=60.0)) == pytest.approx(5.0)


def test_get_delay_foreign_error():
    assert RetryStrategy().get_delay(0, ValueError("x")) == pytest.approx(1.0)


# ---------- execute_with_retry с политиками ----------


async def test_500_retried_limited_times():
    """500 — ограниченно (1 повтор), 503 — обычно (3 повтора)."""
    strategy = RetryStrategy(base_delay=TINY, status_policies={500: fast_policy(max_retries=1)})

    func = Flaky(http(500), http(500), http(500))
    with pytest.raises(TransientError):
        await strategy.execute_with_retry(func)
    assert func.calls == 2

    func = Flaky(http(503), http(503), http(503))
    assert await strategy.execute_with_retry(func) == "ok"
    assert func.calls == 4


async def test_shared_counter_example_from_review():
    """503, 503, 500: при третьей попытке attempt=2, а лимит у 500 — 1 → стоп после трёх вызовов."""
    strategy = RetryStrategy(base_delay=TINY, status_policies={500: fast_policy(max_retries=1)})
    func = Flaky(http(503), http(503), http(500))

    with pytest.raises(TransientError) as caught:
        await strategy.execute_with_retry(func)

    assert caught.value.status == 500
    assert func.calls == 3


async def test_alternating_errors_stop_at_max_limit():
    """Общий счётчик: чередование ошибок не даёт бесконечных повторов."""
    strategy = RetryStrategy(base_delay=TINY, max_retries=3, policies={NetworkError: fast_policy(max_retries=3)})
    errors = [http(503), NetworkError("refused", url=URL)] * 10
    func = Flaky(*errors)

    with pytest.raises(CrawlerError):
        await strategy.execute_with_retry(func)
    assert func.calls == 4


async def test_network_policy_more_retries():
    strategy = RetryStrategy(base_delay=TINY, max_retries=1, policies={NetworkError: fast_policy(max_retries=4)})
    func = Flaky(*[NetworkError("refused", url=URL)] * 4)

    assert await strategy.execute_with_retry(func) == "ok"
    assert func.calls == 5


async def test_429_waits_longer():
    strategy = RetryStrategy(base_delay=TINY, status_policies={429: RetryPolicy(base_delay=0.15)})

    started = time.monotonic()
    await strategy.execute_with_retry(Flaky(http(429)))
    assert time.monotonic() - started >= 0.15 - EPS

    started = time.monotonic()
    await strategy.execute_with_retry(Flaky(http(503)))
    assert time.monotonic() - started < 0.1


async def test_retry_after_used_in_execute():
    strategy = RetryStrategy(base_delay=TINY)
    started = time.monotonic()
    await strategy.execute_with_retry(Flaky(http(429, retry_after=0.15)))

    assert time.monotonic() - started >= 0.15 - EPS


async def test_execute_passes_error_to_get_delay(monkeypatch):
    strategy = RetryStrategy(base_delay=TINY)
    seen = []

    def spy(attempt, error=None):
        seen.append((attempt, getattr(error, "status", None)))
        return 0.0

    monkeypatch.setattr(strategy, "get_delay", spy)
    await strategy.execute_with_retry(Flaky(http(503), http(429)))

    assert seen == [(0, 503), (1, 429)]


# ---------- логирование ----------


@pytest.fixture
def logs(caplog):
    caplog.set_level(logging.DEBUG, logger="retry_strategy")
    return caplog


def records(caplog, level: int) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "retry_strategy" and r.levelno == level]


async def test_retry_logged_with_type_url_attempt_delay(logs):
    strategy = RetryStrategy(base_delay=TINY)
    await strategy.execute_with_retry(Flaky(http(503)))

    warnings = records(logs, logging.WARNING)
    assert len(warnings) == 1
    message = warnings[0]
    assert "TransientError" in message
    assert "HTTP 503" in message
    assert URL in message
    assert "1/" in message  # номер попытки: «попытка 1/4»
    assert "через" in message  # время до следующей попытки


async def test_each_retry_logged(logs):
    strategy = RetryStrategy(base_delay=TINY)
    await strategy.execute_with_retry(Flaky(http(503), http(502), NetworkError("refused", url=URL)))

    assert len(records(logs, logging.WARNING)) == 3


async def test_success_after_retries_logged(logs):
    strategy = RetryStrategy(base_delay=TINY)
    await strategy.execute_with_retry(Flaky(http(503), http(503)))

    infos = records(logs, logging.INFO)
    assert len(infos) == 1
    assert URL in infos[0]
    assert "3" in infos[0]  # «с 3-й попытки»


async def test_success_first_try_is_quiet(logs):
    await RetryStrategy().execute_with_retry(Flaky())

    assert [r for r in logs.records if r.name == "retry_strategy" and r.levelno >= logging.INFO] == []


async def test_final_failure_logged(logs):
    strategy = RetryStrategy(base_delay=TINY, max_retries=1)
    with pytest.raises(TransientError):
        await strategy.execute_with_retry(Flaky(http(503), http(503)))

    errors = records(logs, logging.ERROR)
    assert len(errors) == 1
    assert "TransientError" in errors[0]
    assert URL in errors[0]


async def test_permanent_error_logged_as_final_failure(logs):
    with pytest.raises(PermanentError):
        await RetryStrategy().execute_with_retry(Flaky(http(404)))

    assert records(logs, logging.WARNING) == []  # повтора не было
    errors = records(logs, logging.ERROR)
    assert len(errors) == 1
    assert "PermanentError" in errors[0]
    assert "HTTP 404" in errors[0]


async def test_foreign_error_without_url_does_not_break_logging(logs):
    """У чужой ошибки нет .url — лог всё равно пишется, а наружу летит исходная ошибка."""
    with pytest.raises(KeyError):
        await RetryStrategy().execute_with_retry(Flaky(KeyError("x")))

    assert len(records(logs, logging.ERROR)) == 1


async def test_parse_error_not_retried(logs):
    with pytest.raises(ParseError):
        await RetryStrategy().execute_with_retry(Flaky(ParseError("bad html", url=URL)))
    assert records(logs, logging.WARNING) == []
