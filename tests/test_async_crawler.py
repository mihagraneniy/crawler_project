import asyncio
import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web

from async_crawler import AsyncCrawler


# ---------- Локальный тестовый HTTP-сервер ----------

@pytest_asyncio.fixture
async def base_url(unused_tcp_port):
    app = web.Application()

    async def success_handler(request):
        return web.Response(text="Hello, AsyncCrawler!")

    async def error_handler(request):
        return web.Response(status=404, text="Not found")

    async def slow_handler(request):
        await asyncio.sleep(0.3)
        return web.Response(text="Slow response")

    app.router.add_get("/success", success_handler)
    app.router.add_get("/error", error_handler)
    app.router.add_get("/slow", slow_handler)

    runner = web.AppRunner(app)
    await runner.setup()

    site = web.TCPSite(runner, "127.0.0.1", unused_tcp_port)
    await site.start()

    yield f"http://127.0.0.1:{unused_tcp_port}"

    await runner.cleanup()


# ---------- Фикстура краулера ----------

@pytest_asyncio.fixture
async def crawler():
    instance = AsyncCrawler(max_concurrent=3)

    yield instance

    await instance.close()


# ---------- Тесты ----------

def test_invalid_max_concurrent():
    """Проверяем, что нельзя создать краулер с лимитом меньше 1."""

    with pytest.raises(ValueError):
        AsyncCrawler(max_concurrent=0)


@pytest.mark.asyncio
async def test_fetch_url_success(crawler, base_url):
    """Проверяем успешную загрузку страницы."""

    result = await crawler.fetch_url(f"{base_url}/success")

    assert result == "Hello, AsyncCrawler!"


@pytest.mark.asyncio
async def test_fetch_url_http_error(crawler, base_url):
    """Проверяем обработку HTTP-ошибки 404."""

    result = await crawler.fetch_url(f"{base_url}/error")

    assert result == ""


@pytest.mark.asyncio
async def test_fetch_url_timeout(crawler, base_url):
    """Проверяем обработку таймаута."""

    # Устанавливаем маленький таймаут для теста.
    crawler.timeout = aiohttp.ClientTimeout(total=0.05)

    result = await crawler.fetch_url(f"{base_url}/slow")

    assert result == ""


@pytest.mark.asyncio
async def test_fetch_urls(crawler, base_url):
    """Проверяем загрузку нескольких URL."""

    urls = [
        f"{base_url}/success",
        f"{base_url}/error",
    ]

    results = await crawler.fetch_urls(urls)

    assert len(results) == 2
    assert results[urls[0]] == "Hello, AsyncCrawler!"
    assert results[urls[1]] == ""


@pytest.mark.asyncio
async def test_fetch_urls_respects_concurrency_limit(base_url):
    """Проверяем, что краулер не превышает лимит одновременных запросов."""

    crawler = AsyncCrawler(max_concurrent=2)

    active_requests = 0
    max_active_requests = 0

    async def handler(request):
        nonlocal active_requests, max_active_requests

        active_requests += 1
        max_active_requests = max(
            max_active_requests,
            active_requests
        )

        try:
            await asyncio.sleep(0.1)
            return web.Response(text="OK")
        finally:
            active_requests -= 1

    # Для этого теста создаём отдельный сервер с обработчиком,
    # который считает количество одновременных запросов.
    app = web.Application()
    app.router.add_get("/", handler)

    runner = web.AppRunner(app)
    await runner.setup()

    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()

    port = site._server.sockets[0].getsockname()[1]
    url = f"http://127.0.0.1:{port}/"

    try:
        urls = [url] * 5
        await crawler.fetch_urls(urls)

        assert max_active_requests <= 2
        assert max_active_requests >= 2
    finally:
        await crawler.close()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_close(crawler, base_url):
    """Проверяем закрытие HTTP-сессии."""

    await crawler.fetch_url(f"{base_url}/success")

    assert crawler.session is not None
    assert not crawler.session.closed

    await crawler.close()

    assert crawler.session.closed

# ---------- Дополнительные проверки (день 1–2) ----------

import socket
import time

from async_crawler import FetchResult


def _closed_port() -> int:
    """Порт, на котором точно никто не слушает"""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest_asyncio.fixture
async def rich_url(unused_tcp_port_factory):
    """Сервер с медленными страницами, битой кодировкой и HTML для парсинга."""
    app = web.Application()

    async def delay_handler(request):
        await asyncio.sleep(0.2)
        return web.Response(text="ok")

    async def bad_encoding_handler(request):
        return web.Response(body=b"\xff\xfe\xfa", content_type="text/html", charset="utf-8")

    async def page_handler(request):
        return web.Response(
            text='<html><head><title>Тест</title></head><body><a href="/a">A</a></body></html>',
            content_type="text/html",
        )

    app.router.add_get("/delay", delay_handler)
    app.router.add_get("/bad-encoding", bad_encoding_handler)
    app.router.add_get("/page", page_handler)

    runner = web.AppRunner(app)
    await runner.setup()
    port = unused_tcp_port_factory()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    yield f"http://127.0.0.1:{port}"
    await runner.cleanup()


@pytest.mark.asyncio
async def test_fetch_url_connection_refused(crawler):
    """Несуществующий адрес: сетевая ошибка обрабатывается, программа не падает."""
    result = await crawler.fetch_url(f"http://127.0.0.1:{_closed_port()}/")
    assert result == ""


@pytest.mark.asyncio
async def test_fetch_url_invalid_url(crawler):
    assert await crawler.fetch_url("not a url") == ""


@pytest.mark.asyncio
async def test_fetch_returns_details(crawler, base_url):
    ok = await crawler.fetch(f"{base_url}/success")
    assert isinstance(ok, FetchResult)
    assert ok.ok and ok.status == 200 and ok.error is None
    assert ok.content == "Hello, AsyncCrawler!"
    assert ok.elapsed > 0

    not_found = await crawler.fetch(f"{base_url}/error")
    assert not not_found.ok
    assert not_found.status == 404
    assert not_found.error == "HTTP 404"
    assert not_found.content == ""


@pytest.mark.asyncio
async def test_fetch_connection_error_details(crawler):
    result = await crawler.fetch(f"http://127.0.0.1:{_closed_port()}/")
    assert result.status is None
    assert result.error.startswith("ClientConnectorError")


@pytest.mark.asyncio
async def test_fetch_timeout_details(crawler, base_url):
    crawler.timeout = aiohttp.ClientTimeout(total=0.05)
    result = await crawler.fetch(f"{base_url}/slow")
    assert result.error == "Timeout"


@pytest.mark.asyncio
async def test_timeout_change_applies_to_open_session(crawler, base_url):
    """Таймаут, изменённый после создания сессии, тоже действует."""
    assert (await crawler.fetch(f"{base_url}/success")).ok
    crawler.timeout = aiohttp.ClientTimeout(total=0.05)
    assert (await crawler.fetch(f"{base_url}/slow")).error == "Timeout"


@pytest.mark.asyncio
async def test_unexpected_error_does_not_crash(crawler, rich_url):
    """Битая кодировка ответа не роняет fetch_urls."""
    results = await crawler.fetch_all([f"{rich_url}/bad-encoding", f"{rich_url}/page"])
    bad, good = results.values()
    assert not bad.ok and bad.error.startswith("UnicodeDecodeError")
    assert good.ok


@pytest.mark.asyncio
async def test_fetch_all_and_fetch_urls(crawler, base_url):
    urls = [f"{base_url}/success", f"{base_url}/error"]
    detailed = await crawler.fetch_all(urls)
    assert [r.ok for r in detailed.values()] == [True, False]
    assert await crawler.fetch_urls(urls) == {urls[0]: "Hello, AsyncCrawler!", urls[1]: ""}


@pytest.mark.asyncio
async def test_parallel_faster_than_sequential(rich_url):
    """5 запросов по 0.2 с: параллельно ≈0.2 с, последовательно ≈1 с."""
    urls = [f"{rich_url}/delay"] * 5

    sequential = AsyncCrawler(max_concurrent=1)
    started = time.perf_counter()
    try:
        for url in urls:
            await sequential.fetch_url(url)
    finally:
        await sequential.close()
    sequential_time = time.perf_counter() - started

    parallel = AsyncCrawler(max_concurrent=5)
    started = time.perf_counter()
    try:
        await parallel.fetch_urls(urls)
    finally:
        await parallel.close()
    parallel_time = time.perf_counter() - started

    assert sequential_time >= 1.0
    assert parallel_time < sequential_time / 2


@pytest.mark.asyncio
async def test_headers_are_sent(unused_tcp_port_factory):
    seen = {}

    async def handler(request):
        seen["ua"] = request.headers.get("User-Agent")
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_get("/", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    port = unused_tcp_port_factory()
    await web.TCPSite(runner, "127.0.0.1", port).start()

    crawler = AsyncCrawler(headers={"User-Agent": "TestBot/1.0"})
    try:
        await crawler.fetch_url(f"http://127.0.0.1:{port}/")
    finally:
        await crawler.close()
        await runner.cleanup()
    assert seen["ua"] == "TestBot/1.0"


@pytest.mark.asyncio
async def test_fetch_and_parse(crawler, rich_url):
    result = await crawler.fetch_and_parse(f"{rich_url}/page")
    assert result["url"] == f"{rich_url}/page"
    assert result["title"] == "Тест"
    assert result["links"] == [f"{rich_url}/a"]
    assert {"text", "metadata", "images", "headings", "tables", "lists"} <= set(result)


@pytest.mark.asyncio
async def test_fetch_and_parse_failed_page(crawler, base_url):
    assert await crawler.fetch_and_parse(f"{base_url}/error") == {}


# ---------- лимит на домен (день 3, шаг 3) ----------


def test_per_domain_defaults_to_max_concurrent():
    """Без per_domain поведение как у одиночного семафора: к одному хосту можно max_concurrent запросов."""
    crawler = AsyncCrawler(max_concurrent=5)
    assert crawler.per_domain == 5
    assert crawler.semaphore_manager.per_domain == 5


def test_per_domain_passed_to_manager():
    crawler = AsyncCrawler(max_concurrent=5, per_domain=2)
    assert crawler.semaphore_manager.per_domain == 2


def test_invalid_per_domain():
    with pytest.raises(ValueError, match="per_domain"):
        AsyncCrawler(max_concurrent=5, per_domain=0)


@pytest.mark.asyncio
async def test_fetch_and_parse_empty_parse_result(crawler, rich_url, monkeypatch, caplog):
    """Страница загрузилась, но парсер ничего не вернул — {} и предупреждение в логе."""

    async def empty_parse(html, url):
        return {}

    monkeypatch.setattr(crawler.parser, "parse_html", empty_parse)
    with caplog.at_level("WARNING", logger="async_crawler"):
        assert await crawler.fetch_and_parse(f"{rich_url}/page") == {}

    assert any("Не удалось распарсить" in r.getMessage() for r in caplog.records)
