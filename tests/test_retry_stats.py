"""Тесты статистики RetryStrategy (RetryStats): ошибки по типам, успешные повторы, время, постоянные ошибки."""

import pytest

from errors import NetworkError, PermanentError, TransientError
from retry_strategy import RetryStats, RetryStrategy

URL = "https://site.ru/page"


class Flaky:
    def __init__(self, *errors: BaseException) -> None:
        self.errors = list(errors)

    async def __call__(self) -> str:
        if self.errors:
            raise self.errors.pop(0)
        return "ok"


def strategy(**kwargs) -> RetryStrategy:
    kwargs.setdefault("base_delay", 0.01)
    return RetryStrategy(**kwargs)


def transient(status: int = 503, url: str = URL) -> TransientError:
    return TransientError(f"HTTP {status}", url=url, status=status)


def test_empty_stats():
    stats = RetryStats()

    assert stats.to_dict() == {
        "calls": 0,
        "retries": 0,
        "successful_retries": 0,
        "failed": 0,
        "retry_time": 0.0,
        "avg_retry_time": 0.0,
        "errors_by_type": {},
        "permanent_errors": {},
    }


async def test_success_first_try_counts_call_only():
    s = strategy()
    await s.execute_with_retry(Flaky())

    assert s.stats.calls == 1
    assert (s.stats.retries, s.stats.successful_retries, s.stats.failed) == (0, 0, 0)
    assert s.stats.errors_by_type == {}


async def test_successful_retry_counted():
    s = strategy()
    await s.execute_with_retry(Flaky(transient(), NetworkError("refused", url=URL)))

    assert s.stats.retries == 2
    assert s.stats.successful_retries == 1
    assert s.stats.failed == 0
    assert s.stats.errors_by_type == {"TransientError": 1, "NetworkError": 1}


async def test_every_failed_attempt_counted_by_type():
    s = strategy(max_retries=2)
    with pytest.raises(TransientError):
        await s.execute_with_retry(Flaky(transient(), transient(), transient()))

    assert s.stats.errors_by_type == {"TransientError": 3}
    assert s.stats.failed == 1
    assert s.stats.successful_retries == 0


async def test_permanent_error_listed():
    s = strategy()
    with pytest.raises(PermanentError):
        await s.execute_with_retry(Flaky(PermanentError("HTTP 404", url=URL, status=404)))

    assert s.stats.permanent_errors == {URL: "HTTP 404"}
    assert s.stats.errors_by_type == {"PermanentError": 1}
    assert s.stats.retries == 0


async def test_transient_failure_not_in_permanent_list():
    s = strategy(max_retries=0)
    with pytest.raises(TransientError):
        await s.execute_with_retry(Flaky(transient()))

    assert s.stats.permanent_errors == {}


async def test_retry_time_and_average():
    """Два повтора с паузами 0.01 и 0.02 — retry_time не меньше 0.03, среднее — retry_time / 2."""
    s = strategy(base_delay=0.01, backoff_factor=2)
    await s.execute_with_retry(Flaky(transient(), transient()))

    assert s.stats.retry_time >= 0.03 - 0.02  # допуск на таймер Windows
    assert s.stats.avg_retry_time == pytest.approx(s.stats.retry_time / 2)


async def test_stats_accumulate_across_calls():
    s = strategy()
    await s.execute_with_retry(Flaky(transient()))
    await s.execute_with_retry(Flaky())
    with pytest.raises(PermanentError):
        await s.execute_with_retry(Flaky(PermanentError("HTTP 403", url="https://site.ru/x", status=403)))

    assert s.stats.calls == 3
    assert s.stats.successful_retries == 1
    assert s.stats.failed == 1
    assert s.stats.permanent_errors == {"https://site.ru/x": "HTTP 403"}


async def test_reset():
    s = strategy()
    await s.execute_with_retry(Flaky(transient()))
    s.stats.reset()

    assert s.stats.to_dict() == RetryStats().to_dict()


def test_record_error_manual():
    """Ошибки вне стратегии (например, ParseError в краулере) можно добавить вручную."""
    stats = RetryStats()
    stats.record_error(ValueError("x"))
    stats.record_error(ValueError("y"))

    assert stats.errors_by_type == {"ValueError": 2}


def test_to_dict_returns_copies():
    stats = RetryStats()
    stats.record_error(ValueError("x"))
    data = stats.to_dict()
    data["errors_by_type"]["ValueError"] = 100

    assert stats.errors_by_type["ValueError"] == 1
