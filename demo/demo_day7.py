"""День 7: AdvancedCrawler — полный пример. Конфиг → обход с прогресс-баром → статистика → отчёты.

КАРКАС: заработает, когда будут дописаны TODO в src/ (crawler.py, crawler_config.py, crawler_stats.py…).

Берёт config.example.yaml из корня проекта, но сокращает обход (max_pages=30), чтобы демо шло быстро.
Результаты: demo/output/day7_report.html, day7_stats.json, day7_crawler.db; лог — demo/output/day7.log.
Запуск: python demo/demo_day7.py      (то же из командной строки:
        python src/crawler.py --config config.example.yaml --max-pages 30 --report report.html)
"""

import asyncio
from pathlib import Path

from crawler import AdvancedCrawler

ROOT = Path(__file__).parent.parent
OUTPUT = Path(__file__).parent / "output"


async def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)

    crawler = AdvancedCrawler.from_config(
        ROOT / "config.example.yaml",
        max_pages=30,
        storage={"path": str(OUTPUT / "day7_crawler.db"), "type": "sqlite"},
        logging={"file": str(OUTPUT / "day7.log"), "level": "WARNING"},  # в консоли — только прогресс и итог
        report_html=str(OUTPUT / "day7_report.html"),
        report_json=str(OUTPUT / "day7_stats.json"),
    )
    try:
        await crawler.crawl()
    finally:
        await crawler.close()

    stats = crawler.get_stats()
    print(f"\nОбработано: {stats['total_pages']} страниц")
    print(f"Успешно:    {stats['successful']}")
    print(f"Ошибок:     {stats['failed']}")
    print(f"Скорость:   {stats['pages_per_second']:.1f} стр/с, время {stats['elapsed']:.1f} с")
    print(f"Статусы:    {stats['status_codes']}")
    print("Топ доменов:", ", ".join(f"{d['domain']} ({d['pages']})" for d in stats["top_domains"]))
    print(f"Сохранено:  {stats['storage']['saved']} записей в {OUTPUT / 'day7_crawler.db'}")
    print(f"\nОтчёт: {OUTPUT / 'day7_report.html'} — откройте в браузере")


if __name__ == "__main__":
    asyncio.run(main())
