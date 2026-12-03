"""День 2: загрузка и парсинг нескольких страниц со статистикой.

    pip install -e ".[dev]"   (один раз)
    python demo/demo_day2.py
"""
import asyncio
import json
import logging

from async_crawler import AsyncCrawler
from mosgorsud.url_builder import MosGorsudUrlBuilder

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

URLS = [
    "https://example.com",
    "https://httpbin.org/html",
    "https://www.python.org",
    MosGorsudUrlBuilder().participant("Яндекс").page(1).build(),
    "https://httpbin.org/status/404",  # не загрузится — покажет обработку ошибки
]


def summarize(page: dict) -> dict:
    """Краткая сводка по распарсенной странице"""
    return {
        "url": page["url"],
        "title": page["title"],
        "text_length": len(page["text"]),
        "links_count": len(page["links"]),
        "links": page["links"][:5],  # первые 5 для примера
        "images_count": len(page["images"]),
        "headings": [h["text"] for h in page["headings"]][:5],
        "tables_count": len(page["tables"]),
        "lists_count": len(page["lists"]),
        "errors": page["errors"],
    }


async def main() -> None:
    crawler = AsyncCrawler(max_concurrent=5, headers=HEADERS)
    try:
        pages = await asyncio.gather(*(crawler.fetch_and_parse(url) for url in URLS))
    finally:
        await crawler.close()

    parsed = [summarize(page) for page in pages if page]
    failed = [url for url, page in zip(URLS, pages) if not page]

    for item in parsed:
        print(json.dumps(item, ensure_ascii=False, indent=4))

    print("\n=== Итог ===")
    print(f"Страниц обработано: {len(parsed)} из {len(URLS)}")
    print(f"Не загружены: {failed or 'нет'}")
    print(f"Всего ссылок: {sum(p['links_count'] for p in parsed)}")
    print(f"Всего изображений: {sum(p['images_count'] for p in parsed)}")
    print(f"Суммарная длина текста: {sum(p['text_length'] for p in parsed)} символов")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(message)s")
    asyncio.run(main())
