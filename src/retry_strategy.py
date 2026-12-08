"""Повторы с экспоненциальным backoff (день 5).

    strategy = RetryStrategy(max_retries=3, backoff_factor=2.0, retry_on=[TransientError, NetworkError])
    page = await strategy.execute_with_retry(fetch_or_raise, url)

func должна сигнализировать об ошибке исключением: стратегия видит только исключения.
Функция, которая «проглатывает» ошибку и возвращает "" (как AsyncCrawler.fetch_url), для неё всегда успешна.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from errors import NetworkError, TransientError

DEFAULT_RETRY_ON: tuple[type[BaseException], ...] = (TransientError, NetworkError)


class RetryStrategy:
    """
    Выполняет корутинную функцию и повторяет её при ошибках из retry_on.

    Пауза перед повтором номер attempt (0 — первый повтор): base_delay * backoff_factor ** attempt,
    но не больше max_delay. При backoff_factor=2 и base_delay=1: 1 с, 2 с, 4 с, 8 с…

    Ошибки не из retry_on (например, PermanentError) пробрасываются сразу, без повторов.
    Когда попытки кончились, пробрасывается последняя ошибка.
    Состояния между вызовами нет: одну стратегию можно использовать для многих URL одновременно.
    """

    def __init__(
        self,
        max_retries: int = 3,
        backoff_factor: float = 2.0,
        retry_on: list[type[BaseException]] | None = None,
        base_delay: float = 1.0,
        max_delay: float = 30.0,
    ) -> None:
        """
        :param max_retries:    сколько раз повторить после первой неудачи (0 — без повторов)
        :param backoff_factor: во сколько раз растёт пауза с каждым повтором (>= 1)
        :param retry_on:       типы ошибок, которые повторяем; None — TransientError и NetworkError
        :param base_delay:     пауза перед первым повтором, с (>= 0)
        :param max_delay:      верхняя граница паузы, с (>= 0)
        """
        if max_retries < 0:
            raise ValueError("max_retries не может быть отрицательным")
        if backoff_factor < 1:
            raise ValueError("backoff_factor должен быть не меньше 1")
        if base_delay < 0:
            raise ValueError("base_delay не может быть отрицательным")
        if max_delay < 0:
            raise ValueError("max_delay не может быть отрицательным")

        self.max_retries = max_retries
        self.backoff_factor = backoff_factor
        self.base_delay = base_delay
        self.max_delay = max_delay
        # кортеж: его принимает isinstance, и это своя копия — изменение переданного списка нас не заденет
        self.retry_on: tuple[type[BaseException], ...] = DEFAULT_RETRY_ON if retry_on is None else tuple(retry_on)

    def get_delay(self, attempt: int) -> float:
        """Пауза перед повтором номер attempt (0 — первый повтор)."""
        return min(self.base_delay * self.backoff_factor**attempt, self.max_delay)

    def should_retry(self, error: BaseException, attempt: int) -> bool:
        """Повторять ли после ошибки error, если уже сделано attempt повторов."""
        return isinstance(error, self.retry_on) and attempt < self.max_retries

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

        :return: результат первой успешной попытки
        :raises: ошибку не из retry_on — сразу; ошибку из retry_on — когда попытки кончились
        """
        attempt = 0
        while True:
            try:
                return await func(*args, **kwargs)
            # Exception, а не BaseException: asyncio.CancelledError (BaseException) пролетает мимо,
            # и отмена задачи не превращается в «ещё одну попытку»
            except Exception as error:
                if not self.should_retry(error, attempt):
                    raise  # голый raise: та же ошибка с исходным traceback
                await asyncio.sleep(self.get_delay(attempt))
                attempt += 1
