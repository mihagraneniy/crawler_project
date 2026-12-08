"""День 6: сохранение результатов обхода в JSON Lines, CSV и SQLite.

Что показывает демо:
    1. обход quotes.toscrape.com с автосохранением каждой страницы в SQLite (AsyncCrawler(storage=...));
    2. те же записи — в JSON Lines и CSV;
    3. зачем буфер: запись N записей с batch_size=1 и batch_size=50 — сравнение времени;
    4. чтение обратно: сколько записей, пример записи, запрос к БД (страницы по статусу).

Файлы: demo/output/day6_results.jsonl, day6_results.csv, day6_crawler.db (папка output/ в .gitignore).
Запуск: python demo/demo_day6.py
"""

import asyncio
import logging
import time
from pathlib import Path

import aiosqlite

from async_crawler import AsyncCrawler
from storage import BufferedStorage, CSVStorage, DataStorage, JSONStorage, SQLiteStorage

OUTPUT = Path(__file__).parent / "output"
DB_FILE = OUTPUT / "day6_crawler.db"
JSON_FILE = OUTPUT / "day6_results.jsonl"
CSV_FILE = OUTPUT / "day6_results.csv"

START_URL = "https://quotes.toscrape.com/"


def clean_output() -> None:
    """Удалить файлы прошлого запуска: хранилища дописывают, а демо должно начинать с нуля."""
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for path in OUTPUT.glob("day6_*"):
        path.unlink()


def size_kb(path: Path) -> str:
    return f"{path.stat().st_size / 1024:.1f} КБ"


async def crawl_to_sqlite() -> list[dict]:
    """Шаг 1: обойти сайт с автосохранением в SQLite; вернуть записи из БД."""
    storage = SQLiteStorage(DB_FILE, batch_size=10)
    crawler = AsyncCrawler(max_concurrent=5, per_domain=3, max_depth=1, requests_per_second=5, storage=storage)
    try:
        await crawler.crawl([START_URL], max_pages=20, same_domain_only=True, exclude_patterns=[r"/login"])
    finally:
        await crawler.close()  # закроет и хранилище: остаток буфера запишется

    stats = crawler.crawl_stats
    print(f"Страниц обработано: {stats['processed']} из {stats['visited']} за {stats['elapsed']:.1f} с")
    print(f"Сохранение (краулер): {stats['storage']}")
    write = storage.stats.to_dict()
    print(
        f"Хранилище: записано {write['saved']}, пакетов {write['flushes']}, "
        f"ошибок записи {write['errors']}, время записи {write['write_time'] * 1000:.1f} мс"
    )
    print(f"Файл: {DB_FILE} ({size_kb(DB_FILE)})")

    reader = SQLiteStorage(DB_FILE)
    try:
        return await reader.fetch_all()
    finally:
        await reader.close()


async def save_all(storage: DataStorage, records: list[dict]) -> float:
    """Сохранить записи в хранилище и закрыть его; вернуть затраченное время, с."""
    started = time.perf_counter()
    async with storage:
        for record in records:
            await storage.save(record)
    return time.perf_counter() - started


async def export_files(records: list[dict]) -> None:
    """Шаг 2: те же записи — в JSON Lines и CSV (utf-8-sig, чтобы Excel открыл кириллицу)."""
    json_time = await save_all(JSONStorage(JSON_FILE), records)
    csv_time = await save_all(CSVStorage(CSV_FILE, encoding="utf-8-sig"), records)
    print(f"JSON Lines: {len(records)} записей за {json_time * 1000:.1f} мс → {JSON_FILE.name} ({size_kb(JSON_FILE)})")
    print(f"CSV:        {len(records)} записей за {csv_time * 1000:.1f} мс → {CSV_FILE.name} ({size_kb(CSV_FILE)})")


async def benchmark_batching(records: list[dict], copies: int = 20) -> None:
    """Шаг 3: зачем буфер. Пишем len(records) * copies записей с batch_size=1 и batch_size=50."""
    if not records:
        print("Нет записей для замера")
        return
    # уникальные url: у SQLite url UNIQUE — иначе upsert «съел» бы копии
    many = [{**r, "url": f"{r['url']}#{i}"} for i in range(copies) for r in records]
    variants: list[tuple[str, type[BufferedStorage], str]] = [
        ("JSON", JSONStorage, "jsonl"),
        ("CSV", CSVStorage, "csv"),
        ("SQLite", SQLiteStorage, "db"),
    ]
    print(f"{'хранилище':<10} {'batch_size':>10} {'время, с':>9} {'записей/с':>10}")
    for name, cls, ext in variants:
        for batch_size in (1, 50):
            path = OUTPUT / f"day6_bench_{batch_size}.{ext}"
            seconds = await save_all(cls(path, batch_size=batch_size), many)
            print(f"{name:<10} {batch_size:>10} {seconds:>9.3f} {len(many) / seconds:>10.0f}")
    print("SQLite с batch_size=1 делает commit на каждую запись — отсюда разница в разы.")
    for path in OUTPUT.glob("day6_bench_*"):
        path.unlink()


async def read_back() -> None:
    """Шаг 4: прочитать сохранённое из всех трёх форматов и сделать запрос к БД."""
    json_records = await JSONStorage(JSON_FILE).read_all()
    csv_records = await CSVStorage(CSV_FILE, encoding="utf-8-sig").read_all()
    db = SQLiteStorage(DB_FILE)
    try:
        db_records = await db.fetch_all()
    finally:
        await db.close()

    same = {r["url"] for r in json_records} == {r["url"] for r in csv_records} == {r["url"] for r in db_records}
    print(f"Прочитано: JSON {len(json_records)}, CSV {len(csv_records)}, SQLite {len(db_records)}")
    print(f"url совпадают во всех трёх: {same}")
    print(f"Совпадают целиком (JSON и CSV): {json_records == csv_records}")

    if db_records:
        sample = db_records[0]
        print("\nПример записи:")
        print(f"  url:          {sample['url']}")
        print(f"  title:        {sample['title']}")
        print(f"  crawled_at:   {sample['crawled_at']}")
        print(f"  status_code:  {sample['status_code']}, content_type: {sample['content_type']}")
        print(f"  ссылок:       {len(sample['links'])}, текст: {len(sample['text'])} символов")

    # запросы, которые пользуются индексами по status_code и crawled_at
    async with aiosqlite.connect(DB_FILE) as conn:
        print("\nСтраниц по статусу:")
        async with conn.execute("SELECT status_code, COUNT(*) FROM pages GROUP BY status_code") as cursor:
            for status, count in await cursor.fetchall():
                print(f"  {status}: {count}")
        print("Последние 3 загруженные страницы:")
        async with conn.execute("SELECT crawled_at, url FROM pages ORDER BY crawled_at DESC LIMIT 3") as cursor:
            for crawled_at, url in await cursor.fetchall():
                print(f"  {crawled_at}  {url}")


async def main() -> None:
    clean_output()

    print("=== 1. Обход с автосохранением в SQLite ===")
    records = await crawl_to_sqlite()

    print("\n=== 2. Экспорт в JSON Lines и CSV ===")
    await export_files(records)

    print("\n=== 3. Буферизация: batch_size=1 против 50 ===")
    await benchmark_batching(records)

    print("\n=== 4. Чтение сохранённого ===")
    await read_back()

    print(f"\nФайлы в {OUTPUT}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    asyncio.run(main())
