"""День 1: параллельная загрузка против последовательной.

    pip install -e ".[dev]"   (один раз)
    python demo/demo_day1.py

Загружает набор URL (успешные, медленные, 404/500, несуществующий домен) сначала по одному,
потом параллельно, печатает статус каждого запроса и сравнивает общее время.
"""
import asyncio
import logging
import time

from async_crawler import AsyncCrawler, FetchResult
from mosgorsud.url_builder import MosGorsudUrlBuilder

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

URLS = [
    "https://example.com",
    "https://httpbin.org/html",
    "https://httpbin.org/delay/1",
    "https://httpbin.org/delay/2",
    "https://httpbin.org/delay/1",
    "https://httpbin.org/status/404",
    "https://httpbin.org/status/500",
    "https://nonexistent-domain-for-crawler-demo.invalid/",
    MosGorsudUrlBuilder().participant("Яндекс").page(1).build(),
]


def print_results(title: str, results: list[FetchResult], total: float) -> None:
    print(f"\n=== {title}: {total:.2f} с ===")
    print(f"{'статус':>6}  {'время':>6}  {'размер':>8}  {'результат':<40}  url")
    for r in results:
        status = r.status if r.status is not None else "-"
        outcome = "OK" if r.ok else r.error
        print(f"{status:>6}  {r.elapsed:>5.2f}с  {len(r.content):>8}  {outcome[:40]:<40}  {r.url[:70]}")
    ok = sum(r.ok for r in results)
    print(f"Успешно: {ok}, с ошибкой: {len(results) - ok}")


async def sequential(urls: list[str]) -> tuple[list[FetchResult], float]:
    crawler = AsyncCrawler(max_concurrent=1, headers=HEADERS)
    started = time.perf_counter()
    try:
        results = [await crawler.fetch(url) for url in urls]
    finally:
        await crawler.close()
    return results, time.perf_counter() - started


async def parallel(urls: list[str]) -> tuple[list[FetchResult], float]:
    crawler = AsyncCrawler(max_concurrent=10, headers=HEADERS)
    started = time.perf_counter()
    try:
        results = list((await crawler.fetch_all(urls)).values())
    finally:
        await crawler.close()
    return results, time.perf_counter() - started


async def main() -> None:
    seq_results, seq_time = await sequential(URLS)
    print_results("Последовательно", seq_results, seq_time)

    par_results, par_time = await parallel(URLS)
    print_results("Параллельно", par_results, par_time)

    print(f"\nПараллельная загрузка быстрее в {seq_time / par_time:.1f} раза ({seq_time:.2f} с → {par_time:.2f} с)")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    asyncio.run(main())
