"""Тесты RobotsParser.fetch_robots: загрузка, кэш, защита от двойной загрузки, политика ошибок.

Локальный сервер считает запросы к /robots.txt — так видно, ходил парсер в сеть или взял из кэша.
"""

import asyncio
import logging
import socket

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web

from robots_parser import RobotsParser

ROBOTS = "User-agent: *\nDisallow: /admin/\nCrawl-delay: 2\n"


class RobotsServer:
    """Настраиваемый /robots.txt: статус, тело, задержка ответа; счётчик запросов и User-Agent."""

    def __init__(self, port: int) -> None:
        self.base = f"http://127.0.0.1:{port}"
        self.status = 200
        self.body: bytes = ROBOTS.encode()
        self.delay = 0.05  # чтобы одновременные вызовы точно пересеклись по времени
        self.hits = 0
        self.user_agents: list[str | None] = []


@pytest_asyncio.fixture
async def server(unused_tcp_port):
    s = RobotsServer(unused_tcp_port)

    async def robots(request):
        s.hits += 1
        s.user_agents.append(request.headers.get("User-Agent"))
        await asyncio.sleep(s.delay)
        return web.Response(status=s.status, body=s.body, content_type="text/plain", charset="utf-8")

    app = web.Application()
    app.router.add_get("/robots.txt", robots)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    yield s
    await runner.cleanup()


@pytest_asyncio.fixture
async def session():
    async with aiohttp.ClientSession() as s:
        yield s


@pytest.fixture
def robots() -> RobotsParser:
    return RobotsParser()


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------- успешная загрузка ----------


async def test_fetch_parses_rules(robots, server, session):
    info = await robots.fetch_robots(server.base, session)

    assert info == {"robots_url": server.base + "/robots.txt", "status": 200, "found": True, "error": None}
    assert robots.can_fetch(server.base + "/admin/") is False
    assert robots.can_fetch(server.base + "/about") is True
    assert robots.get_crawl_delay(server.base) == 2.0


async def test_session_headers_sent(robots, server):
    async with aiohttp.ClientSession(headers={"User-Agent": "MyBot/1.0"}) as s:
        await robots.fetch_robots(server.base, s)

    assert server.user_agents == ["MyBot/1.0"]


async def test_bad_bytes_do_not_break_parsing(robots, server, session):
    """Битый UTF-8 заменяется на �, остальные правила разбираются."""
    server.body = b"User-agent: *\nDisallow: /\n# \xff\xfe\n"
    info = await robots.fetch_robots(server.base, session)

    assert info["found"] is True
    assert robots.can_fetch(server.base + "/page") is False


# ---------- кэш и защита от двойной загрузки ----------


async def test_concurrent_calls_download_once(robots, server, session):
    """10 одновременных вызовов — один запрос: все ждут одну и ту же задачу."""
    infos = await asyncio.gather(*(robots.fetch_robots(server.base, session) for _ in range(10)))

    assert server.hits == 1
    assert all(info == infos[0] for info in infos)


async def test_second_call_uses_cache(robots, server, session):
    await robots.fetch_robots(server.base, session)
    await robots.fetch_robots(server.base, session)

    assert server.hits == 1


async def test_any_url_of_site_shares_cache(robots, server, session):
    """Важны только схема, хост и порт: путь и query не создают новую загрузку."""
    await asyncio.gather(
        robots.fetch_robots(server.base + "/a/b?x=1", session),
        robots.fetch_robots(server.base + "/", session),
        robots.fetch_robots(server.base + "/robots.txt", session),
    )

    assert server.hits == 1


async def test_failed_download_is_cached_too(robots, server, session):
    """Ошибка тоже результат: сервер с 500 не дёргаем на каждой странице."""
    server.status = 500
    await robots.fetch_robots(server.base, session)
    await robots.fetch_robots(server.base, session)

    assert server.hits == 1


async def test_cancelled_waiter_does_not_break_others(robots, server, session):
    """shield: отмена одного ждущего не отменяет общую загрузку."""
    server.delay = 0.2
    first = asyncio.create_task(robots.fetch_robots(server.base, session))
    second = asyncio.create_task(robots.fetch_robots(server.base, session))
    await asyncio.sleep(0.05)
    first.cancel()

    info = await second
    assert info["found"] is True
    assert server.hits == 1
    with pytest.raises(asyncio.CancelledError):
        await first


async def test_cancel_pending_allows_refetch(robots, server, session):
    server.delay = 0.2
    waiter = asyncio.create_task(robots.fetch_robots(server.base, session))
    await asyncio.sleep(0.05)
    robots.cancel_pending()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    server.delay = 0
    info = await robots.fetch_robots(server.base, session)
    assert info["found"] is True
    assert server.hits == 2


# ---------- политика ошибок ----------


@pytest.mark.parametrize("status", [401, 403, 404, 410])
async def test_4xx_means_no_restrictions(robots, server, session, status):
    server.status = status
    info = await robots.fetch_robots(server.base, session)

    assert info == {"robots_url": server.base + "/robots.txt", "status": status, "found": False, "error": None}
    assert robots.can_fetch(server.base + "/admin/") is True
    assert robots.get_crawl_delay(server.base) == 0.0


@pytest.mark.parametrize("status", [500, 503])
async def test_5xx_allows_everything_and_warns(robots, server, session, caplog, status):
    server.status = status
    with caplog.at_level(logging.WARNING, logger="robots_parser"):
        info = await robots.fetch_robots(server.base, session)

    assert info["status"] == status
    assert info["error"] == f"HTTP {status}"
    assert info["found"] is False
    assert robots.can_fetch(server.base + "/admin/") is True
    assert any("robots.txt" in r.getMessage() for r in caplog.records)


async def test_connection_error_allows_everything(robots, session, caplog):
    base = f"http://127.0.0.1:{closed_port()}"
    with caplog.at_level(logging.WARNING, logger="robots_parser"):
        info = await robots.fetch_robots(base, session)

    assert info["status"] is None
    assert info["error"].startswith("ClientConnectorError")
    assert robots.can_fetch(base + "/admin/") is True
    assert caplog.records


async def test_timeout(robots, server, session):
    server.delay = 0.5
    info = await robots.fetch_robots(server.base, session, timeout=aiohttp.ClientTimeout(total=0.05))

    assert info["error"] == "Timeout"
    assert robots.can_fetch(server.base + "/admin/") is True


async def test_url_without_host_raises(robots, session):
    with pytest.raises(ValueError):
        await robots.fetch_robots("/relative/path", session)
