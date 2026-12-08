"""День 6: сохранение результатов обхода в JSON Lines, CSV и SQLite.

КАРКАС: функции с TODO нужно дописать (после того как заработает src/storage.py).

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

from async_crawler import AsyncCrawler
from storage import CSVStorage, DataStorage, JSONStorage, SQLiteStorage  # noqa: F401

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


async def crawl_to_sqlite() -> list[dict]:
    """Шаг 1: обойти сайт с автосохранением в SQLite; вернуть записи из БД."""
    # TODO 1. storage = SQLiteStorage(DB_FILE, batch_size=10)
    # TODO 2. crawler = AsyncCrawler(max_concurrent=5, per_domain=3, max_depth=1,
    #                                requests_per_second=5, storage=storage)
    #         try: await crawler.crawl([START_URL], max_pages=20, same_domain_only=True,
    #                                  exclude_patterns=[r"/login"])
    #         finally: await crawler.close()     — close() закроет и хранилище
    # TODO 3. Напечатать: страниц обработано, crawl_stats["storage"] (saved / errors),
    #         storage.stats.to_dict() (сколько записано, сколько пакетов, время записи).
    # TODO 4. Прочитать записи новым SQLiteStorage(DB_FILE): records = await reader.fetch_all();
    #         закрыть reader; вернуть records.
    raise NotImplementedError("TODO: crawl_to_sqlite")


async def save_all(storage: DataStorage, records: list[dict]) -> float:
    """Сохранить записи в хранилище и закрыть его; вернуть затраченное время, с."""
    started = time.perf_counter()
    async with storage:
        for record in records:
            await storage.save(record)
    return time.perf_counter() - started


async def export_files(records: list[dict]) -> None:
    """Шаг 2: те же записи — в JSON Lines и CSV (utf-8-sig, чтобы Excel открыл кириллицу)."""
    # TODO 1. json_time = await save_all(JSONStorage(JSON_FILE), records)
    # TODO 2. csv_time = await save_all(CSVStorage(CSV_FILE, encoding="utf-8-sig"), records)
    # TODO 3. Напечатать время и размер файлов: f"{path.stat().st_size / 1024:.1f} КБ".
    raise NotImplementedError("TODO: export_files")


async def benchmark_batching(records: list[dict], copies: int = 20) -> None:
    """Шаг 3: зачем буфер. Пишем len(records) * copies записей с batch_size=1 и batch_size=50."""
    # TODO 1. Размножить записи с уникальными url (у SQLite url UNIQUE — иначе upsert «съест» копии):
    #         many = [{**r, "url": f"{r['url']}#{i}"} for i in range(copies) for r in records]
    # TODO 2. Для каждого класса (JSONStorage, CSVStorage, SQLiteStorage) и batch_size в (1, 50):
    #         путь — OUTPUT / f"day6_bench_{batch_size}.{ext}" (ext: jsonl / csv / db);
    #         seconds = await save_all(cls(path, batch_size=batch_size), many)
    #         напечатать таблицу: хранилище, batch_size, время, записей в секунду.
    #         Ожидаемо: SQLite с batch_size=1 — самый медленный (commit на каждую запись),
    #         с batch_size=50 — в разы быстрее; у файлов разница меньше, но тоже заметна.
    # TODO 3. Удалить day6_bench_* файлы (это лишь замер).
    raise NotImplementedError("TODO: benchmark_batching")


async def read_back() -> None:
    """Шаг 4: прочитать сохранённое из всех трёх форматов и сделать запрос к БД."""
    # TODO 1. json_records = await JSONStorage(JSON_FILE).read_all()
    #         csv_records = await CSVStorage(CSV_FILE, encoding="utf-8-sig").read_all()
    #         напечатать, сколько записей прочитано из каждого, и совпадают ли url (set(...) == set(...)).
    # TODO 2. Пример записи: url, title, crawled_at, status_code, content_type, len(links), len(text).
    # TODO 3. Запрос к БД, который пользуется индексом (status_code / crawled_at), например:
    #         async with aiosqlite.connect(DB_FILE) as db:
    #             async with db.execute("SELECT status_code, COUNT(*) FROM pages GROUP BY status_code") as cur:
    #                 for status, count in await cur.fetchall(): print(...)
    #         и последние 3 загруженные страницы: ORDER BY crawled_at DESC LIMIT 3.
    raise NotImplementedError("TODO: read_back")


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
