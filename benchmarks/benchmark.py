"""Тесты производительности (день 7): асинхронный краулер против синхронного, память, масштабируемость.

Чтобы замеры не зависели от интернета и не нагружали чужие сайты, бенчмарк поднимает локальный сайт:
страница /page/N ссылается на следующие LINKS_PER_PAGE страниц и отвечает с задержкой LATENCY
(имитация сети — без неё async не даст выигрыша: локальный сервер отвечает мгновенно).

Запуск:
    python benchmarks/benchmark.py                       — 100, 500, 1000 страниц
    python benchmarks/benchmark.py --sizes 100           — быстро
    python benchmarks/benchmark.py --sync-max 0          — без синхронного варианта
Результат — таблица в консоли и benchmarks/output/results.json (папка output/ в .gitignore).

Синхронный вариант сознательно простой: urllib + регулярное выражение для ссылок, без BeautifulSoup.
Меряем загрузку, а не разбор; async-вариант при этом ещё и парсит HTML — то есть сравнение в пользу sync.
"""

import argparse
import asyncio
import json
import re
import time
import tracemalloc
import urllib.request
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urljoin

from aiohttp import web

from async_crawler import AsyncCrawler

LATENCY = 0.02  # задержка ответа сервера, с
LINKS_PER_PAGE = 5
CONCURRENCY = (1, 10, 50)
OUTPUT = Path(__file__).parent / "output" / "results.json"
HREF = re.compile(r'href="([^"]+)"')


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
    queue = deque([start_url])
    seen = {start_url}
    done = 0
    while queue and done < max_pages:
        url = queue.popleft()
        with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310 — только локальный сайт
            html = response.read().decode("utf-8")
        done += 1
        for href in HREF.findall(html):
            link = urljoin(url, href)
            if link not in seen:
                seen.add(link)
                queue.append(link)
    return done


async def measure(name: str, coro_factory: Callable[[], Awaitable[int]]) -> Result:
    """Замерить время и пик памяти одного прогона. coro_factory() → корутина, возвращающая число страниц.

    tracemalloc видит только память Python-объектов (не всего процесса) и сам замедляет программу —
    для сравнения вариантов между собой этого достаточно. Память процесса: psutil.Process().memory_info().rss.
    """
    tracemalloc.start()
    started = time.perf_counter()
    try:
        done = await coro_factory()
        seconds = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return Result(name, done, round(seconds, 3), round(done / seconds, 1), round(peak / 2**20, 2))


async def crawl_async(start: str, total: int, concurrency: int) -> int:
    crawler = AsyncCrawler(max_concurrent=concurrency, max_depth=total)  # глубина «без ограничения»
    try:
        pages = await crawler.crawl([start], max_pages=total, progress_every=10**9)
        return len(pages)
    finally:
        await crawler.close()


async def run_size(total: int, sync_max: int) -> list[Result]:
    """Все варианты для одного размера сайта."""
    runner, base = await start_site(total)
    start = base + "/page/0"
    results: list[Result] = []
    try:
        # на 1000 страниц с LATENCY=0.02 синхронный обход идёт ≥ 20 с — для больших размеров его можно пропустить
        if total <= sync_max:
            results.append(await measure("sync", lambda: asyncio.to_thread(sync_crawl, start, total)))
        # c=1 — тот же последовательный обход, но на asyncio: показывает накладные расходы
        for concurrency in CONCURRENCY:
            results.append(
                await measure(f"async c={concurrency}", lambda c=concurrency: crawl_async(start, total, c))
            )
    finally:
        await runner.cleanup()
    return results


def print_table(results: list[Result]) -> None:
    print(f"{'вариант':<14} {'страниц':>8} {'время, с':>9} {'стр/с':>8} {'пик памяти, МБ':>15}")
    for r in results:
        print(f"{r.name:<14} {r.pages:>8} {r.seconds:>9.2f} {r.pages_per_second:>8.1f} {r.peak_memory_mb:>15.2f}")


def print_conclusions(all_results: dict[int, list[Result]]) -> None:
    """Выводы: ускорение async относительно sync и рост памяти с числом страниц."""
    print("\n=== Выводы ===")
    for total, results in all_results.items():
        by_name = {r.name: r for r in results}
        best = max(results, key=lambda r: r.pages_per_second)
        line = f"{total} страниц: быстрее всех {best.name} ({best.pages_per_second:.0f} стр/с)"
        if "sync" in by_name and by_name["sync"].seconds > 0:
            line += f", в {by_name['sync'].seconds / best.seconds:.1f} раза быстрее sync"
        print(line)

    name = f"async c={CONCURRENCY[-1]}"
    memory = [(total, r.peak_memory_mb) for total, rs in all_results.items() for r in rs if r.name == name]
    if len(memory) >= 2:
        (small_n, small_mb), (big_n, big_mb) = memory[0], memory[-1]
        print(
            f"Память ({name}): {small_mb:.1f} МБ на {small_n} стр. → {big_mb:.1f} МБ на {big_n} стр. "
            f"(страниц ×{big_n / small_n:.1f}, памяти ×{big_mb / small_mb if small_mb else 0:.1f})"
        )
    print(
        "Узкие места: время — задержка сети (LATENCY), её прячет только параллельность; память растёт\n"
        "линейно, потому что visited_urls, processed_urls (с текстом страниц) и очередь хранятся целиком.\n"
        "Что оптимизировать: при включённом storage не держать text в processed_urls, хранить в visited\n"
        "хэши вместо URL, ограничить размер очереди; при c > ~50 упираемся уже в сервер и парсинг HTML."
    )


async def main(sizes: list[int], sync_max: int) -> None:
    all_results: dict[int, list[Result]] = {}
    for total in sizes:
        print(f"\n=== {total} страниц ===")
        all_results[total] = await run_size(total, sync_max)
        print_table(all_results[total])
    print_conclusions(all_results)

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    data = {total: [asdict(r) for r in results] for total, results in all_results.items()}
    OUTPUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nРезультаты: {OUTPUT}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Бенчмарк краулера на локальном сайте")
    parser.add_argument("--sizes", type=int, nargs="+", default=[100, 500, 1000], help="размеры сайта, страниц")
    parser.add_argument(
        "--sync-max", type=int, default=1000, metavar="N",
        help="синхронный вариант — только для сайтов не больше N страниц (0 — не запускать)",
    )
    cli = parser.parse_args()
    asyncio.run(main(cli.sizes, cli.sync_max))
