"""Повторы с экспоненциальным backoff (день 5, шаг 2).

КАРКАС: сигнатуры и докстринги готовы, тела — ваша задача (ищите TODO).
Проверка: python -m pytest tests/test_retry_strategy.py -v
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
        # TODO 1: проверки — ValueError с именем параметра в сообщении, если:
        #   max_retries < 0, backoff_factor < 1, base_delay < 0, max_delay < 0
        # TODO 2: сохранить параметры в одноимённые атрибуты.
        #   self.retry_on — кортеж: tuple(retry_on) или DEFAULT_RETRY_ON, если retry_on is None.
        #   Почему кортеж, а не список? Подсказка: что принимает isinstance вторым аргументом
        #   и что будет, если кто-то снаружи изменит переданный список?
        raise NotImplementedError

    def get_delay(self, attempt: int) -> float:
        """Пауза перед повтором номер attempt (0 — первый повтор)."""
        # TODO 3: формула из докстринга класса (вспомните backoff_delay из rate_limiter.py)
        raise NotImplementedError

    def should_retry(self, error: BaseException, attempt: int) -> bool:
        """Повторять ли после ошибки error, если уже сделано attempt повторов."""
        # TODO 4: ошибка подходит по типу (isinstance) И повторы ещё не кончились
        raise NotImplementedError

    async def execute_with_retry(
        self,
        func: Callable[..., Awaitable[Any]],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """
        Вызывает await func(*args, **kwargs); при ошибке из retry_on ждёт get_delay() и повторяет.

        :return: результат первой успешной попытки
        :raises: ошибку не из retry_on — сразу; ошибку из retry_on — когда попытки кончились
        """
        # TODO 5: цикл по attempt = 0, 1, 2, …
        #   try:   return await func(*args, **kwargs)
        #   except Exception as error:
        #       если не should_retry(error, attempt) → пробросить (голый raise сохраняет traceback)
        #       иначе → await asyncio.sleep(self.get_delay(attempt))
        #
        # Важно: передавайте именно ФУНКЦИЮ и аргументы, а не готовую корутину.
        # Корутину func(url) можно await-нуть только один раз — повторить её нельзя.
        #
        # Вопрос: почему except Exception, а не except BaseException? Что будет с отменой задачи
        # (asyncio.CancelledError) во время паузы?
        _ = asyncio  # уберите эту строку, когда используете asyncio.sleep
        raise NotImplementedError
