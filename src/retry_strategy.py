"""Повторы с экспоненциальным backoff (день 5).

    strategy = RetryStrategy(
        max_retries=3, backoff_factor=2.0, retry_on=[TransientError, NetworkError],
        policies={NetworkError: RetryPolicy(max_retries=5, base_delay=0.5)},   # по типу ошибки
        status_policies={429: RetryPolicy(base_delay=5.0), 500: RetryPolicy(max_retries=1)},  # по статусу
    )
    page = await strategy.execute_with_retry(crawler.fetch_or_raise, url)

func должна сигнализировать об ошибке исключением: стратегия видит только исключения.
Функция, которая «проглатывает» ошибку и возвращает "" (как AsyncCrawler.fetch_url), для неё всегда успешна.
"""

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from errors import NetworkError, PermanentError, TransientError

logger = logging.getLogger(__name__)

DEFAULT_RETRY_ON: tuple[type[BaseException], ...] = (TransientError, NetworkError)


@dataclass(frozen=True)
class RetryPolicy:
    """Как повторять одну категорию ошибок: сколько раз и с какими паузами.

    Пауза перед повтором номер attempt (0 — первый повтор): base_delay * backoff_factor ** attempt,
    но не больше max_delay. Неизменяема: одну политику можно отдать многим стратегиям.
    """

    max_retries: int = 3
    base_delay: float = 1.0
    backoff_factor: float = 2.0
    max_delay: float = 30.0

    def __post_init__(self) -> None:
        if self.max_retries < 0:
            raise ValueError("max_retries не может быть отрицательным")
        if self.backoff_factor < 1:
            raise ValueError("backoff_factor должен быть не меньше 1")
        if self.base_delay < 0:
            raise ValueError("base_delay не может быть отрицательным")
        if self.max_delay < 0:
            raise ValueError("max_delay не может быть отрицательным")

    def get_delay(self, attempt: int) -> float:
        return min(self.base_delay * self.backoff_factor**attempt, self.max_delay)


@dataclass
class RetryStats:
    """Статистика стратегии: ошибки по типам, повторы, время на повторы, URL с постоянными ошибками."""

    calls: int = 0  # вызовов execute_with_retry
    retries: int = 0  # сделанных повторов
    successful_retries: int = 0  # вызовов, которые удались после хотя бы одного повтора
    failed: int = 0  # вызовов, закончившихся ошибкой
    retry_time: float = 0.0  # секунд от первой неудачи до итога (только для вызовов с ошибками)
    errors_by_type: Counter[str] = field(default_factory=Counter)  # каждая неудачная попытка
    permanent_errors: dict[str, str] = field(default_factory=dict)  # url → текст постоянной ошибки

    @property
    def avg_retry_time(self) -> float:
        """Среднее время на один повтор: пауза + сама повторная попытка."""
        return self.retry_time / self.retries if self.retries else 0.0

    def record_error(self, error: BaseException) -> None:
        self.errors_by_type[type(error).__name__] += 1

    def reset(self) -> None:
        self.__init__()  # type: ignore[misc]

    def to_dict(self) -> dict:
        return {
            "calls": self.calls,
            "retries": self.retries,
            "successful_retries": self.successful_retries,
            "failed": self.failed,
            "retry_time": self.retry_time,
            "avg_retry_time": self.avg_retry_time,
            "errors_by_type": dict(self.errors_by_type),
            "permanent_errors": dict(self.permanent_errors),
        }


class RetryStrategy:
    """
    Выполняет корутинную функцию и повторяет её при ошибках из retry_on.

    Правила повтора задаются политиками (RetryPolicy). Политика для ошибки выбирается так:
    статус ошибки (status_policies) → тип ошибки с учётом наследования (policies, побеждает
    самый точный тип) → политика по умолчанию (из max_retries, backoff_factor, base_delay, max_delay).

    Счётчик попыток общий для вызова, лимит берётся из политики текущей ошибки:
    после 503, 503 ошибка 500 с лимитом 1 сразу останавливает повторы (попыток уже 2).

    Ошибки не из retry_on (например, PermanentError) пробрасываются сразу, без повторов.
    Когда попытки кончились, пробрасывается последняя ошибка.
    Между вызовами хранится только статистика (self.stats): одну стратегию можно использовать
    для многих URL одновременно.
    """

    def __init__(
        self,
        max_retries: int = 3,
        backoff_factor: float = 2.0,
        retry_on: list[type[BaseException]] | None = None,
        base_delay: float = 1.0,
        max_delay: float = 30.0,
        *,
        policies: dict[type[BaseException], RetryPolicy] | None = None,
        status_policies: dict[int, RetryPolicy] | None = None,
    ) -> None:
        """
        :param max_retries:     сколько раз повторить после первой неудачи (0 — без повторов)
        :param backoff_factor:  во сколько раз растёт пауза с каждым повтором (>= 1)
        :param retry_on:        типы ошибок, которые повторяем; None — TransientError и NetworkError
        :param base_delay:      пауза перед первым повтором, с (>= 0)
        :param max_delay:       верхняя граница паузы, с (>= 0)
        :param policies:        свои правила для типов ошибок: {NetworkError: RetryPolicy(...)}
        :param status_policies: свои правила для HTTP-статусов: {429: RetryPolicy(...)}
        """
        # проверки параметров — в RetryPolicy.__post_init__
        self.default_policy = RetryPolicy(
            max_retries=max_retries, base_delay=base_delay, backoff_factor=backoff_factor, max_delay=max_delay
        )
        self.max_retries = max_retries
        self.backoff_factor = backoff_factor
        self.base_delay = base_delay
        self.max_delay = max_delay
        # кортеж: его принимает isinstance, и это своя копия — изменение переданного списка нас не заденет
        self.retry_on: tuple[type[BaseException], ...] = DEFAULT_RETRY_ON if retry_on is None else tuple(retry_on)
        self.policies: dict[type[BaseException], RetryPolicy] = dict(policies or {})
        self.status_policies: dict[int, RetryPolicy] = dict(status_policies or {})
        self.stats = RetryStats()

    def policy_for(self, error: BaseException) -> RetryPolicy:
        """Политика для ошибки: статус → самый точный тип → политика по умолчанию."""
        status = getattr(error, "status", None)
        if status is not None and status in self.status_policies:
            return self.status_policies[status]
        # __mro__ — класс ошибки и его предки от самого точного к общему: подкласс побеждает родителя
        for cls in type(error).__mro__:
            if cls in self.policies:
                return self.policies[cls]
        return self.default_policy

    def get_delay(self, attempt: int, error: BaseException | None = None) -> float:
        """Пауза перед повтором номер attempt (0 — первый повтор).

        Retry-After от сервера (error.retry_after) удлиняет паузу, но не дальше max_delay политики.
        """
        policy = self.default_policy if error is None else self.policy_for(error)
        delay = policy.get_delay(attempt)
        retry_after = getattr(error, "retry_after", None)
        if retry_after is not None:
            delay = min(max(delay, retry_after), policy.max_delay)
        return delay

    def should_retry(self, error: BaseException, attempt: int) -> bool:
        """Повторять ли после ошибки error, если уже сделано attempt повторов.

        Лимит — из политики текущей ошибки, счётчик attempt — общий для всех ошибок вызова.
        """
        return isinstance(error, self.retry_on) and attempt < self.policy_for(error).max_retries

    async def execute_with_retry(
        self,
        func: Callable[..., Awaitable[Any]],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """
        Вызывает await func(*args, **kwargs); при ошибке из retry_on ждёт get_delay() и повторяет.

        Передаётся функция, а не готовая корутина: корутину можно await-нуть только один раз,
        а для повтора нужен новый вызов func(*args, **kwargs).

        Лог (logger "retry_strategy"): WARNING на каждый повтор (тип, URL, попытка, пауза),
        INFO при успехе после повторов, ERROR при окончательной неудаче.

        :return: результат первой успешной попытки
        :raises: ошибку не из retry_on — сразу; ошибку из retry_on — когда попытки кончились
        """
        self.stats.calls += 1
        attempt = 0
        first_failure: float | None = None
        url = "(url неизвестен)"

        while True:
            try:
                result = await func(*args, **kwargs)
            # Exception, а не BaseException: asyncio.CancelledError (BaseException) пролетает мимо,
            # и отмена задачи не превращается в «ещё одну попытку»
            except Exception as error:
                self.stats.record_error(error)
                url = getattr(error, "url", None) or url
                if first_failure is None:
                    first_failure = time.perf_counter()

                if not self.should_retry(error, attempt):
                    self._record_failure(error, url, attempt, first_failure)
                    raise  # голый raise: та же ошибка с исходным traceback

                delay = self.get_delay(attempt, error)
                logger.warning(
                    "%s (%s) %s: попытка %d/%d не удалась, повтор через %.2f с",
                    type(error).__name__,
                    error,
                    url,
                    attempt + 1,
                    self.policy_for(error).max_retries + 1,
                    delay,
                )
                self.stats.retries += 1
                await asyncio.sleep(delay)
                attempt += 1
            else:
                if first_failure is not None:
                    self.stats.successful_retries += 1
                    self.stats.retry_time += time.perf_counter() - first_failure
                    logger.info("%s: успех с %d-й попытки", url, attempt + 1)
                return result

    def _record_failure(self, error: BaseException, url: str, attempt: int, first_failure: float) -> None:
        self.stats.failed += 1
        if attempt > 0:
            self.stats.retry_time += time.perf_counter() - first_failure
        if isinstance(error, PermanentError):
            self.stats.permanent_errors[url] = str(error)
        logger.error("%s: не удалось — %s (%s), попыток %d", url, type(error).__name__, error, attempt + 1)
