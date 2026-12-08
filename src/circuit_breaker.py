"""Circuit breaker: временная блокировка домена, который подряд отвечает ошибками (день 5).

Состояния домена:
    closed     — всё нормально, запросы идут; неудачи подряд считаются
    open       — неудач подряд набралось failure_threshold: запросы к домену не отправляются
    half_open  — прошло recovery_timeout секунд: запросы снова пускаются «на пробу»;
                 первая удача закрывает цепь (closed), первая неудача снова открывает (open)

Зачем: если сайт лёг, нет смысла слать ему сотни запросов с повторами — это нагружает и его, и нас.
"Частота ошибок" здесь — число неудач подряд: любая удача обнуляет счётчик.
"""

import logging
import time
from collections.abc import Callable

logger = logging.getLogger(__name__)

CLOSED = "closed"
OPEN = "open"
HALF_OPEN = "half_open"


class CircuitBreaker:
    """Circuit breaker по доменам."""

    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_timeout: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """
        :param failure_threshold: сколько неудач подряд открывает цепь (>= 1)
        :param recovery_timeout:  через сколько секунд после открытия пробовать снова (>= 0)
        :param clock:             источник времени в секундах; подменяется в тестах
        """
        if failure_threshold < 1:
            raise ValueError("failure_threshold должен быть больше 0")
        if recovery_timeout < 0:
            raise ValueError("recovery_timeout не может быть отрицательным")

        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self._clock = clock
        self.failures: dict[str, int] = {}  # домен → неудач подряд
        self.opened_at: dict[str, float] = {}  # домен → когда цепь открылась (time.monotonic)
        self.trips = 0  # сколько раз цепь открывалась

    def state(self, domain: str) -> str:
        opened = self.opened_at.get(domain)
        if opened is None:
            return CLOSED
        if self._clock() - opened >= self.recovery_timeout:
            return HALF_OPEN
        return OPEN

    def allow(self, domain: str) -> bool:
        """Можно ли сейчас отправить запрос к домену."""
        return self.state(domain) != OPEN

    def retry_in(self, domain: str) -> float:
        """Через сколько секунд домен снова можно пробовать (0 — уже можно)."""
        opened = self.opened_at.get(domain)
        if opened is None:
            return 0.0
        return max(0.0, opened + self.recovery_timeout - self._clock())

    def record_success(self, domain: str) -> None:
        if domain in self.opened_at:
            logger.info("Circuit breaker: %s снова отвечает — цепь закрыта", domain)
        self.failures.pop(domain, None)
        self.opened_at.pop(domain, None)

    def record_failure(self, domain: str) -> None:
        state = self.state(domain)
        if state == HALF_OPEN:  # проба не удалась — снова блокируем
            self._open(domain)
            return
        if state == OPEN:  # запрос, начатый до открытия цепи, — счётчик уже не важен
            return

        self.failures[domain] = self.failures.get(domain, 0) + 1
        if self.failures[domain] >= self.failure_threshold:
            self._open(domain)

    def _open(self, domain: str) -> None:
        self.opened_at[domain] = self._clock()
        self.trips += 1
        logger.warning(
            "Circuit breaker: %s заблокирован на %.1f с (%s неудач подряд)",
            domain,
            self.recovery_timeout,
            self.failures.get(domain, 0),
        )

    @property
    def open_domains(self) -> list[str]:
        """Домены, заблокированные прямо сейчас."""
        return sorted(domain for domain in self.opened_at if self.state(domain) == OPEN)
