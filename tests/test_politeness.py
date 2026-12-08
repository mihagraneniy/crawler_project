"""Тесты вежливости AsyncCrawler (день 4): robots.txt, частота запросов, Crawl-delay, повторы, метрики.

Локальный сайт:
    /robots.txt        Disallow: /private для всех; StrictBot запрещено всё
    /                  → /public, /private/secret
    /public, /private/secret — страницы без ссылок
    /flaky             статусы из site.statuses по очереди (последний повторяется)
    /slow              отвечает через 0.3 с
"""

import asyncio
import logging
import socket
import time

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web

from async_crawler import ROBOTS_BLOCKED, AsyncCrawler, _parse_retry_after

TIMEOUT = 15
EPS = 0.03  # грубый таймер Windows

ROBOTS = """
User-agent: *
Disallow: /private

User-agent: StrictBot
Disallow: /
"""

LINKS = {"/": ["/public", "/private/secret"]}


class Site:
    def __init__(self, port: int) -> None:
        self.base = f"http://127.0.0.1:{port}"
        self.robots = ROBOTS
        self.robots_status = 200
        self.statuses: dict[str, list[int]] = {}  # путь → статусы ответов по очереди
        self.headers: dict[str, dict[str, str]] = {}  # путь → заголовки ответа с ошибкой
        self.hits: dict[str, int] = {}
        self.user_agents: list[str | None] = []

    def url(self, path: str) -> str:
        return self.base + path

    def urls(self, *paths: str) -> set[str]:
        return {self.url(p) for p in paths}


@pytest_asyncio.fixture
async def site(unused_tcp_port):
    s = Site(unused_tcp_port)

    async def handler(request):
        path = request.path
        s.hits[path] = s.hits.get(path, 0) + 1
        s.user_agents.append(request.headers.get("User-Agent"))

        if path == "/robots.txt":
            return web.Response(status=s.robots_status, text=s.robots)
        if path in s.statuses:
            queue = s.statuses[path]
            status = queue.pop(0) if len(queue) > 1 else queue[0]
            if status != 200:
                return web.Response(status=status, text="error", headers=s.headers.get(path, {}))
        if path == "/slow":
            await asyncio.sleep(0.3)

        links = "".join(f'<a href="{href}">link</a>' for href in LINKS.get(path, []))
        return web.Response(text=f"<html><body>{links}</body></html>", content_type="text/html")

    app = web.Application()
    app.router.add_get("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    yield s
    await runner.cleanup()


@pytest_asyncio.fixture
async def make_crawler():
    """Фабрика краулеров: все созданные закрываются после теста."""
    created: list[AsyncCrawler] = []

    def make(**kwargs) -> AsyncCrawler:
        kwargs.setdefault("max_concurrent", 3)
        crawler = AsyncCrawler(**kwargs)
        created.append(crawler)
        return crawler

    yield make
    for crawler in created:
        await crawler.close()
    await asyncio.sleep(0.01)


async def crawl(crawler: AsyncCrawler, site: Site, **kwargs) -> dict[str, dict]:
    kwargs.setdefault("same_domain_only", True)
    return await asyncio.wait_for(crawler.crawl([site.url("/")], **kwargs), TIMEOUT)


async def timed(coro) -> float:
    start = time.monotonic()
    await coro
    return time.monotonic() - start


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------- параметры ----------


def test_defaults_keep_old_behaviour():
    """Без новых параметров краулер ведёт себя как в днях 1–3: без пауз, robots.txt и повторов."""
    crawler = AsyncCrawler()

    assert crawler.respect_robots is False
    assert crawler.max_retries == 0
    assert crawler.rate_limiter.interval == 0.0
    assert crawler.user_agent == "*"


def test_example_from_task():
    crawler = AsyncCrawler(
        max_concurrent=5, requests_per_second=2.0, respect_robots=True, min_delay=0.5, user_agent="MyBot/1.0"
    )

    assert crawler.rate_limiter.interval == pytest.approx(0.5)
    assert crawler.headers["User-Agent"] == "MyBot/1.0"
    assert crawler.user_agent == "MyBot/1.0"


def test_rps_and_min_delay_strictest_wins():
    assert AsyncCrawler(requests_per_second=2.0, min_delay=1.0).rate_limiter.interval == pytest.approx(1.0)
    assert AsyncCrawler(requests_per_second=2.0, min_delay=0.1).rate_limiter.interval == pytest.approx(0.5)


def test_user_agent_taken_from_headers():
    assert AsyncCrawler(headers={"User-Agent": "HeaderBot"}).user_agent == "HeaderBot"


def test_user_agent_param_overrides_header():
    crawler = AsyncCrawler(headers={"User-Agent": "HeaderBot"}, user_agent="ParamBot")
    assert crawler.headers["User-Agent"] == crawler.user_agent == "ParamBot"


@pytest.mark.parametrize(
    ("kwargs", "name"),
    [
        ({"requests_per_second": 0}, "requests_per_second"),
        ({"requests_per_second": -1}, "requests_per_second"),
        ({"max_retries": -1}, "max_retries"),
        ({"retry_base_delay": -1}, "retry_base_delay"),
        ({"retry_max_delay": -1}, "retry_max_delay"),
        ({"min_delay": -1}, "min_delay"),
        ({"jitter": -1}, "jitter"),
    ],
)
def test_invalid_politeness_args(kwargs, name):
    with pytest.raises(ValueError, match=name):
        AsyncCrawler(**kwargs)


# ---------- robots.txt ----------


async def test_robots_ignored_when_disabled(make_crawler, site):
    result = await crawl(make_crawler(), site)

    assert "/robots.txt" not in site.hits
    assert set(result) == site.urls("/", "/public", "/private/secret")


async def test_robots_blocks_disallowed_url(make_crawler, site):
    crawler = make_crawler(respect_robots=True)
    result = await crawl(crawler, site)

    assert set(result) == site.urls("/", "/public")
    assert crawler.blocked_urls == site.urls("/private/secret")
    assert "/private/secret" not in site.hits  # запроса не было
    assert crawler.failed_urls == {}  # запрет — не ошибка
    assert crawler.visited_urls == site.urls("/", "/public", "/private/secret")
    assert crawler.crawl_stats["blocked_by_robots"] == 1


async def test_robots_downloaded_once_per_host(make_crawler, site):
    await crawl(make_crawler(respect_robots=True), site)

    assert site.hits["/robots.txt"] == 1


async def test_blocked_url_logged(make_crawler, site, caplog):
    caplog.set_level(logging.INFO, logger="async_crawler")
    await crawl(make_crawler(respect_robots=True), site)

    blocked = [r.getMessage() for r in caplog.records if "Запрещено robots.txt" in r.getMessage()]
    assert blocked == [f"Запрещено robots.txt: {site.url('/private/secret')}"]


async def test_fetch_blocked_result(make_crawler, site):
    crawler = make_crawler(respect_robots=True)
    result = await crawler.fetch(site.url("/private/secret"))

    assert result.blocked is True
    assert result.error == ROBOTS_BLOCKED
    assert result.status is None
    assert result.attempts == 0
    assert crawler.metrics.blocked_by_robots == 1


async def test_user_agent_sent_and_used_for_robots_group(make_crawler, site):
    """StrictBot/2.0 → группа StrictBot (имя до "/", без учёта регистра): запрещено всё, даже старт."""
    crawler = make_crawler(respect_robots=True, user_agent="StrictBot/2.0")
    result = await crawl(crawler, site)

    assert result == {}
    assert crawler.blocked_urls == site.urls("/")
    assert site.user_agents == ["StrictBot/2.0"]  # только запрос robots.txt, и с нашим User-Agent


async def test_robots_server_error_allows_crawl(make_crawler, site):
    site.robots_status = 500
    crawler = make_crawler(respect_robots=True)
    result = await crawl(crawler, site)

    assert set(result) == site.urls("/", "/public", "/private/secret")
    assert crawler.blocked_urls == set()


async def test_crawl_delay_passed_to_limiter(make_crawler, site):
    site.robots = "User-agent: *\nCrawl-delay: 1\n"
    crawler = make_crawler(respect_robots=True)
    elapsed = await timed(crawler.fetch_all([site.url("/public"), site.url("/")]))

    assert crawler.rate_limiter.interval_for("127.0.0.1") == 1.0
    assert elapsed >= 1.0 - EPS


async def test_own_interval_kept_when_crawl_delay_smaller(make_crawler, site):
    site.robots = "User-agent: *\nCrawl-delay: 1\n"
    crawler = make_crawler(respect_robots=True, min_delay=2.0)
    await crawler.fetch(site.url("/public"))

    assert crawler.rate_limiter.interval_for("127.0.0.1") == 2.0


# ---------- частота запросов ----------


async def test_requests_per_second_limits_fetch(make_crawler, site):
    crawler = make_crawler(requests_per_second=10)
    elapsed = await timed(crawler.fetch_all([site.url("/public")] * 4))

    assert elapsed >= 3 * 0.1 - EPS


async def test_min_delay_limits_crawl(make_crawler, site):
    """3 страницы обхода с min_delay=0.2 — не быстрее 0.4 с, хотя воркеров три."""
    crawler = make_crawler(min_delay=0.2)
    elapsed = await timed(crawl(crawler, site))

    assert len(crawler.processed_urls) == 3
    assert elapsed >= 2 * 0.2 - EPS


async def test_no_limit_by_default(make_crawler, site):
    crawler = make_crawler()
    elapsed = await timed(crawler.fetch_all([site.url("/public")] * 4))

    assert elapsed < 0.3


# ---------- повторы ----------


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
async def test_temporary_errors_retried(make_crawler, site, status):
    site.statuses["/flaky"] = [status, status, 200]
    crawler = make_crawler(max_retries=3, retry_base_delay=0.01)
    result = await crawler.fetch(site.url("/flaky"))

    assert result.ok
    assert result.attempts == 3
    assert site.hits["/flaky"] == 3
    assert crawler.metrics.retries == 2


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410])
async def test_client_errors_not_retried(make_crawler, site, status):
    site.statuses["/flaky"] = [status, 200]
    crawler = make_crawler(max_retries=3, retry_base_delay=0.01)
    result = await crawler.fetch(site.url("/flaky"))

    assert result.error == f"HTTP {status}"
    assert result.attempts == 1
    assert site.hits["/flaky"] == 1
    assert crawler.metrics.retries == 0


async def test_retries_exhausted(make_crawler, site):
    site.statuses["/flaky"] = [500]
    crawler = make_crawler(max_retries=2, retry_base_delay=0.01)
    result = await crawler.fetch(site.url("/flaky"))

    assert result.error == "HTTP 500"
    assert result.attempts == 3
    assert site.hits["/flaky"] == 3


async def test_no_retries_by_default(make_crawler, site):
    site.statuses["/flaky"] = [500, 200]
    result = await make_crawler().fetch(site.url("/flaky"))

    assert result.error == "HTTP 500"
    assert site.hits["/flaky"] == 1


async def test_timeout_retried(make_crawler, site):
    crawler = make_crawler(max_retries=2, retry_base_delay=0.01)
    crawler.timeout = aiohttp.ClientTimeout(total=0.05)
    result = await crawler.fetch(site.url("/slow"))

    assert result.error == "Timeout"
    assert result.attempts == 3


async def test_connection_error_retried(make_crawler):
    crawler = make_crawler(max_retries=2, retry_base_delay=0.01)
    result = await crawler.fetch(f"http://127.0.0.1:{closed_port()}/")

    assert result.error.startswith("ClientConnectorError")
    assert result.attempts == 3


async def test_invalid_url_not_retried(make_crawler):
    crawler = make_crawler(max_retries=2, retry_base_delay=0.01)
    result = await crawler.fetch("not a url")

    assert not result.ok
    assert result.attempts == 1


async def test_backoff_delays_used(make_crawler, site, monkeypatch):
    """С дня 5 паузы считает RetryStrategy: перед повтором N — get_delay(N-1, ошибка)."""
    crawler = make_crawler(max_retries=2, retry_base_delay=0.5, retry_max_delay=8)
    real_get_delay = crawler.retry_strategy.get_delay
    calls = []

    def spy(attempt, error=None):
        calls.append((attempt, real_get_delay(attempt, error)))
        return 0.0

    monkeypatch.setattr(crawler.retry_strategy, "get_delay", spy)
    site.statuses["/flaky"] = [503]
    await crawler.fetch(site.url("/flaky"))

    assert calls == [(0, 0.5), (1, 1.0)]  # base 0.5, удвоение, max 8


async def test_backoff_pause_is_real(make_crawler, site):
    site.statuses["/flaky"] = [500, 500, 200]
    crawler = make_crawler(max_retries=2, retry_base_delay=0.1)

    assert await timed(crawler.fetch(site.url("/flaky"))) >= 0.1 + 0.2 - EPS


async def test_retry_after_respected(make_crawler, site):
    site.statuses["/flaky"] = [429, 200]
    site.headers["/flaky"] = {"Retry-After": "1"}
    crawler = make_crawler(max_retries=1, retry_base_delay=0.01)
    elapsed = await timed(crawler.fetch(site.url("/flaky")))

    assert elapsed >= 1.0 - EPS


async def test_retry_after_capped_by_max_delay(make_crawler, site):
    site.statuses["/flaky"] = [429, 200]
    site.headers["/flaky"] = {"Retry-After": "100"}
    crawler = make_crawler(max_retries=1, retry_base_delay=0.01, retry_max_delay=0.05)
    result = await asyncio.wait_for(crawler.fetch(site.url("/flaky")), 2)

    assert result.ok


async def test_retry_inside_crawl(make_crawler, site):
    site.statuses["/"] = [503, 200]
    crawler = make_crawler(max_retries=1, retry_base_delay=0.01)
    result = await crawl(crawler, site)

    assert site.url("/") in result
    assert crawler.crawl_stats["retries"] == 1


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Retry-After": "120"}, 120.0),
        ({"Retry-After": "0"}, 0.0),
        ({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, None),
        ({"Retry-After": "-5"}, None),
        ({}, None),
        (None, None),
    ],
)
def test_parse_retry_after(headers, expected):
    assert _parse_retry_after(headers) == expected


# ---------- мониторинг ----------


async def test_crawl_stats_monitoring(make_crawler, site):
    crawler = make_crawler(respect_robots=True, requests_per_second=2)  # интервал 0.5 с
    await crawl(crawler, site)
    stats = crawler.crawl_stats

    assert stats["requests"] == 2  # / и /public; robots.txt и запрещённая страница не считаются
    assert stats["retries"] == 0
    assert stats["blocked_by_robots"] == 1
    assert stats["requests_per_second"] > 0
    assert stats["avg_wait"] > 0.1  # второй запрос ждал лимитер почти 0.5 с, в среднем на запрос ≈ 0.25
    assert stats["avg_response_time"] > 0


async def test_metrics_reset_between_crawls(make_crawler, site):
    crawler = make_crawler(respect_robots=True)
    await crawl(crawler, site)
    crawler.max_depth = 0
    await crawl(crawler, site)

    assert crawler.crawl_stats["requests"] == 1
    assert crawler.crawl_stats["blocked_by_robots"] == 0
    assert crawler.blocked_urls == set()


async def test_url_without_host_skips_robots(make_crawler):
    """URL без хоста не ломает проверку robots.txt: обычная загрузка возвращает понятную ошибку."""
    crawler = make_crawler(respect_robots=True)
    result = await crawler.fetch("not a url")

    assert result.blocked is False
    assert not result.ok
    assert result.attempts == 1
    assert crawler.robots._tasks == {}  # robots.txt не загружался
