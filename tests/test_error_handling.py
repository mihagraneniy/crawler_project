"""Интеграционные тесты дня 5: классификация ошибок в AsyncCrawler, RetryStrategy, таймауты,
сохранение ошибок, статистика, circuit breaker.

Локальный сайт: любой путь отвечает 200 с HTML (ссылки — из site.links), кроме настроенных:
    site.statuses[path] = [503, 503, 200]  — статусы по очереди (последний повторяется)
    site.headers[path]  = {"Retry-After": "7"} — заголовки ответа с ошибкой
    site.delays[path]   = 0.3              — задержка ответа, с
    /bad-encoding                           — тело не декодируется как UTF-8
"""

import asyncio
import logging
import socket

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web

from async_crawler import RATE_LIMIT_DELAY_FACTOR, SERVER_ERROR_MAX_RETRIES, AsyncCrawler
from circuit_breaker import CircuitBreaker
from errors import NetworkError, PermanentError, TransientError
from retry_strategy import RetryStrategy

TIMEOUT = 15
URL_HOST = "127.0.0.1"


class Site:
    def __init__(self, port: int) -> None:
        self.base = f"http://{URL_HOST}:{port}"
        self.statuses: dict[str, list[int]] = {}
        self.headers: dict[str, dict[str, str]] = {}
        self.delays: dict[str, float] = {}
        self.links: dict[str, list[str]] = {}
        self.hits: dict[str, int] = {}

    def url(self, path: str) -> str:
        return self.base + path


@pytest_asyncio.fixture
async def site(unused_tcp_port):
    s = Site(unused_tcp_port)

    async def handler(request):
        path = request.path
        s.hits[path] = s.hits.get(path, 0) + 1
        if path in s.delays:
            await asyncio.sleep(s.delays[path])
        if path == "/bad-encoding":
            return web.Response(body=b"\xff\xfe\xfa", content_type="text/html", charset="utf-8")
        if path in s.statuses:
            queue = s.statuses[path]
            status = queue.pop(0) if len(queue) > 1 else queue[0]
            if status != 200:
                return web.Response(status=status, text="error", headers=s.headers.get(path, {}))
        links = "".join(f'<a href="{href}">link</a>' for href in s.links.get(path, []))
        return web.Response(text=f"<html><body>page {path}{links}</body></html>", content_type="text/html")

    app = web.Application()
    app.router.add_get("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, URL_HOST, unused_tcp_port).start()
    yield s
    await runner.cleanup()


@pytest_asyncio.fixture
async def make_crawler():
    created: list[AsyncCrawler] = []

    def make(**kwargs) -> AsyncCrawler:
        kwargs.setdefault("max_concurrent", 3)
        kwargs.setdefault("retry_base_delay", 0.01)
        crawler = AsyncCrawler(**kwargs)
        created.append(crawler)
        return crawler

    yield make
    for crawler in created:
        await crawler.close()
    await asyncio.sleep(0.01)


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------- параметры и стратегия по умолчанию ----------


def test_defaults():
    crawler = AsyncCrawler()

    assert isinstance(crawler.retry_strategy, RetryStrategy)
    assert crawler.retry_strategy.max_retries == 0  # как в днях 1–4: без повторов
    assert crawler.circuit_breaker is None
    assert crawler.timeout_factor == 1.5


def test_default_strategy_policies():
    """429 — пауза ×RATE_LIMIT_DELAY_FACTOR, 500 — не больше SERVER_ERROR_MAX_RETRIES повторов."""
    strategy = AsyncCrawler(max_retries=5, retry_base_delay=1.0).retry_strategy

    assert strategy.get_delay(0, TransientError("HTTP 429", status=429)) == pytest.approx(RATE_LIMIT_DELAY_FACTOR)
    assert strategy.get_delay(0, TransientError("HTTP 503", status=503)) == pytest.approx(1.0)
    assert strategy.policy_for(TransientError("HTTP 500", status=500)).max_retries == SERVER_ERROR_MAX_RETRIES
    assert strategy.policy_for(TransientError("HTTP 503", status=503)).max_retries == 5


def test_custom_strategy_used():
    strategy = RetryStrategy(max_retries=7)
    crawler = AsyncCrawler(retry_strategy=strategy)

    assert crawler.retry_strategy is strategy
    assert crawler.max_retries == 7


def test_timeout_params():
    timeout = AsyncCrawler(connect_timeout=1, read_timeout=2, total_timeout=3).timeout
    assert (timeout.connect, timeout.sock_read, timeout.total) == (1, 2, 3)


def test_timeout_defaults():
    timeout = AsyncCrawler().timeout
    assert (timeout.connect, timeout.sock_read, timeout.total) == (10, 15, 30)


@pytest.mark.parametrize(
    ("kwargs", "name"),
    [
        ({"connect_timeout": 0}, "connect_timeout"),
        ({"read_timeout": -1}, "read_timeout"),
        ({"total_timeout": 0}, "total_timeout"),
        ({"timeout_factor": 0.5}, "timeout_factor"),
    ],
)
def test_invalid_timeouts(kwargs, name):
    with pytest.raises(ValueError, match=name):
        AsyncCrawler(**kwargs)


# ---------- классификация в FetchResult ----------


@pytest.mark.parametrize(
    ("status", "error_type", "retryable"),
    [
        (503, "TransientError", True),
        (429, "TransientError", True),
        (500, "TransientError", True),
        (404, "PermanentError", False),
        (403, "PermanentError", False),
        (401, "PermanentError", False),
    ],
)
async def test_http_errors_classified(make_crawler, site, status, error_type, retryable):
    site.statuses["/x"] = [status]
    result = await make_crawler().fetch(site.url("/x"))

    assert result.error == f"HTTP {status}"
    assert result.error_type == error_type
    assert result.retryable is retryable
    assert result.status == status


async def test_connection_error_is_network(make_crawler):
    result = await make_crawler().fetch(f"http://127.0.0.1:{closed_port()}/")

    assert result.error_type == "NetworkError"
    assert result.error.startswith("ClientConnectorError")
    assert result.retryable is True


async def test_timeout_is_transient(make_crawler, site):
    site.delays["/slow"] = 0.3
    crawler = make_crawler(total_timeout=0.05)
    result = await crawler.fetch(site.url("/slow"))

    assert result.error == "Timeout"
    assert result.error_type == "TransientError"


async def test_invalid_url_is_permanent(make_crawler):
    result = await make_crawler(max_retries=3).fetch("not a url")

    assert result.error_type == "PermanentError"
    assert result.attempts == 1


async def test_bad_encoding_is_permanent(make_crawler, site):
    result = await make_crawler(max_retries=3).fetch(site.url("/bad-encoding"))

    assert result.error.startswith("UnicodeDecodeError")
    assert result.error_type == "PermanentError"
    assert site.hits["/bad-encoding"] == 1


async def test_success_has_no_error_type(make_crawler, site):
    result = await make_crawler().fetch(site.url("/ok"))

    assert result.ok
    assert result.error_type is None
    assert result.attempts == 1


# ---------- повторы по статусам ----------


async def test_503_retried_until_success(make_crawler, site):
    site.statuses["/x"] = [503, 503, 503, 200]
    result = await make_crawler(max_retries=3).fetch(site.url("/x"))

    assert result.ok
    assert result.attempts == 4


@pytest.mark.parametrize("status", [404, 403])
async def test_permanent_not_retried(make_crawler, site, status):
    site.statuses["/x"] = [status, 200]
    result = await make_crawler(max_retries=3).fetch(site.url("/x"))

    assert not result.ok
    assert site.hits["/x"] == 1


async def test_500_retried_limited_times(make_crawler, site):
    site.statuses["/x"] = [500]
    result = await make_crawler(max_retries=5).fetch(site.url("/x"))

    assert result.attempts == SERVER_ERROR_MAX_RETRIES + 1
    assert site.hits["/x"] == SERVER_ERROR_MAX_RETRIES + 1


async def test_custom_strategy_without_retry_types(make_crawler, site):
    """retry_on=[] — стратегия ничего не повторяет, даже 503."""
    site.statuses["/x"] = [503, 200]
    crawler = make_crawler(retry_strategy=RetryStrategy(max_retries=3, retry_on=[], base_delay=0.01))
    result = await crawler.fetch(site.url("/x"))

    assert result.error_type == "TransientError"
    assert result.retryable is False
    assert site.hits["/x"] == 1


async def test_retry_after_saved_in_result(make_crawler, site):
    site.statuses["/x"] = [429]
    site.headers["/x"] = {"Retry-After": "7"}
    result = await make_crawler().fetch(site.url("/x"))

    assert result.retry_after == 7.0


async def test_retries_logged(make_crawler, site, caplog):
    caplog.set_level(logging.INFO, logger="retry_strategy")
    site.statuses["/x"] = [503, 200]
    await make_crawler(max_retries=2).fetch(site.url("/x"))

    messages = [r.getMessage() for r in caplog.records if r.name == "retry_strategy"]
    assert any("TransientError" in m and site.url("/x") in m and "через" in m for m in messages)
    assert any("успех со 2-й попытки" in m or "успех с 2-й попытки" in m for m in messages)


# ---------- таймауты растут при повторах ----------


def test_timeout_for_attempts():
    crawler = AsyncCrawler(connect_timeout=1, read_timeout=2, total_timeout=4, timeout_factor=2)

    assert crawler._timeout_for(0) is crawler.timeout
    second = crawler._timeout_for(1)
    third = crawler._timeout_for(2)
    assert (second.connect, second.sock_read, second.total) == (2, 4, 8)
    assert (third.connect, third.sock_read, third.total) == (4, 8, 16)


def test_timeout_factor_one_keeps_timeout():
    crawler = AsyncCrawler(timeout_factor=1)
    assert crawler._timeout_for(3) is crawler.timeout


async def test_growing_timeout_lets_slow_page_load(make_crawler, site):
    """Ответ через 0.3 с: первая попытка с таймаутом 0.2 падает, повтор с 0.4 успевает."""
    site.delays["/slow"] = 0.3
    crawler = make_crawler(max_retries=1, total_timeout=0.2, timeout_factor=2)
    result = await crawler.fetch(site.url("/slow"))

    assert result.ok
    assert result.attempts == 2


async def test_without_growth_slow_page_fails(make_crawler, site):
    site.delays["/slow"] = 0.3
    crawler = make_crawler(max_retries=1, total_timeout=0.2, timeout_factor=1)
    result = await crawler.fetch(site.url("/slow"))

    assert result.error == "Timeout"
    assert result.attempts == 2


# ---------- fetch_or_raise и пример из задания ----------


async def test_execute_with_retry_on_fetch_or_raise(make_crawler, site):
    site.statuses["/x"] = [503, 503, 200]
    crawler = make_crawler()
    strategy = RetryStrategy(
        max_retries=3, backoff_factor=2.0, retry_on=[TransientError, NetworkError], base_delay=0.01
    )

    page = await strategy.execute_with_retry(crawler.fetch_or_raise, site.url("/x"))

    assert "page /x" in page
    assert site.hits["/x"] == 3


async def test_execute_with_retry_on_fetch_url_never_retries(make_crawler, site):
    """fetch_url «проглатывает» ошибку и возвращает "" — для стратегии это успех, повтора нет."""
    site.statuses["/x"] = [503, 200]
    crawler = make_crawler()
    strategy = RetryStrategy(base_delay=0.01)

    assert await strategy.execute_with_retry(crawler.fetch_url, site.url("/x")) == ""
    assert site.hits["/x"] == 1


async def test_fetch_or_raise_errors(make_crawler, site):
    site.statuses["/missing"] = [404]
    site.statuses["/busy"] = [429]
    site.headers["/busy"] = {"Retry-After": "3"}
    crawler = make_crawler()

    with pytest.raises(PermanentError) as caught:
        await crawler.fetch_or_raise(site.url("/missing"))
    assert caught.value.status == 404
    assert caught.value.url == site.url("/missing")
    assert isinstance(caught.value.__cause__, aiohttp.ClientResponseError)

    with pytest.raises(TransientError) as caught:
        await crawler.fetch_or_raise(site.url("/busy"))
    assert caught.value.retry_after == 3.0


async def test_fetch_or_raise_network(make_crawler):
    with pytest.raises(NetworkError):
        await make_crawler().fetch_or_raise(f"http://127.0.0.1:{closed_port()}/")


# ---------- сохранение ошибок и статистика ----------


async def test_error_details_saved(make_crawler, site):
    site.statuses["/x"] = [503]
    crawler = make_crawler(max_retries=1)
    await crawler.fetch(site.url("/x"))

    details = crawler.error_details[site.url("/x")]
    assert details["type"] == "TransientError"
    assert details["error"] == "HTTP 503"
    assert details["status"] == 503
    assert details["attempts"] == 2
    assert details["elapsed"] > 0


async def test_success_not_in_error_details(make_crawler, site):
    crawler = make_crawler()
    await crawler.fetch(site.url("/ok"))
    assert crawler.error_details == {}


async def crawl_mixed_site(crawler: AsyncCrawler, site: Site) -> dict:
    """/ → /ok, /missing (404), /flaky (503 один раз), /forbidden (403)."""
    site.links["/"] = ["/ok", "/missing", "/flaky", "/forbidden"]
    site.statuses["/missing"] = [404]
    site.statuses["/forbidden"] = [403]
    site.statuses["/flaky"] = [503, 200]
    return await asyncio.wait_for(crawler.crawl([site.url("/")], same_domain_only=True), TIMEOUT)


async def test_crawl_error_stats(make_crawler, site):
    crawler = make_crawler(max_retries=2)
    pages = await crawl_mixed_site(crawler, site)
    errors = crawler.crawl_stats["errors"]

    assert set(pages) == {site.url("/"), site.url("/ok"), site.url("/flaky")}
    assert errors["errors_by_type"] == {"TransientError": 1, "PermanentError": 2}
    assert errors["successful_retries"] == 1
    assert errors["retries"] == 1
    assert errors["avg_retry_time"] > 0
    assert errors["permanent_errors"] == {site.url("/missing"): "HTTP 404", site.url("/forbidden"): "HTTP 403"}
    assert set(crawler.failed_urls) == {site.url("/missing"), site.url("/forbidden")}
    assert crawler.error_details[site.url("/missing")]["type"] == "PermanentError"


async def test_stats_reset_between_crawls(make_crawler, site):
    crawler = make_crawler(max_retries=2)
    await crawl_mixed_site(crawler, site)
    crawler.max_depth = 0
    await asyncio.wait_for(crawler.crawl([site.url("/ok")]), TIMEOUT)

    assert crawler.crawl_stats["errors"]["errors_by_type"] == {}
    assert crawler.error_details == {}


async def test_parse_error_counted(make_crawler, site, monkeypatch):
    crawler = make_crawler()

    async def broken_parse(html, url):
        raise RuntimeError("boom")

    monkeypatch.setattr(crawler.parser, "parse_html", broken_parse)
    await asyncio.wait_for(crawler.crawl([site.url("/")]), TIMEOUT)

    assert crawler.failed_urls == {site.url("/"): "RuntimeError: boom"}
    assert crawler.crawl_stats["errors"]["errors_by_type"] == {"ParseError": 1}
    assert crawler.error_details[site.url("/")]["type"] == "ParseError"


# ---------- circuit breaker ----------


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_breaker_blocks_domain_after_failures(make_crawler, site):
    site.statuses["/down"] = [503]
    crawler = make_crawler(circuit_breaker=CircuitBreaker(failure_threshold=2, recovery_timeout=60))
    await crawler.fetch(site.url("/down"))
    await crawler.fetch(site.url("/down"))

    result = await crawler.fetch(site.url("/ok"))

    assert result.error_type == "CircuitOpenError"
    assert result.attempts == 0
    assert "/ok" not in site.hits  # запрос не отправлялся
    assert crawler.error_stats["circuit_breaker_trips"] == 1
    assert crawler.error_stats["open_domains"] == [URL_HOST]
    assert crawler.error_stats["errors_by_type"]["CircuitOpenError"] == 1


async def test_breaker_ignores_permanent_errors(make_crawler, site):
    """404 — ответ живого сервера, домен не блокируется."""
    site.statuses["/missing"] = [404]
    crawler = make_crawler(circuit_breaker=CircuitBreaker(failure_threshold=2, recovery_timeout=60))
    for _ in range(3):
        await crawler.fetch(site.url("/missing"))

    assert (await crawler.fetch(site.url("/ok"))).ok


async def test_breaker_recovers(make_crawler, site):
    clock = Clock()
    site.statuses["/down"] = [503]
    crawler = make_crawler(circuit_breaker=CircuitBreaker(failure_threshold=1, recovery_timeout=10, clock=clock))
    await crawler.fetch(site.url("/down"))
    assert (await crawler.fetch(site.url("/ok"))).error_type == "CircuitOpenError"

    clock.now += 10
    assert (await crawler.fetch(site.url("/ok"))).ok
    assert crawler.error_stats["open_domains"] == []


async def test_breaker_off_by_default(make_crawler, site):
    site.statuses["/down"] = [503]
    crawler = make_crawler()
    for _ in range(10):
        await crawler.fetch(site.url("/down"))

    assert (await crawler.fetch(site.url("/ok"))).ok
    assert crawler.error_stats["circuit_breaker_trips"] == 0
