"""Интеграционные тесты дня 6: AsyncCrawler(storage=...) на локальном сайте.

Спецификация к TODO в src/async_crawler.py (content_type, _store_page, flush в crawl, close).
Сайт: / ссылается на /a, /b, /missing; /missing отвечает 404; остальные — 200 text/html.
"""

import json
import logging
from datetime import datetime

import pytest
import pytest_asyncio
from aiohttp import web

from async_crawler import AsyncCrawler
from errors import StorageError
from storage import FIELDS, BufferedStorage, DataStorage, JSONStorage, SQLiteStorage

HOST = "127.0.0.1"


@pytest_asyncio.fixture
async def base(unused_tcp_port):
    links = {"/": ["/a", "/b", "/missing"], "/a": ["/"], "/b": []}

    async def handler(request):
        path = request.path
        if path not in links:
            return web.Response(status=404, text="not found")
        hrefs = "".join(f'<a href="{href}">link</a>' for href in links[path])
        html = f"<html><head><title>Страница {path}</title></head><body>текст {path}{hrefs}</body></html>"
        return web.Response(text=html, content_type="text/html")

    app = web.Application()
    app.router.add_get("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, HOST, unused_tcp_port).start()
    yield f"http://{HOST}:{unused_tcp_port}"
    await runner.cleanup()


class MemoryStorage(DataStorage):
    """Хранилище в памяти; fail_with — исключение, которое бросает каждый save."""

    def __init__(self, fail_with: Exception | None = None) -> None:
        self.records: list[dict] = []
        self.fail_with = fail_with
        self.flushes = 0
        self.closed = False

    async def save(self, record: dict) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.records.append(record)

    async def flush(self) -> None:
        self.flushes += 1

    async def close(self) -> None:
        self.closed = True


async def crawl(base: str, storage, **kwargs) -> AsyncCrawler:
    crawler = AsyncCrawler(max_concurrent=3, max_depth=1, storage=storage, **kwargs)
    try:
        await crawler.crawl([base + "/"], max_pages=10)
    finally:
        await crawler.close()
    return crawler


# ------------------------------ FetchResult.content_type ------------------------------ #


async def test_fetch_result_content_type(base):
    crawler = AsyncCrawler()
    try:
        ok = await crawler.fetch(base + "/a")
        missing = await crawler.fetch(base + "/missing")
    finally:
        await crawler.close()

    assert ok.content_type == "text/html"  # без "; charset=utf-8"
    assert missing.content_type is None  # ошибка — ответа как результата нет


# ------------------------------ сохранение страниц ------------------------------ #


async def test_every_processed_page_saved(base):
    storage = MemoryStorage()
    crawler = await crawl(base, storage)

    assert {r["url"] for r in storage.records} == set(crawler.processed_urls)
    assert len(storage.records) == 3  # /, /a, /b
    for record in storage.records:
        assert tuple(record) == FIELDS
        assert record["status_code"] == 200
        assert record["content_type"] == "text/html"
        assert record["title"].startswith("Страница")
        datetime.fromisoformat(record["crawled_at"])


async def test_failed_pages_not_saved(base):
    storage = MemoryStorage()
    crawler = await crawl(base, storage)

    assert base + "/missing" in crawler.failed_urls
    assert base + "/missing" not in {r["url"] for r in storage.records}


async def test_record_links_from_parser(base):
    storage = MemoryStorage()
    await crawl(base, storage)

    root = next(r for r in storage.records if r["url"] == base + "/")
    assert set(root["links"]) == {base + "/a", base + "/b", base + "/missing"}


async def test_crawl_flushes_and_close_closes(base):
    storage = MemoryStorage()
    crawler = AsyncCrawler(max_depth=1, storage=storage)
    await crawler.crawl([base + "/"], max_pages=10)
    assert storage.flushes == 1  # crawl() дописал буфер…
    assert not storage.closed  # …но не закрыл: хранилище ещё может понадобиться

    await crawler.close()
    assert storage.closed


async def test_storage_stats(base):
    crawler = await crawl(base, MemoryStorage())
    assert crawler.crawl_stats["storage"] == {"saved": 3, "errors": 0}


async def test_storage_stats_without_storage(base):
    crawler = await crawl(base, None)
    assert crawler.crawl_stats["storage"] == {"saved": 0, "errors": 0}


async def test_stats_reset_between_crawls(base):
    storage = MemoryStorage()
    crawler = AsyncCrawler(max_depth=1, storage=storage)
    try:
        await crawler.crawl([base + "/"], max_pages=10)
        await crawler.crawl([base + "/b"], max_pages=10)
    finally:
        await crawler.close()

    assert crawler.crawl_stats["storage"] == {"saved": 1, "errors": 0}


# ------------------------------ ошибки сохранения ------------------------------ #


@pytest.mark.parametrize("error", [StorageError("disk is full"), RuntimeError("bug in storage")])
async def test_storage_errors_do_not_stop_crawl(base, caplog, error):
    caplog.set_level(logging.ERROR, logger="async_crawler")
    crawler = await crawl(base, MemoryStorage(fail_with=error))

    assert len(crawler.processed_urls) == 3  # обход прошёл целиком
    assert crawler.crawl_stats["storage"] == {"saved": 0, "errors": 3}
    assert any("Ошибка сохранения" in r.getMessage() for r in caplog.records)


async def test_close_survives_storage_error(base):
    class BadClose(MemoryStorage):
        async def close(self) -> None:
            raise StorageError("cannot close")

    crawler = AsyncCrawler(storage=BadClose())
    await crawler.fetch(base + "/a")  # открыть сессию
    await crawler.close()  # не бросает

    assert crawler.session.closed


class FlakyStorage(BufferedStorage):
    """Первые fail_times записей пакета падают с OSError, потом пишет в память."""

    def __init__(self, fail_times: int, **kwargs) -> None:
        super().__init__("memory", retry_delay=0, **kwargs)
        self.fail_times = fail_times
        self.written: list[dict] = []

    async def _write_batch(self, records: list[dict]) -> None:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise OSError("disk is busy")
        self.written.extend(records)


async def test_storage_retries_hide_transient_failures(base):
    """Хранилище само повторило запись — краулер ошибок не увидел, все страницы записаны."""
    storage = FlakyStorage(fail_times=2, retries=2, batch_size=1)
    crawler = await crawl(base, storage)

    assert len(storage.written) == 3
    assert storage.stats.errors == 2
    assert crawler.crawl_stats["storage"] == {"saved": 3, "errors": 0}


# ------------------------------ настоящие хранилища ------------------------------ #


async def test_crawl_into_json(base, tmp_path):
    path = tmp_path / "results.jsonl"
    await crawl(base, JSONStorage(path, batch_size=100))

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert {json.loads(line)["status_code"] for line in lines} == {200}


async def test_crawl_into_sqlite(base, tmp_path):
    path = tmp_path / "crawler.db"
    crawler = await crawl(base, SQLiteStorage(path, batch_size=2))

    reader = SQLiteStorage(path)
    try:
        assert await reader.count() == 3
        assert {r["url"] for r in await reader.fetch_all()} == set(crawler.processed_urls)
    finally:
        await reader.close()
