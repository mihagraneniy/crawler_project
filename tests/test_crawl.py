"""Интеграционные тесты AsyncCrawler.crawl на локальном «сайте».

Граф страниц (глубина при обходе с "/"):

    /        (0) → /a, /b
    /a       (1) → /c, /            (цикл)
    /b       (1) → /a, /broken
    /c       (2) → /d, внешняя ссылка на 127.0.0.2 (другой домен, порт закрыт)
    /broken  (2) → 404
    /d       (3) → /
"""

import asyncio
import json
import logging
from collections import Counter

import pytest
import pytest_asyncio
from aiohttp import web

from async_crawler import AsyncCrawler

TIMEOUT = 15  # защита от зависания crawl; запас на медленный connection refused в Windows

LINKS = {
    "/": ["/a", "/b"],
    "/a": ["/c", "/"],
    "/b": ["/a", "/broken"],
    "/c": ["/d", "{external}"],
    "/d": ["/"],
}


class Site:
    def __init__(self, port: int) -> None:
        self.base = f"http://127.0.0.1:{port}"
        self.external = f"http://127.0.0.2:{port}/ext"
        self.hits: Counter[str] = Counter()

    def url(self, path: str) -> str:
        return self.base + path

    def urls(self, *paths: str) -> set[str]:
        return {self.url(p) for p in paths}


@pytest_asyncio.fixture
async def site(unused_tcp_port):
    s = Site(unused_tcp_port)
    app = web.Application()

    def make_handler(path: str):
        async def handler(request):
            s.hits[path] += 1
            links = "".join(f'<a href="{href.format(external=s.external)}">link</a>' for href in LINKS[path])
            return web.Response(text=f"<html><body>{links}</body></html>", content_type="text/html")

        return handler

    async def broken(request):
        s.hits["/broken"] += 1
        return web.Response(status=404, text="Not found")

    for path in LINKS:
        app.router.add_get(path, make_handler(path))
    app.router.add_get("/broken", broken)

    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    yield s
    await runner.cleanup()


@pytest_asyncio.fixture
async def crawler():
    instance = AsyncCrawler(max_concurrent=3, max_depth=10)
    yield instance
    await instance.close()
    await asyncio.sleep(0.01)  # дать отработать задачам пробуждения очереди


async def crawl(crawler: AsyncCrawler, site: Site, **kwargs) -> dict[str, dict]:
    kwargs.setdefault("same_domain_only", True)
    return await asyncio.wait_for(crawler.crawl([site.url("/")], **kwargs), TIMEOUT)


# ---------- обход ----------


async def test_crawls_whole_site(crawler, site):
    result = await crawl(crawler, site)

    assert set(result) == site.urls("/", "/a", "/b", "/c", "/d")
    assert crawler.processed_urls == result
    assert crawler.failed_urls == {site.url("/broken"): "HTTP 404"}
    assert crawler.visited_urls == set(result) | {site.url("/broken")}


# ---------- результаты парсинга ----------


async def test_result_contains_parsed_pages(crawler, site):
    """Значения — результаты HTMLParser.parse_html, а не просто отметка «обработано»."""
    result = await crawl(crawler, site)

    for url, page in result.items():
        assert page["url"] == url
        assert {"title", "text", "links", "metadata", "headings"} <= page.keys()

    assert set(result[site.url("/")]["links"]) == site.urls("/a", "/b")
    assert set(result[site.url("/c")]["links"]) == site.urls("/d") | {site.external}


async def test_failed_pages_not_in_result(crawler, site):
    result = await crawl(crawler, site)

    assert site.url("/broken") not in result
    assert site.url("/broken") not in crawler.processed_urls


async def test_result_is_copy(crawler, site):
    """Изменение возвращённого словаря не портит состояние краулера."""
    result = await crawl(crawler, site)
    result.clear()

    assert len(crawler.processed_urls) == 5


async def test_result_is_json_serializable(crawler, site):
    """Результаты можно сохранить в JSON (так делает demo_day3.py)."""
    result = await crawl(crawler, site)

    assert json.loads(json.dumps(result, ensure_ascii=False)) == result


async def test_each_page_fetched_once(crawler, site):
    """Циклы (/ ↔ /a, /d → /) не приводят к повторной загрузке."""
    await crawl(crawler, site)

    assert set(site.hits.values()) == {1}


@pytest.mark.parametrize(
    ("max_depth", "expected"),
    [
        pytest.param(0, ["/"], id="only-start"),
        pytest.param(1, ["/", "/a", "/b"], id="depth-1"),
        pytest.param(2, ["/", "/a", "/b", "/c"], id="depth-2"),
        pytest.param(3, ["/", "/a", "/b", "/c", "/d"], id="depth-3"),
    ],
)
async def test_max_depth(crawler, site, max_depth, expected):
    crawler.max_depth = max_depth

    assert set(await crawl(crawler, site)) == site.urls(*expected)


async def test_external_link_followed_without_same_domain(crawler, site):
    await crawl(crawler, site, same_domain_only=False)

    assert site.external in crawler.visited_urls
    assert site.external in crawler.failed_urls  # порт на 127.0.0.2 закрыт


async def test_same_domain_only_skips_external(crawler, site):
    await crawl(crawler, site)

    assert site.external not in crawler.visited_urls


# ---------- лимит страниц ----------


@pytest.mark.parametrize("max_pages", [1, 2, 4])
async def test_max_pages(crawler, site, max_pages):
    result = await crawl(crawler, site, max_pages=max_pages)

    assert len(crawler.visited_urls) == max_pages
    assert site.url("/") in result  # обход в ширину: старт берётся первым
    assert sum(site.hits.values()) == max_pages  # лишних запросов не было


async def test_max_pages_larger_than_site(crawler, site):
    await crawl(crawler, site, max_pages=1000)

    assert len(crawler.visited_urls) == 6


# ---------- фильтры ----------


async def test_exclude_patterns(crawler, site):
    """/broken достижим только через /b — тоже не посещается."""
    result = await crawl(crawler, site, exclude_patterns=[r"/b$"])

    assert set(result) == site.urls("/", "/a", "/c", "/d")
    assert crawler.failed_urls == {}


async def test_include_patterns_do_not_block_start_url(crawler, site):
    result = await crawl(crawler, site, include_patterns=[r"/(a|c)$"])

    assert set(result) == site.urls("/", "/a", "/c")


# ---------- ошибки ----------


async def test_parse_error_marks_page_failed(crawler, site, monkeypatch):
    original = crawler.parser.parse_html

    async def flaky_parse(html, url):
        if url == site.url("/a"):
            raise RuntimeError("boom")
        return await original(html, url)

    monkeypatch.setattr(crawler.parser, "parse_html", flaky_parse)
    result = await crawl(crawler, site)

    assert set(result) == site.urls("/", "/b")  # /c и /d достижимы только через /a
    assert crawler.failed_urls == {
        site.url("/a"): "RuntimeError: boom",
        site.url("/broken"): "HTTP 404",
    }


async def test_unreachable_start_url(crawler):
    result = await asyncio.wait_for(crawler.crawl(["http://127.0.0.1:1/"]), TIMEOUT)

    assert result == {}
    assert list(crawler.failed_urls) == ["http://127.0.0.1:1/"]


# ---------- прогресс и статистика ----------


async def test_progress_logged(crawler, site, caplog):
    caplog.set_level(logging.INFO, logger="async_crawler")
    await crawl(crawler, site, progress_every=1)

    messages = [r.getMessage() for r in caplog.records if r.name == "async_crawler"]
    progress = [m for m in messages if m.startswith("Прогресс")]
    assert len(progress) == len(crawler.visited_urls)  # по строке на каждую завершённую страницу
    assert any(m.startswith("Обход завершён") for m in messages)


async def test_crawl_stats(crawler, site):
    await crawl(crawler, site)
    stats = crawler.crawl_stats

    assert (stats["visited"], stats["processed"], stats["failed"]) == (6, 5, 1)
    assert stats["queued_left"] == 0
    assert stats["elapsed"] > 0
    assert stats["pages_per_second"] > 0


async def test_repeated_crawl_resets_results(crawler, site):
    await crawl(crawler, site)
    crawler.max_depth = 0
    result = await crawl(crawler, site)

    assert set(result) == site.urls("/")
    assert crawler.processed_urls == result
    assert crawler.failed_urls == {}
    assert crawler.visited_urls == site.urls("/")


# ---------- параметры ----------


def test_default_max_depth_follows_links():
    assert AsyncCrawler().max_depth == AsyncCrawler.DEFAULT_MAX_DEPTH > 0


def test_invalid_max_depth():
    with pytest.raises(ValueError, match="max_depth"):
        AsyncCrawler(max_depth=-1)


@pytest.mark.parametrize(
    ("kwargs", "name"),
    [({"max_pages": 0}, "max_pages"), ({"progress_every": 0}, "progress_every")],
)
async def test_invalid_crawl_args(crawler, kwargs, name):
    with pytest.raises(ValueError, match=name):
        await crawler.crawl(["http://127.0.0.1:1/"], **kwargs)
