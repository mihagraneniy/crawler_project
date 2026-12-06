"""День 3: обход сайта с очередью, фильтром URL, лимитами на домен и прогрессом.

quotes.toscrape.com — учебный сайт, созданный специально для тренировки краулеров.
Запуск: python demo/demo_day3.py
"""

import asyncio
import logging

from async_crawler import AsyncCrawler

HEADERS = {"User-Agent": "crawler-project-demo/0.1 (learning project)"}

START_URLS = ["https://quotes.toscrape.com/"]
MAX_PAGES = 30
MAX_DEPTH = 2
EXCLUDE = [r"/login", r"/static/"]  # служебные страницы не нужны


async def main() -> None:
    crawler = AsyncCrawler(max_concurrent=5, per_domain=3, max_depth=MAX_DEPTH, headers=HEADERS)
    try:
        await crawler.crawl(
            START_URLS,
            max_pages=MAX_PAGES,
            same_domain_only=True,
            exclude_patterns=EXCLUDE,
            progress_every=5,
        )
    finally:
        await crawler.close()

    stats = crawler.crawl_stats
    print("\n=== Итог ===")
    print(f"Взято в работу:     {stats['visited']} (лимит {MAX_PAGES}, глубина {MAX_DEPTH})")
    print(f"Успешно:            {stats['processed']}")
    print(f"С ошибкой:          {stats['failed']}")
    print(f"Осталось в очереди: {stats['queued_left']}")
    print(f"Время:              {stats['elapsed']:.2f} с ({stats['pages_per_second']:.1f} стр/с)")

    print("\nПервые обработанные страницы:")
    for url in sorted(crawler.processed_urls)[:10]:
        print("  ", url)

    if crawler.failed_urls:
        print("\nОшибки:")
        for url, error in crawler.failed_urls.items():
            print(f"   {url}: {error}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(message)s")
    logging.getLogger("async_crawler").setLevel(logging.INFO)  # прогресс обхода
    asyncio.run(main())
