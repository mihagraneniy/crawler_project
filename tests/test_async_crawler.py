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