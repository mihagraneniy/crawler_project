"""Ошибки краулера и их классификация.

Иерархия:
    CrawlerError            базовый класс: сообщение, url, status
    ├── TransientError      временные: таймауты, 429, 503, 500… — имеет смысл повторить
    ├── NetworkError        сеть: отказ в соединении, DNS, обрыв — имеет смысл повторить
    ├── PermanentError      постоянные: 404, 403, 401… — повторять бесполезно
    ├── ParseError          страница загрузилась, но не разобралась
    ├── CircuitOpenError    домен временно заблокирован circuit breaker'ом
    └── StorageError        не удалось сохранить результаты (файл, база данных) — день 6

classify_status / classify_exception не бросают, а возвращают ошибку нашего типа:
бросает вызывающий код — `raise classify_exception(error, url) from error`.
"""

import asyncio

import aiohttp


class CrawlerError(Exception):
    """Базовый класс всех ошибок краулера.

    retry_after — сколько секунд сервер попросил подождать (заголовок Retry-After у 429/503), иначе None.
    """

    def __init__(
        self,
        message: str,
        url: str | None = None,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.url = url
        self.status = status
        self.retry_after = retry_after


class TransientError(CrawlerError):
    """Временные ошибки (таймауты, 503, 429)."""


class PermanentError(CrawlerError):
    """Постоянные ошибки (404, 403, 401)."""


class NetworkError(CrawlerError):
    """Сетевые ошибки (connection refused, DNS)."""


class ParseError(CrawlerError):
    """Ошибки парсинга."""


class CircuitOpenError(CrawlerError):
    """Домен временно заблокирован circuit breaker'ом: запрос не отправлялся."""


class StorageError(CrawlerError):
    """Ошибка сохранения результатов (нет доступа к файлу, диск полон, база заблокирована).

    Хранилища (storage.py) оборачивают в неё OSError, sqlite3.Error и т. п.:
    `raise StorageError(f"...: {error}", url=self.path) from error` — в url кладём путь к файлу.
    """


# HTTP-статусы, при которых имеет смысл повторить запрос
TRANSIENT_STATUSES = frozenset({
    408,  # Request Timeout
    425,  # Too Early
    429,  # Too Many Requests
    500,  # Internal Server Error
    502,  # Bad Gateway
    503,  # Service Unavailable
    504,  # Gateway Timeout
})


def classify_status(status: int, url: str | None = None) -> CrawlerError:
    """HTTP-статус ошибки → TransientError или PermanentError."""

    message = f"HTTP {status}"

    if status in TRANSIENT_STATUSES:
        return TransientError(message, url, status)

    return PermanentError(message, url, status)


def classify_exception(error: Exception, url: str | None = None) -> CrawlerError:
    """Исключение aiohttp/asyncio → соответствующий тип ошибки."""

    # Если ошибка уже классифицирована — возвращаем без изменений
    if isinstance(error, CrawlerError):
        return error

    # HTTP-ошибки (4xx, 5xx)
    if isinstance(error, aiohttp.ClientResponseError):
        if url is None and error.request_info is not None:  # request_info бывает None, если ошибку создали вручную
            url = str(error.request_info.real_url)
        return classify_status(status=error.status, url=url)

    # Таймауты — временные ошибки. Проверка раньше ClientConnectionError:
    # aiohttp.ServerTimeoutError — подкласс и TimeoutError, и ClientConnectionError
    if isinstance(error, asyncio.TimeoutError):
        return TransientError(
            message=f"Request timeout: {error}",
            url=url,
            status=None
        )

    # Ошибки сетевого соединения (DNS, connection refused, reset и т.д.)
    if isinstance(error, aiohttp.ClientConnectionError):
        return NetworkError(
            message=f"Connection error: {error}",
            url=url,
            status=None
        )

    # Остальные ошибки: некорректный URL, декодирование и т.д.
    return PermanentError(
        message=f"Unexpected error: {type(error).__name__}: {error}",
        url=url,
        status=None
    )
