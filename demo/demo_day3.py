"""День 3: обход сайта с очередью, фильтром URL, лимитами на домен и прогрессом.

quotes.toscrape.com — учебный сайт, созданный специально для тренировки краулеров.
Результаты парсинга всех обработанных страниц сохраняются в demo/output/day3_pages.json.
Запуск: python demo/demo_day3.py
"""

import asyncio
import json
import logging
from pathlib import Path

from async_crawler import AsyncCrawler

HEADERS = {"User-Agent": "crawler-project-demo/0.1 (learning project)"}

START_URLS = ["https://quotes.toscrape.com/"]
MAX_PAGES = 30
MAX_DEPTH = 2
EXCLUDE = [r"/login", r"/static/"]  # служебные страницы не нужны

OUTPUT_FILE = Path(__file__).parent / "output" / "day3_pages.json"


def save_pages(pages: dict[str, dict], path: Path) -> None:
    """Сохранить {url: результат парсинга} в JSON (кириллица — как есть, а не \\uXXXX)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        json.dump(pages, file, ensure_ascii=False, indent=2)


async def main() -> None:
    crawler = AsyncCrawler(max_concurrent=5, per_domain=3, max_depth=MAX_DEPTH, headers=HEADERS)
    try:
        pages = await crawler.crawl(
            START_URLS,
            max_pages=MAX_PAGES,
            same_domain_only=True,
            exclude_patterns=EXCLUDE,
            progress_every=5,
        )
    finally:
        await crawler.close()

    save_pages(pages, OUTPUT_FILE)

    stats = crawler.crawl_stats
    print("\n=== Итог ===")
    print(f"Взято в работу:     {stats['visited']} (лимит {MAX_PAGES}, глубина {MAX_DEPTH})")
    print(f"Успешно:            {stats['processed']}")
    print(f"С ошибкой:          {stats['failed']}")
    print(f"Осталось в очереди: {stats['queued_left']}")
    print(f"Время:              {stats['elapsed']:.2f} с ({stats['pages_per_second']:.1f} стр/с)")

    print("\nПервые обработанные страницы (заголовок, ссылок, символов текста):")
    for url in sorted(pages)[:10]:
        page = pages[url]
        print(f"   {url}")
        print(f"      {page['title']!r}, ссылок: {len(page['links'])}, текст: {len(page['text'])} симв.")

    print(f"\nРезультаты парсинга {len(pages)} страниц сохранены в {OUTPUT_FILE}")

    if crawler.failed_urls:
        print("\nОшибки:")
        for url, error in crawler.failed_urls.items():
            print(f"   {url}: {error}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(message)s")
    logging.getLogger("async_crawler").setLevel(logging.INFO)  # прогресс обхода
    asyncio.run(main())
