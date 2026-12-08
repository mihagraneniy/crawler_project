"""Тесты RetryStrategy (день 5, шаг 2): повторы, retry_on, экспоненциальный backoff, параметры."""

import asyncio
import time

import pytest

from errors import NetworkError, ParseError, PermanentError, TransientError
from retry_strategy import RetryStrategy

EPS = 0.03  # грубый таймер Windows
URL = "https://site.ru/page"


class Flaky:
    """Корутинная функция: сначала бросает ошибки из errors по очереди, потом возвращает result."""

    def __init__(self, *errors: BaseException, result: str = "ok") -> None:
        self.errors = list(errors)
        self.result = result
        self.calls: list[tuple[tuple, dict]] = []

    async def __call__(self, *args, **kwargs) -> str:
        self.calls.append((args, kwargs))
        if self.errors:
            raise self.errors.pop(0)
        return self.result


def fast(**kwargs) -> RetryStrategy:
    """Стратегия с крошечными паузами — тесты не ждут секундами."""
    kwargs.setdefault("base_delay", 0.001)
    return RetryStrategy(**kwargs)


def transient(status: int = 503) -> TransientError:
    return TransientError(f"HTTP {status}", url=URL, status=status)


# ---------- параметры ----------


def test_defaults():
    strategy = RetryStrategy()

    assert strategy.max_retries == 3
    assert strategy.backoff_factor == 2.0
    assert strategy.base_delay == 1.0
    assert strategy.max_delay == 30.0
    assert set(strategy.retry_on) == {TransientError, NetworkError}


def test_retry_on_custom():
    assert tuple(RetryStrategy(retry_on=[PermanentError]).retry_on) == (PermanentError,)


def test_retry_on_not_affected_by_outside_changes():
    """Стратегия хранит свою копию: изменение переданного списка на неё не влияет."""
    retry_on = [TransientError]
    strategy = RetryStrategy(retry_on=retry_on)
    retry_on.append(PermanentError)

    assert PermanentError not in strategy.retry_on


@pytest.mark.parametrize(
    ("kwargs", "name"),
    [
        ({"max_retries": -1}, "max_retries"),
        ({"backoff_factor": 0.5}, "backoff_factor"),
        ({"base_delay": -0.1}, "base_delay"),
        ({"max_delay": -1}, "max_delay"),
    ],
)
def test_invalid_params(kwargs, name):
    with pytest.raises(ValueError, match=name):
        RetryStrategy(**kwargs)


@pytest.mark.parametrize("kwargs", [{"max_retries": 0}, {"backoff_factor": 1.0}, {"base_delay": 0}, {"max_delay": 0}])
def test_boundary_params_allowed(kwargs):
    RetryStrategy(**kwargs)


# ---------- get_delay: экспоненциальный backoff ----------


@pytest.mark.parametrize(
    ("kwargs", "attempt", "expected"),
    [
        pytest.param({}, 0, 1.0, id="first-retry"),
        pytest.param({}, 1, 2.0, id="doubles"),
        pytest.param({}, 2, 4.0, id="quadruples"),
        pytest.param({}, 3, 8.0, id="third"),
        pytest.param({}, 10, 30.0, id="capped"),
        pytest.param({"backoff_factor": 3.0}, 2, 9.0, id="factor-3"),
        pytest.param({"backoff_factor": 1.0}, 5, 1.0, id="factor-1-constant"),
        pytest.param({"base_delay": 0.5}, 2, 2.0, id="custom-base"),
        pytest.param({"max_delay": 5}, 3, 5.0, id="custom-max"),
        pytest.param({"base_delay": 0}, 3, 0.0, id="zero-base"),
    ],
)
def test_get_delay(kwargs, attempt, expected):
    assert RetryStrategy(**kwargs).get_delay(attempt) == pytest.approx(expected)


def test_delay_grows_exponentially():
    strategy = RetryStrategy(base_delay=1, backoff_factor=2, max_delay=1000)
    delays = [strategy.get_delay(n) for n in range(5)]

    assert delays == [1, 2, 4, 8, 16]


# ---------- should_retry ----------


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(transient(), True, id="transient"),
        pytest.param(NetworkError("refused", url=URL), True, id="network"),
        pytest.param(PermanentError("HTTP 404", url=URL, status=404), False, id="permanent"),
        pytest.param(ParseError("bad html", url=URL), False, id="parse"),
        pytest.param(ValueError("чужая ошибка"), False, id="foreign"),
    ],
)
def test_should_retry_by_type(error, expected):
    assert RetryStrategy().should_retry(error, attempt=0) is expected


def test_should_retry_until_limit():
    strategy = RetryStrategy(max_retries=2)

    assert strategy.should_retry(transient(), 0) is True
    assert strategy.should_retry(transient(), 1) is True
    assert strategy.should_retry(transient(), 2) is False  # два повтора уже сделано


def test_should_retry_subclass():
    """isinstance: подкласс ошибки из retry_on тоже повторяется."""

    class RateLimited(TransientError):
        pass

    assert RetryStrategy().should_retry(RateLimited("HTTP 429"), 0) is True


# ---------- execute_with_retry ----------


async def test_success_first_try():
    func = Flaky()

    assert await fast().execute_with_retry(func) == "ok"
    assert len(func.calls) == 1


async def test_args_and_kwargs_passed_every_time():
    func = Flaky(transient())
    await fast().execute_with_retry(func, URL, timeout=5)

    assert func.calls == [((URL,), {"timeout": 5})] * 2


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(transient(503), id="503"),
        pytest.param(transient(429), id="429"),
        pytest.param(TransientError("Request timeout", url=URL), id="timeout"),
        pytest.param(NetworkError("Connection refused", url=URL), id="network"),
    ],
)
async def test_retryable_error_then_success(error):
    func = Flaky(error, error)

    assert await fast().execute_with_retry(func) == "ok"
    assert len(func.calls) == 3


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(PermanentError("HTTP 404", url=URL, status=404), id="404"),
        pytest.param(PermanentError("HTTP 403", url=URL, status=403), id="403"),
        pytest.param(ParseError("bad html", url=URL), id="parse"),
    ],
)
async def test_non_retryable_raised_immediately(error):
    func = Flaky(error)

    with pytest.raises(type(error)) as caught:
        await fast().execute_with_retry(func)

    assert caught.value is error
    assert len(func.calls) == 1


async def test_foreign_exception_not_retried():
    func = Flaky(KeyError("x"))

    with pytest.raises(KeyError):
        await fast().execute_with_retry(func)
    assert len(func.calls) == 1


async def test_retries_exhausted_raises_last_error():
    errors = [transient(503), transient(502), transient(504)]
    func = Flaky(*errors)

    with pytest.raises(TransientError) as caught:
        await fast(max_retries=2).execute_with_retry(func)

    assert caught.value is errors[-1]
    assert len(func.calls) == 3  # 1 попытка + 2 повтора


async def test_zero_retries_means_single_call():
    func = Flaky(transient())

    with pytest.raises(TransientError):
        await fast(max_retries=0).execute_with_retry(func)
    assert len(func.calls) == 1


async def test_custom_retry_on():
    """retry_on=[PermanentError]: теперь повторяется PermanentError, а TransientError — нет."""
    strategy = fast(retry_on=[PermanentError])

    assert await strategy.execute_with_retry(Flaky(PermanentError("HTTP 404"))) == "ok"
    with pytest.raises(TransientError):
        await strategy.execute_with_retry(Flaky(transient()))


async def test_retry_on_builtin_exceptions():
    func = Flaky(ConnectionResetError(), ConnectionResetError())

    assert await fast(retry_on=[OSError]).execute_with_retry(func) == "ok"


async def test_delays_follow_get_delay(monkeypatch):
    """Перед повтором N стратегия спрашивает get_delay(N-1): attempt = 0, 1, 2."""
    strategy = RetryStrategy(max_retries=3)
    asked: list[int] = []

    def spy(attempt: int, error=None) -> float:  # с шага 3 get_delay получает и ошибку
        asked.append(attempt)
        return 0.0

    monkeypatch.setattr(strategy, "get_delay", spy)
    await strategy.execute_with_retry(Flaky(transient(), transient(), transient()))

    assert asked == [0, 1, 2]


async def test_no_delay_before_first_try_and_after_last(monkeypatch):
    strategy = RetryStrategy(max_retries=1)
    asked: list[int] = []
    monkeypatch.setattr(strategy, "get_delay", lambda attempt, error=None: asked.append(attempt) or 0.0)

    with pytest.raises(TransientError):
        await strategy.execute_with_retry(Flaky(transient(), transient()))

    assert asked == [0]  # одна пауза между двумя попытками; после последней не ждём


async def test_backoff_pause_is_real():
    """base 0.05, factor 2: паузы 0.05 + 0.1 = 0.15 с."""
    strategy = RetryStrategy(max_retries=2, base_delay=0.05, backoff_factor=2)
    started = time.monotonic()
    await strategy.execute_with_retry(Flaky(transient(), transient()))

    assert time.monotonic() - started >= 0.15 - EPS


async def test_cancel_during_pause_propagates():
    """Отмена задачи во время паузы не превращается в повтор: CancelledError летит наружу."""
    func = Flaky(transient(), transient())
    task = asyncio.create_task(RetryStrategy(base_delay=10).execute_with_retry(func))
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(func.calls) == 1


async def test_same_strategy_reusable():
    """Стратегия не хранит состояние между вызовами: каждый вызов начинает с attempt=0."""
    strategy = fast(max_retries=1)

    assert await strategy.execute_with_retry(Flaky(transient())) == "ok"
    assert await strategy.execute_with_retry(Flaky(transient())) == "ok"
