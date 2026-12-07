import asyncio

import aiohttp


class CrawlerError(Exception):
    """ БАЗОВЫЙ КЛАСС ошибки"""
    def __init__(self, message: str, url: str | None = None, status: int | None = None) -> None:
        super().__init__(message)
        self.url = url
        self.status = status

class TransientError(CrawlerError):
    """ Временные ошибки (таймауты, 503, 429) """

class PermanentError(CrawlerError):
    """ Постоянные ошибки (404, 403, 401)"""

class NetworkError(CrawlerError):
    """ Сетевые ошибки (connection refused, DNS)"""

class ParseError(CrawlerError):
    """ Ошибки парсинга"""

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
        return classify_status(
            status=error.status,
            url=url or str(error.request_info.real_url)
        )

    # Таймауты — временные ошибки
    if isinstance(error, (asyncio.TimeoutError, aiohttp.ServerTimeoutError)):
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