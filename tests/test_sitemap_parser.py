"""Тесты SitemapParser (день 7): разбор urlset/sitemapindex, рекурсия, циклы, gzip, ошибки, robots.txt."""

import gzip

import pytest
import pytest_asyncio
from aiohttp import web

from sitemap_parser import SitemapEntries, SitemapParser, parse_sitemap, sitemaps_from_robots

NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'


def urlset(*locs: str, ns: str = NS) -> str:
    items = "".join(f"<url><loc>{loc}</loc><lastmod>2026-12-01</lastmod></url>" for loc in locs)
    return f'<?xml version="1.0" encoding="UTF-8"?><urlset {ns}>{items}</urlset>'


def index(*locs: str) -> str:
    items = "".join(f"<sitemap><loc>{loc}</loc></sitemap>" for loc in locs)
    return f'<?xml version="1.0" encoding="UTF-8"?><sitemapindex {NS}>{items}</sitemapindex>'


# ------------------------------ parse_sitemap ------------------------------ #


def test_parse_urlset():
    entries = parse_sitemap(urlset("https://a.ru/", "https://a.ru/x"))
    assert entries == SitemapEntries(urls=["https://a.ru/", "https://a.ru/x"], sitemaps=[])


def test_parse_index():
    entries = parse_sitemap(index("https://a.ru/s1.xml", "https://a.ru/s2.xml"))
    assert entries == SitemapEntries(urls=[], sitemaps=["https://a.ru/s1.xml", "https://a.ru/s2.xml"])


def test_parse_without_namespace():
    assert parse_sitemap(urlset("https://a.ru/", ns="")).urls == ["https://a.ru/"]


def test_parse_bytes_and_whitespace():
    xml = urlset("  https://a.ru/пример  ", "").encode("utf-8")
    assert parse_sitemap(xml).urls == ["https://a.ru/пример"]  # пробелы срезаны, пустой loc пропущен


def test_parse_unknown_root():
    assert parse_sitemap("<rss><channel/></rss>") == SitemapEntries()


def test_parse_invalid_xml():
    with pytest.raises(ValueError, match="XML"):
        parse_sitemap("<urlset><url>")


# ------------------------------ robots.txt ------------------------------ #


def test_sitemaps_from_robots():
    robots = (
        "User-agent: *\nDisallow: /admin\n"
        "Sitemap: https://a.ru/sitemap.xml\n"
        "sitemap:/news.xml   # относительный, другой регистр\n"
        "Sitemap: https://a.ru/sitemap.xml\n"  # дубль
    )
    assert sitemaps_from_robots(robots, "https://a.ru/") == ["https://a.ru/sitemap.xml", "https://a.ru/news.xml"]


def test_sitemaps_from_robots_none():
    assert sitemaps_from_robots("User-agent: *\nDisallow:\n") == []


# ------------------------------ загрузка ------------------------------ #


class Site:
    def __init__(self, base: str) -> None:
        self.base = base
        self.files: dict[str, tuple[int, bytes]] = {}
        self.hits: dict[str, int] = {}

    def add(self, path: str, body: str | bytes, status: int = 200) -> str:
        self.files[path] = (status, body.encode("utf-8") if isinstance(body, str) else body)
        return self.base + path

    def url(self, path: str) -> str:
        return self.base + path


@pytest_asyncio.fixture
async def site(unused_tcp_port):
    s = Site(f"http://127.0.0.1:{unused_tcp_port}")

    async def handler(request):
        s.hits[request.path] = s.hits.get(request.path, 0) + 1
        status, body = s.files.get(request.path, (404, b"not found"))
        return web.Response(status=status, body=body, content_type="application/xml")

    app = web.Application()
    app.router.add_get("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    yield s
    await runner.cleanup()


async def test_fetch_simple(site):
    url = site.add("/sitemap.xml", urlset(site.url("/a"), site.url("/b")))
    async with SitemapParser() as parser:
        assert await parser.fetch_sitemap(url) == [site.url("/a"), site.url("/b")]
        assert parser.fetched == [url]
        assert parser.errors == {}


async def test_fetch_index_recursive(site):
    site.add("/s1.xml", urlset(site.url("/a"), site.url("/b")))
    site.add("/nested.xml", index(site.url("/s2.xml")))
    site.add("/s2.xml", urlset(site.url("/c"), site.url("/a")))  # /a — дубль
    url = site.add("/sitemap.xml", index(site.url("/s1.xml"), site.url("/nested.xml")))

    async with SitemapParser() as parser:
        urls = await parser.fetch_sitemap(url)

    assert urls == [site.url("/a"), site.url("/b"), site.url("/c")]
    assert len(parser.fetched) == 4


async def test_relative_locs_resolved(site):
    site.add("/s1.xml", urlset("/page"))
    url = site.add("/sitemap.xml", index("/s1.xml"))
    async with SitemapParser() as parser:
        assert await parser.fetch_sitemap(url) == [site.url("/page")]


async def test_cycle_protection(site):
    site.add("/a.xml", index(site.url("/b.xml")))
    site.add("/b.xml", index(site.url("/a.xml"), site.url("/pages.xml")))
    site.add("/pages.xml", urlset(site.url("/x")))

    async with SitemapParser(max_depth=10) as parser:
        assert await parser.fetch_sitemap(site.url("/a.xml")) == [site.url("/x")]
    assert site.hits["/a.xml"] == 1  # каждый файл загружен один раз


async def test_max_depth(site):
    site.add("/level0.xml", index(site.url("/level1.xml")))
    site.add("/level1.xml", index(site.url("/level2.xml")))
    site.add("/level2.xml", urlset(site.url("/deep")))

    async with SitemapParser(max_depth=1) as parser:
        assert await parser.fetch_sitemap(site.url("/level0.xml")) == []
    assert "/level2.xml" not in site.hits


async def test_max_urls(site):
    url = site.add("/sitemap.xml", urlset(*(site.url(f"/p{i}") for i in range(10))))
    async with SitemapParser(max_urls=3) as parser:
        assert len(await parser.fetch_sitemap(url)) == 3


async def test_gzip(site):
    url = site.add("/sitemap.xml.gz", gzip.compress(urlset(site.url("/z")).encode()))
    async with SitemapParser() as parser:
        assert await parser.fetch_sitemap(url) == [site.url("/z")]


async def test_broken_child_does_not_stop_others(site):
    site.add("/ok.xml", urlset(site.url("/a")))
    site.add("/broken.xml", "<urlset><url>")
    url = site.add("/sitemap.xml", index(site.url("/missing.xml"), site.url("/broken.xml"), site.url("/ok.xml")))

    async with SitemapParser() as parser:
        assert await parser.fetch_sitemap(url) == [site.url("/a")]
        assert set(parser.errors) == {site.url("/missing.xml"), site.url("/broken.xml")}
        assert "404" in parser.errors[site.url("/missing.xml")]


async def test_network_error_recorded():
    async with SitemapParser(timeout=2) as parser:
        assert await parser.fetch_sitemap("http://127.0.0.1:1/sitemap.xml") == []
        assert "http://127.0.0.1:1/sitemap.xml" in parser.errors


async def test_errors_reset_between_calls(site):
    url = site.add("/sitemap.xml", urlset(site.url("/a")))
    async with SitemapParser() as parser:
        await parser.fetch_sitemap(site.url("/missing.xml"))
        await parser.fetch_sitemap(url)
        assert parser.errors == {}
        assert parser.fetched == [url]


async def test_discover_from_robots(site):
    site.add("/robots.txt", f"User-agent: *\nSitemap: {site.url('/custom.xml')}\n")
    async with SitemapParser() as parser:
        assert await parser.discover(site.url("/some/page")) == [site.url("/custom.xml")]


async def test_discover_default(site):
    async with SitemapParser() as parser:
        assert await parser.discover(site.url("/page")) == [site.url("/sitemap.xml")]


async def test_external_session_not_closed(site):
    import aiohttp

    async with aiohttp.ClientSession() as session:
        parser = SitemapParser(session)
        await parser.fetch_sitemap(site.add("/s.xml", urlset(site.url("/a"))))
        await parser.close()
        assert not session.closed


@pytest.mark.parametrize(("kwargs", "name"), [({"max_depth": -1}, "max_depth"), ({"max_urls": 0}, "max_urls")])
def test_invalid_params(kwargs, name):
    with pytest.raises(ValueError, match=name):
        SitemapParser(**kwargs)
