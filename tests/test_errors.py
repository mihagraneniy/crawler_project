"""Тесты иерархии ошибок краулера и классификации (errors.py)."""

import asyncio

import aiohttp
import pytest
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

from errors import (
    TRANSIENT_STATUSES,
    CrawlerError,
    NetworkError,
    ParseError,
    PermanentError,
    TransientError,
    classify_exception,
    classify_status,
)

URL_ = "https://site.ru/page"
SUBCLASSES = [TransientError, PermanentError, NetworkError, ParseError]


def response_error(status: int, url: str | None = URL_) -> aiohttp.ClientResponseError:
    """ClientResponseError, как его бросает raise_for_status(); url=None — без request_info."""
    request_info = None
    if url is not None:
        request_info = aiohttp.RequestInfo(URL(url), "GET", CIMultiDictProxy(CIMultiDict()), URL(url))
    return aiohttp.ClientResponseError(request_info, (), status=status, message="error")


# ---------- иерархия ----------


@pytest.mark.parametrize("cls", SUBCLASSES)
def test_subclasses_are_crawler_errors(cls):
    assert issubclass(cls, CrawlerError)
    assert issubclass(cls, Exception)


@pytest.mark.parametrize("cls", SUBCLASSES)
def test_can_raise_and_catch_as_base(cls):
    with pytest.raises(CrawlerError):
        raise cls("boom", url=URL_, status=503)


def test_types_do_not_overlap():
    """retry_on работает через isinstance: NetworkError не должна считаться TransientError и наоборот."""
    assert not issubclass(NetworkError, TransientError)
    assert not issubclass(TransientError, NetworkError)
    assert not issubclass(PermanentError, TransientError)


def test_error_keeps_message_url_status():
    error = TransientError("HTTP 503", url=URL_, status=503)

    assert str(error) == "HTTP 503"
    assert error.url == URL_
    assert error.status == 503


def test_url_and_status_optional():
    error = ParseError("не удалось разобрать")

    assert str(error) == "не удалось разобрать"
    assert error.url is None
    assert error.status is None


def test_positional_args():
    error = PermanentError("HTTP 404", URL_, 404)
    assert (error.url, error.status) == (URL_, 404)


# ---------- classify_status ----------


@pytest.mark.parametrize("status", [408, 425, 429, 500, 502, 503, 504])
def test_transient_statuses(status):
    error = classify_status(status, URL_)

    assert type(error) is TransientError
    assert error.status == status
    assert error.url == URL_
    assert str(error) == f"HTTP {status}"


@pytest.mark.parametrize("status", [400, 401, 403, 404, 405, 410, 418, 451, 501, 505])
def test_permanent_statuses(status):
    error = classify_status(status, URL_)

    assert type(error) is PermanentError
    assert error.status == status


def test_classify_status_url_optional():
    assert classify_status(503).url is None


def test_required_statuses_are_transient():
    """По заданию: 429 и 503 повторяем, 500 — тоже (ограниченно, это решит стратегия)."""
    assert {429, 500, 503} <= TRANSIENT_STATUSES
    assert not {401, 403, 404} & TRANSIENT_STATUSES


# ---------- classify_exception ----------


@pytest.mark.parametrize(("status", "expected"), [(503, TransientError), (429, TransientError), (404, PermanentError)])
def test_response_error_classified_by_status(status, expected):
    error = classify_exception(response_error(status), URL_)

    assert type(error) is expected
    assert error.status == status


def test_response_error_url_taken_from_request():
    error = classify_exception(response_error(404, url="https://site.ru/from-request"))
    assert error.url == "https://site.ru/from-request"


def test_explicit_url_wins_over_request():
    error = classify_exception(response_error(404, url="https://site.ru/from-request"), URL_)
    assert error.url == URL_


def test_response_error_without_request_info():
    """ClientResponseError без request_info (например, созданный вручную) не должен ронять классификацию."""
    error = classify_exception(response_error(503, url=None))

    assert type(error) is TransientError
    assert error.url is None


@pytest.mark.parametrize(
    "exc",
    [
        pytest.param(asyncio.TimeoutError(), id="asyncio-timeout"),
        pytest.param(TimeoutError(), id="builtin-timeout"),
        pytest.param(aiohttp.ServerTimeoutError("read timeout"), id="aiohttp-server-timeout"),
    ],
)
def test_timeouts_are_transient(exc):
    error = classify_exception(exc, URL_)

    assert type(error) is TransientError
    assert error.url == URL_
    assert error.status is None


def test_server_timeout_is_not_network_error():
    """ServerTimeoutError — подкласс и ClientConnectionError, и TimeoutError: проверка таймаута должна идти первой."""
    assert isinstance(aiohttp.ServerTimeoutError(), aiohttp.ClientConnectionError)
    assert type(classify_exception(aiohttp.ServerTimeoutError(), URL_)) is TransientError


@pytest.mark.parametrize(
    "exc",
    [
        pytest.param(aiohttp.ClientConnectionError("refused"), id="connection"),
        pytest.param(aiohttp.ServerDisconnectedError(), id="server-disconnected"),
        pytest.param(aiohttp.ClientOSError(111, "Connection refused"), id="os-error"),
    ],
)
def test_connection_errors_are_network(exc):
    error = classify_exception(exc, URL_)

    assert type(error) is NetworkError
    assert error.url == URL_
    assert error.status is None


@pytest.mark.parametrize(
    "exc",
    [
        pytest.param(aiohttp.InvalidURL("not a url"), id="invalid-url"),
        pytest.param(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"), id="decode"),
        pytest.param(RuntimeError("что-то странное"), id="other"),
    ],
)
def test_other_errors_are_permanent(exc):
    error = classify_exception(exc, URL_)

    assert isinstance(error, (PermanentError, ParseError))  # для декодирования допустимы оба варианта
    assert type(exc).__name__ in str(error)


@pytest.mark.parametrize("cls", SUBCLASSES)
def test_already_classified_returned_as_is(cls):
    original = cls("уже наша", url=URL_)
    assert classify_exception(original, "https://other.ru/") is original
