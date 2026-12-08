"""Интеграционные тесты дня 7: AsyncCrawler.on_result / active_tasks и AdvancedCrawler целиком.

Локальный сайт: / → /a, /b, /missing (404); /a → /c; /sitemap.xml перечисляет /s1, /s2 (их нет в ссылках).
"""

import asyncio
import io
import json

import pytest
import pytest_asyncio
from aiohttp import web

from async_crawler import AsyncCrawler, FetchResult
from crawler import AdvancedCrawler
from crawler_config import CrawlerConfig, StorageConfig
from storage import SQLiteStorage

LINKS = {"/": ["/a", "/b", "/missing"], "/a": ["/c"], "/b": [], "/c": [], "/s1": [], "/s2": []}


@pytest_asyncio.fixture
async def base(unused_tcp_port):
    url = f"http://127.0.0.1:{unused_tcp_port}"

    async def handler(request):
        path = request.path
        if path == "/sitemap.xml":
            locs = "".join(f"<url><loc>{url}{p}</loc></url>" for p in ("/s1", "/s2"))
            body = f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{locs}</urlset>'
            return web.Response(text=body, content_type="application/xml")
        if path == "/robots.txt":
            return web.Response(text=f"User-agent: *\nSitemap: {url}/sitemap.xml\n")
        if path not in LINKS:
            return web.Response(status=404, text="not found")
        await asyncio.sleep(0.02)  # чтобы активные задачи успели «пересечься»
        hrefs = "".join(f'<a href="{h}">x</a>' for h in LINKS[path])
        return web.Response(text=f"<html><title>{path}</title><body>{hrefs}</body></html>", content_type="text/html")

    app = web.Application()
    app.router.add_get("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    yield url
    await runner.cleanup()


# ------------------------------ AsyncCrawler: TODO дня 7 ------------------------------ #


async def test_on_result_called_for_every_fetch(base):
    results: list[FetchResult] = []
    crawler = AsyncCrawler(max_depth=1, on_result=results.append)
    try:
        await crawler.crawl([base + "/"], max_pages=20)
    finally:
        await crawler.close()

    assert {r.url for r in results} == crawler.visited_urls
    assert sum(r.ok for r in results) == len(crawler.processed_urls)


async def test_on_result_error_does_not_break_fetch(base):
    def broken(result: FetchResult) -> None:
        raise RuntimeError("stats bug")

    crawler = AsyncCrawler(on_result=broken)
    try:
        assert (await crawler.fetch(base + "/a")).ok
    finally:
        await crawler.close()


async def test_active_tasks_tracked(base):
    seen: list[int] = []
    crawler = AsyncCrawler(max_concurrent=3, max_depth=2)
    crawler.on_result = lambda result: seen.append(crawler.active_tasks)
    try:
        await crawler.crawl([base + "/"], max_pages=20)
    finally:
        await crawler.close()

    assert max(seen) >= 1  # во время загрузки задача считается активной
    assert max(seen) <= 3  # не больше воркеров
    assert crawler.active_tasks == 0  # после обхода — ни одной


# ------------------------------ AdvancedCrawler ------------------------------ #


def config(base: str, **kwargs) -> CrawlerConfig:
    kwargs.setdefault("start_urls", [base + "/"])
    kwargs.setdefault("max_depth", 2)
    kwargs.setdefault("progress", False)
    return CrawlerConfig(**kwargs)


async def test_crawl_and_stats(base):
    async with AdvancedCrawler(config(base)) as crawler:
        pages = await crawler.crawl()
        stats = crawler.get_stats()

    assert set(pages) == {base + p for p in ("/", "/a", "/b", "/c")}
    assert stats["total_pages"] == 5
    assert (stats["successful"], stats["failed"]) == (4, 1)
    assert stats["status_codes"] == {"200": 4, "404": 1}
    assert stats["top_domains"][0]["pages"] == 5
    assert stats["elapsed"] > 0
    assert stats["sitemap_urls"] == 0


async def test_sitemap_as_url_source(base):
    cfg = config(base, start_urls=[], sitemaps=[base + "/sitemap.xml"], max_depth=0)
    async with AdvancedCrawler(cfg) as crawler:
        pages = await crawler.crawl()

    assert set(pages) == {base + "/s1", base + "/s2"}
    assert crawler.sitemap_urls == [base + "/s1", base + "/s2"]


async def test_use_sitemap_discovers_from_robots(base):
    async with AdvancedCrawler(config(base, use_sitemap=True, max_depth=0)) as crawler:
        pages = await crawler.crawl()

    assert set(pages) == {base + "/", base + "/s1", base + "/s2"}


async def test_no_start_urls(base):
    async with AdvancedCrawler(config(base, start_urls=[])) as crawler:
        with pytest.raises(ValueError, match="стартовых URL"):
            await crawler.crawl()


async def test_storage_from_config(base, tmp_path):
    db = tmp_path / "crawler.db"
    async with AdvancedCrawler(config(base, storage=StorageConfig(path=str(db)))) as crawler:
        await crawler.crawl()
        assert crawler.get_stats()["storage"] == {"saved": 4, "errors": 0}

    reader = SQLiteStorage(db)
    try:
        assert await reader.count() == 4
    finally:
        await reader.close()


async def test_progress_output(base):
    stream = io.StringIO()
    async with AdvancedCrawler(config(base, progress=True), progress_stream=stream) as crawler:
        await crawler.crawl()

    last = stream.getvalue().rstrip("\n").split("\r")[-1]
    assert "5/100" in last
    assert "ошибок 1" in last


async def test_reports(base, tmp_path):
    html_path = tmp_path / "report.html"
    json_path = tmp_path / "stats.json"
    async with AdvancedCrawler(config(base, report_html=str(html_path), report_json=str(json_path))) as crawler:
        await crawler.crawl()

    assert "Топ доменов" in html_path.read_text(encoding="utf-8")
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["total_pages"] == 5
    assert data["crawl"]["processed"] == 4  # crawl_stats AsyncCrawler в ключе "crawl"


async def test_explicit_exports(base, tmp_path):
    async with AdvancedCrawler(config(base)) as crawler:
        await crawler.crawl()
        html_path = crawler.export_to_html_report(tmp_path / "r.html")
        json_path = crawler.export_to_json(tmp_path / "s.json")

    assert html_path.exists() and json_path.exists()


async def test_from_config(base, tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(f"start_urls: [{base}/]\nmax_depth: 0\nprogress: false\nmax_pages: 50\n", encoding="utf-8")

    crawler = AdvancedCrawler.from_config(path, configure_logging=False, max_pages=3)
    try:
        assert crawler.config.max_pages == 3  # override поверх файла
        assert crawler.config.max_depth == 0
        pages = await crawler.crawl()
    finally:
        await crawler.close()

    assert set(pages) == {base + "/"}


def test_build_crawler_maps_config():
    cfg = CrawlerConfig(max_concurrent=4, per_domain=2, max_depth=1, rate_limit=3.0, respect_robots=True,
                        user_agent="TestBot/1.0", max_retries=2, timeout=5.0)  # fmt: skip
    crawler = AdvancedCrawler(cfg).crawler

    assert (crawler.max_concurrent, crawler.per_domain, crawler.max_depth) == (4, 2, 1)
    assert crawler.respect_robots is True
    assert crawler.user_agent == "TestBot/1.0"
    assert crawler.max_retries == 2
    assert crawler.timeout.total == 5.0
    assert crawler.on_result is not None
