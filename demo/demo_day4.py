"""День 4: вежливый краулер — robots.txt, ограничение частоты, Crawl-delay, повторы, метрики.

Часть 1: загружаем robots.txt нескольких сайтов и проверяем, какие URL нашему боту разрешены.
Часть 2: обходим quotes.toscrape.com (учебный сайт для краулеров) со всеми правилами вежливости.
Запуск: python demo/demo_day4.py
"""

import asyncio
import logging

import aiohttp

from async_crawler import AsyncCrawler
from robots_parser import RobotsParser

USER_AGENT = "crawler-project-demo/0.4 (learning project)"

ROBOTS_CHECKS = {
    "https://www.python.org": ["/", "/downloads/", "/webstats/"],
    "https://en.wikipedia.org": ["/wiki/Python_(programming_language)", "/w/index.php?search=python"],
}

START_URLS = ["https://quotes.toscrape.com/"]
MAX_PAGES = 15


async def demo_robots() -> None:
    print("=== Часть 1: robots.txt ===")
    robots = RobotsParser()
    async with aiohttp.ClientSession(headers={"User-Agent": USER_AGENT}) as session:
        infos = await asyncio.gather(*(robots.fetch_robots(site, session) for site in ROBOTS_CHECKS))

    for (site, paths), info in zip(ROBOTS_CHECKS.items(), infos):
        state = "найден" if info["found"] else f"не найден (статус {info['status']}, ошибка {info['error']})"
        print(f"\n{info['robots_url']}: {state}")
        print(f"   Crawl-delay для нас: {robots.get_crawl_delay(site, USER_AGENT)} с")
        for path in paths:
            verdict = "можно" if robots.can_fetch(site + path, USER_AGENT) else "НЕЛЬЗЯ"
            print(f"   {verdict:6} {path}")


async def demo_polite_crawl() -> None:
    print("\n=== Часть 2: вежливый обход ===")
    crawler = AsyncCrawler(
        max_concurrent=5,
        max_depth=2,
        requests_per_second=2.0,  # не чаще 2 запросов в секунду к одному домену
        min_delay=0.5,  # и не чаще одного раза в 0.5 с
        jitter=0.2,  # плюс случайная добавка до 0.2 с — запросы не идут как метроном
        respect_robots=True,
        user_agent=USER_AGENT,
        max_retries=2,  # 429, 5xx, таймаут, обрыв — до двух повторов с паузой 1 с, 2 с
    )
    try:
        pages = await crawler.crawl(START_URLS, max_pages=MAX_PAGES, same_domain_only=True, progress_every=5)
    finally:
        await crawler.close()

    stats = crawler.crawl_stats
    print(f"\nСтраниц обработано:     {stats['processed']} из {stats['visited']} взятых (лимит {MAX_PAGES})")
    print(f"Ошибок:                 {stats['failed']}")
    print(f"Запрещено robots.txt:   {stats['blocked_by_robots']}")
    print(f"HTTP-запросов:          {stats['requests']} (повторов {stats['retries']})")
    print(f"Время:                  {stats['elapsed']:.2f} с")
    print(f"Запросов в секунду:     {stats['requests_per_second']:.2f} (лимит 2.0, min_delay 0.5 с)")
    print(f"Средняя пауза лимитера: {stats['avg_wait']:.3f} с")
    print(f"Среднее время ответа:   {stats['avg_response_time']:.3f} с")

    print("\nПервые страницы:")
    for url in sorted(pages)[:5]:
        print(f"   {url}  — {pages[url]['title']!r}")

    if crawler.blocked_urls:
        print("\nЗапрещены robots.txt:")
        for url in sorted(crawler.blocked_urls):
            print("  ", url)


async def main() -> None:
    await demo_robots()
    await demo_polite_crawl()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logging.getLogger("async_crawler").setLevel(logging.INFO)  # прогресс, Crawl-delay, запрещённые URL
    asyncio.run(main())
