# ruff: noqa: F401
# ↑ каркас: часть импортов нужна только в TODO — удалите эти две строки, когда допишете
"""Тесты производительности (день 7): асинхронный краулер против синхронного, память, масштабируемость.

КАРКАС: функции с TODO нужно дописать.

Чтобы замеры не зависели от интернета и не нагружали чужие сайты, бенчмарк поднимает локальный сайт:
страница /page/N ссылается на следующие LINKS_PER_PAGE страниц и отвечает с задержкой LATENCY
(имитация сети — без неё async не даст выигрыша: локальный сервер отвечает мгновенно).

Запуск:
    python benchmarks/benchmark.py                 — 100, 500, 1000 страниц
    python benchmarks/benchmark.py --sizes 100     — быстро
Результат — таблица в консоли и benchmarks/output/results.json (папка output/ в .gitignore).
"""

import argparse
import asyncio
import json
import time
import tracemalloc
import urllib.request
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path

from aiohttp import web

from async_crawler import AsyncCrawler

LATENCY = 0.02  # задержка ответа сервера, с
LINKS_PER_PAGE = 5
OUTPUT = Path(__file__).parent / "output" / "results.json"


@dataclass
class Result:
    name: str  # "sync", "async c=10" ...
    pages: int
    seconds: float
    pages_per_second: float
    peak_memory_mb: float  # пик памяти Python-объектов по tracemalloc


async def start_site(total_pages: int) -> tuple[web.AppRunner, str]:
    """Локальный сайт из total_pages страниц: /page/0 … /page/{total_pages-1}."""

    async def page(request: web.Request) -> web.Response:
        n = int(request.match_info["n"])
        await asyncio.sleep(LATENCY)
        links = "".join(
            f'<a href="/page/{m}">{m}</a>' for m in range(n + 1, min(n + 1 + LINKS_PER_PAGE, total_pages))
        )
        return web.Response(text=f"<html><title>Page {n}</title><body>{links}</body></html>", content_type="text/html")

    app = web.Application()
    app.router.add_get("/page/{n:\\d+}", page)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    return runner, f"http://127.0.0.1:{port}"


def sync_crawl(start_url: str, max_pages: int) -> int:
    """Синхронный краулер для сравнения: обход в ширину urllib-ом, по одной странице. Возвращает число страниц.

    Вызывать из отдельного потока (asyncio.to_thread): сервер работает в event loop главного потока,
    и блокирующий urllib в том же потоке его бы «заморозил» — получилась бы взаимная блокировка.
    """
    # TODO 1. queue = deque([start_url]); seen = {start_url}; done = 0
    # TODO 2. while queue and done < max_pages:
    #             url = queue.popleft()
    #             with urllib.request.urlopen(url, timeout=10) as response: html = response.read().decode()
    #             done += 1
    #             ссылки: простое регулярное выражение r'href="([^"]+)"' + urljoin(url, href);
    #             новые (не в seen) — в seen и в queue
    #         (Парсер BeautifulSoup тут не нужен: меряем загрузку, а не разбор; но для честного сравнения
    #          можно взять тот же HTMLParser, что и в async — решите сами и отметьте в README.)
    # TODO 3. return done
    raise NotImplementedError("TODO: sync_crawl")


async def measure(name: str, pages: int, coro_factory) -> Result:
    """Замерить время и пик памяти одного прогона. coro_factory() → корутина, возвращающая число страниц."""
    # TODO 1. tracemalloc.start(); started = time.perf_counter()
    # TODO 2. done = await coro_factory()
    # TODO 3. seconds = time.perf_counter() - started; _, peak = tracemalloc.get_traced_memory(); tracemalloc.stop()
    #         tracemalloc видит только память Python-объектов (не всего процесса) — для сравнения
    #         вариантов этого достаточно. Для памяти процесса: psutil.Process().memory_info().rss.
    # TODO 4. return Result(name, done, round(seconds, 3), round(done / seconds, 1), round(peak / 2**20, 2))
    raise NotImplementedError("TODO: measure")


async def run_size(total: int) -> list[Result]:
    """Все варианты для одного размера сайта."""
    runner, base = await start_site(total)
    start = base + "/page/0"
    results: list[Result] = []
    try:
        # TODO 1. Синхронный: results.append(await measure("sync", total,
        #             lambda: asyncio.to_thread(sync_crawl, start, total)))
        #         На 1000 страниц с LATENCY=0.02 это ≥ 20 с — для больших размеров можно пропускать (флаг).
        # TODO 2. Асинхронный с разной параллельностью: for concurrency in (1, 10, 50):
        #             async def run_async(c=concurrency) -> int:
        #                 crawler = AsyncCrawler(max_concurrent=c, max_depth=total)   — глубина «без ограничения»
        #                 try: return len(await crawler.crawl([start], max_pages=total, progress_every=10**9))
        #                 finally: await crawler.close()
        #             results.append(await measure(f"async c={concurrency}", total, run_async))
        #         c=1 — тот же последовательный обход, но на asyncio: показывает накладные расходы.
        raise NotImplementedError("TODO: run_size")
    finally:
        await runner.cleanup()
    return results


def print_table(results: list[Result]) -> None:
    print(f"{'вариант':<14} {'страниц':>8} {'время, с':>9} {'стр/с':>8} {'пик памяти, МБ':>15}")
    for r in results:
        print(f"{r.name:<14} {r.pages:>8} {r.seconds:>9.2f} {r.pages_per_second:>8.1f} {r.peak_memory_mb:>15.2f}")


async def main(sizes: list[int]) -> None:
    all_results: dict[int, list[dict]] = {}
    for total in sizes:
        print(f"\n=== {total} страниц ===")
        results = await run_size(total)
        print_table(results)
        all_results[total] = [asdict(r) for r in results]
    # TODO: после замеров — вывод «узкие места»: во сколько раз async быстрее sync, растёт ли память
    #       линейно с числом страниц (visited_urls, processed_urls, очередь — всё в памяти). Что можно
    #       оптимизировать: не хранить text страниц в processed_urls при включённом storage, и т. п.
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(all_results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nРезультаты: {OUTPUT}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Бенчмарк краулера на локальном сайте")
    parser.add_argument("--sizes", type=int, nargs="+", default=[100, 500, 1000], help="размеры сайта, страниц")
    asyncio.run(main(parser.parse_args().sizes))
