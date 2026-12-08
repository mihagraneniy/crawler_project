"""Тесты хранилищ (день 6): стандартная запись, JSON Lines, CSV, SQLite, буфер, ошибки записи, целостность.

Это спецификация к каркасу src/storage.py: пока TODO не дописаны, тесты падают с NotImplementedError.
Файлы создаются во временной папке pytest (tmp_path) и удаляются сами.
"""

import asyncio
import csv
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest

from errors import CrawlerError, StorageError
from storage import (
    FIELDS,
    BufferedStorage,
    CSVStorage,
    DataStorage,
    JSONStorage,
    SQLiteStorage,
    make_record,
)

CRAWLED_AT = "2026-12-08T10:00:00+00:00"


def rec(i: int = 0, **overrides) -> dict:
    """Стандартная запись для тестов (без make_record — чтобы тесты хранилищ от него не зависели)."""
    record = {
        "url": f"https://site.ru/page/{i}",
        "title": f"Страница {i}",
        "text": "Текст страницы",
        "links": [f"https://site.ru/page/{i + 1}", "https://site.ru/"],
        "metadata": {"description": "Описание", "keywords": "a, b"},
        "crawled_at": CRAWLED_AT,
        "status_code": 200,
        "content_type": "text/html",
    }
    record.update(overrides)
    return record


def read_lines(path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


# ====================================================================== #
# make_record
# ====================================================================== #


def test_make_record_fields_and_order():
    page = {"title": "Заголовок", "text": "Текст", "links": ["https://a.ru/"], "metadata": {"k": "v"}, "images": []}
    record = make_record("https://a.ru/", page, status_code=200, content_type="text/html")

    assert tuple(record) == FIELDS  # ровно эти ключи и в этом порядке; images в запись не попадают
    assert record["url"] == "https://a.ru/"
    assert record["title"] == "Заголовок"
    assert record["links"] == ["https://a.ru/"]
    assert record["metadata"] == {"k": "v"}
    assert (record["status_code"], record["content_type"]) == (200, "text/html")


def test_make_record_crawled_at_is_iso_utc():
    before = datetime.now(timezone.utc)
    record = make_record("https://a.ru/", {})
    moment = datetime.fromisoformat(record["crawled_at"])

    assert isinstance(record["crawled_at"], str)
    assert moment.tzinfo is not None
    assert before <= moment <= datetime.now(timezone.utc)


def test_make_record_explicit_crawled_at():
    moment = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    assert make_record("https://a.ru/", {}, crawled_at=moment)["crawled_at"] == CRAWLED_AT


@pytest.mark.parametrize("page", [None, {}, {"title": None, "text": None, "links": None, "metadata": None}])
def test_make_record_defaults(page):
    record = make_record("https://a.ru/", page)

    assert (record["title"], record["text"], record["links"], record["metadata"]) == ("", "", [], {})
    assert (record["status_code"], record["content_type"]) == (None, None)


def test_make_record_copies_lists():
    """Запись не должна делить списки со страницей: изменение одного не меняет другое."""
    page = {"links": ["https://a.ru/"], "metadata": {"k": "v"}}
    record = make_record("https://a.ru/", page)
    record["links"].append("https://b.ru/")
    record["metadata"]["x"] = "y"

    assert page == {"links": ["https://a.ru/"], "metadata": {"k": "v"}}


def test_make_record_json_serializable():
    record = make_record("https://a.ru/", {"title": "Т"}, status_code=200)
    assert json.loads(json.dumps(record, ensure_ascii=False)) == record


# ====================================================================== #
# Общее: интерфейс, параметры, ошибки
# ====================================================================== #


def test_storage_error_is_crawler_error():
    assert issubclass(StorageError, CrawlerError)


def test_data_storage_is_abstract():
    with pytest.raises(TypeError):
        DataStorage()  # type: ignore[abstract]

    class NoClose(DataStorage):
        async def save(self, record: dict) -> None:
            pass

    with pytest.raises(TypeError):
        NoClose()  # type: ignore[abstract]


@pytest.mark.parametrize("cls", [JSONStorage, CSVStorage, SQLiteStorage])
@pytest.mark.parametrize(
    ("kwargs", "name"),
    [({"batch_size": 0}, "batch_size"), ({"retries": -1}, "retries"), ({"retry_delay": -1}, "retry_delay")],
)
def test_invalid_params(tmp_path, cls, kwargs, name):
    with pytest.raises(ValueError, match=name):
        cls(tmp_path / "out", **kwargs)


def test_sqlite_invalid_table_name(tmp_path):
    with pytest.raises(ValueError, match="таблицы"):
        SQLiteStorage(tmp_path / "db.sqlite", table="pages; DROP TABLE pages")


@pytest.fixture(params=["json", "csv", "sqlite"])
def make_storage(request, tmp_path):
    """Фабрика хранилища любого из трёх типов: make_storage(path=None, **kwargs)."""
    names = {"json": "out.jsonl", "csv": "out.csv", "sqlite": "out.db"}
    classes = {"json": JSONStorage, "csv": CSVStorage, "sqlite": SQLiteStorage}

    def make(path=None, **kwargs):
        return classes[request.param](path or tmp_path / names[request.param], **kwargs)

    make.kind = request.param  # type: ignore[attr-defined]
    return make


async def read_back(storage) -> list[dict]:
    """Прочитать записанное новым объектом того же типа (как сделал бы другой процесс)."""
    if isinstance(storage, SQLiteStorage):
        reader = SQLiteStorage(storage.path, table=storage.table)
        try:
            return await reader.fetch_all()
        finally:
            await reader.close()
    return await type(storage)(storage.path).read_all()


async def test_roundtrip_all_storages(make_storage):
    """Записали — прочитали то же самое (кириллица, списки, словари, числа)."""
    records = [rec(i) for i in range(5)]
    storage = make_storage(batch_size=2)
    for record in records:
        await storage.save(record)
    await storage.close()

    assert await read_back(storage) == records


async def test_buffer_flushes_at_batch_size(make_storage):
    storage = make_storage(batch_size=3)
    await storage.save(rec(0))
    await storage.save(rec(1))
    assert storage.pending == 2
    assert storage.stats.saved == 0

    await storage.save(rec(2))
    assert storage.pending == 0
    assert (storage.stats.saved, storage.stats.flushes) == (3, 1)
    assert len(await read_back(storage)) == 3
    await storage.close()


async def test_close_flushes_rest(make_storage):
    storage = make_storage(batch_size=100)
    await storage.save(rec(0))
    await storage.close()

    assert storage.closed
    assert storage.pending == 0
    assert len(await read_back(storage)) == 1


async def test_explicit_flush(make_storage):
    storage = make_storage(batch_size=100)
    await storage.save(rec(0))
    await storage.flush()

    assert storage.pending == 0
    assert len(await read_back(storage)) == 1
    await storage.close()


async def test_empty_flush_does_nothing(make_storage):
    storage = make_storage()
    await storage.flush()
    assert storage.stats.flushes == 0
    await storage.close()


async def test_context_manager(make_storage):
    async with make_storage(batch_size=100) as storage:
        await storage.save(rec(0))

    assert storage.closed
    assert len(await read_back(storage)) == 1


async def test_close_twice_ok(make_storage):
    storage = make_storage()
    await storage.save(rec(0))
    await storage.close()
    await storage.close()

    assert len(await read_back(storage)) == 1


async def test_save_after_close_raises(make_storage):
    storage = make_storage()
    await storage.close()
    with pytest.raises(StorageError):
        await storage.save(rec(0))


async def test_concurrent_saves_keep_every_record(make_storage):
    """100 одновременных save с batch_size=7: ни одна запись не потеряна и не задвоена, файл не битый."""
    storage = make_storage(batch_size=7)
    await asyncio.gather(*(storage.save(rec(i)) for i in range(100)))
    await storage.close()

    records = await read_back(storage)
    assert len(records) == 100
    assert {r["url"] for r in records} == {rec(i)["url"] for i in range(100)}
    assert storage.stats.saved == 100


async def test_write_error_raises_storage_error_and_keeps_buffer(make_storage, tmp_path):
    """Путь — папка: запись невозможна. StorageError после повторов, записи остаются в буфере;
    когда путь починили, следующий flush записывает их — ничего не потеряно."""
    storage = make_storage(path=tmp_path, batch_size=1, retries=1, retry_delay=0)

    with pytest.raises(StorageError):
        await storage.save(rec(0))
    assert storage.pending == 1
    assert storage.stats.errors == 2  # первая попытка + 1 повтор
    assert storage.stats.saved == 0

    storage.path = tmp_path / ("fixed." + make_storage.kind)
    await storage.flush()
    assert storage.pending == 0
    assert [r["url"] for r in await read_back(storage)] == [rec(0)["url"]]
    await storage.close()


async def test_storage_error_has_path(make_storage, tmp_path):
    storage = make_storage(path=tmp_path, batch_size=1, retries=0)
    with pytest.raises(StorageError) as info:
        await storage.save(rec(0))
    assert info.value.url == str(tmp_path)


# ---------------------- повторы на «подставном» хранилище ---------------------- #


class FlakyStorage(BufferedStorage):
    """Первые fail_times записей пакета падают с OSError, потом пишет в память."""

    def __init__(self, fail_times: int = 0, **kwargs) -> None:
        kwargs.setdefault("retry_delay", 0)
        super().__init__("memory", **kwargs)
        self.fail_times = fail_times
        self.written: list[dict] = []
        self.batches: list[int] = []
        self.on_close_called = 0

    async def _write_batch(self, records: list[dict]) -> None:
        await asyncio.sleep(0)  # настоящий await: даём другим корутинам вклиниться
        if self.fail_times > 0:
            self.fail_times -= 1
            raise OSError("disk is full")
        self.written.extend(records)
        self.batches.append(len(records))

    async def _on_close(self) -> None:
        self.on_close_called += 1


async def test_retry_then_success():
    storage = FlakyStorage(fail_times=2, retries=2, batch_size=1)
    await storage.save(rec(0))

    assert storage.written == [rec(0)]
    assert storage.stats.errors == 2
    assert storage.retry.stats.successful_retries == 1


async def test_retries_exhausted():
    storage = FlakyStorage(fail_times=5, retries=2, batch_size=1)
    with pytest.raises(StorageError, match="disk is full"):
        await storage.save(rec(0))
    assert storage.stats.errors == 3
    assert storage.pending == 1


async def test_failed_records_written_once_on_next_flush():
    """Не потеряны и не задвоены: упавший пакет уходит со следующим, каждая запись ровно один раз."""
    storage = FlakyStorage(fail_times=1, retries=0, batch_size=2)
    await storage.save(rec(0))
    with pytest.raises(StorageError):
        await storage.save(rec(1))
    await storage.save(rec(2))  # в буфере 3 ≥ 2 — пишем все три

    assert storage.written == [rec(0), rec(1), rec(2)]
    assert storage.batches == [3]


async def test_programming_errors_not_retried():
    """TypeError (баг в коде, а не сбой диска) не повторяется и не превращается в StorageError."""

    class Broken(FlakyStorage):
        async def _write_batch(self, records: list[dict]) -> None:
            self.batches.append(len(records))
            raise TypeError("not serializable")

    storage = Broken(retries=3, batch_size=1)
    with pytest.raises(TypeError):
        await storage.save(rec(0))
    assert storage.batches == [1]


async def test_flushes_do_not_overlap():
    """Под замком: пока пишется один пакет, второй ждёт — _write_batch никогда не идёт параллельно."""
    active = 0
    max_active = 0

    class Slow(FlakyStorage):
        async def _write_batch(self, records: list[dict]) -> None:
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.01)
            active -= 1
            await super()._write_batch(records)

    storage = Slow(batch_size=1)
    await asyncio.gather(*(storage.save(rec(i)) for i in range(5)))
    await storage.close()

    assert max_active == 1
    assert len(storage.written) == 5


async def test_on_close_called_even_if_flush_fails():
    storage = FlakyStorage(fail_times=10, retries=0, batch_size=100)
    await storage.save(rec(0))
    with pytest.raises(StorageError):
        await storage.close()

    assert storage.on_close_called == 1
    assert storage.closed


async def test_stats_to_dict():
    storage = FlakyStorage(batch_size=2)
    for i in range(4):
        await storage.save(rec(i))
    stats = storage.stats.to_dict()

    assert (stats["saved"], stats["flushes"], stats["errors"]) == (4, 2, 0)
    assert stats["write_time"] >= 0


# ====================================================================== #
# JSONStorage
# ====================================================================== #


async def test_json_one_record_per_line(tmp_path):
    path = tmp_path / "out.jsonl"
    async with JSONStorage(path) as storage:
        for i in range(3):
            await storage.save(rec(i))

    lines = read_lines(path)
    assert len(lines) == 3
    assert [json.loads(line)["url"] for line in lines] == [rec(i)["url"] for i in range(3)]


async def test_json_unicode_not_escaped(tmp_path):
    path = tmp_path / "out.jsonl"
    async with JSONStorage(path) as storage:
        await storage.save(rec(0))

    text = path.read_text(encoding="utf-8")
    assert "Страница 0" in text
    assert "\\u" not in text


async def test_json_appends_between_runs(tmp_path):
    path = tmp_path / "out.jsonl"
    async with JSONStorage(path) as storage:
        await storage.save(rec(0))
    async with JSONStorage(path) as storage:
        await storage.save(rec(1))

    assert len(read_lines(path)) == 2


async def test_json_indent_pretty_and_readable(tmp_path):
    path = tmp_path / "pretty.json"
    async with JSONStorage(path, indent=2) as storage:
        await storage.save(rec(0))
        await storage.save(rec(1))

    text = path.read_text(encoding="utf-8")
    assert '\n  "url"' in text  # отступы на месте
    assert await JSONStorage(path).read_all() == [rec(0), rec(1)]


async def test_json_creates_parent_dirs(tmp_path):
    path = tmp_path / "a" / "b" / "out.jsonl"
    async with JSONStorage(path) as storage:
        await storage.save(rec(0))
    assert path.exists()


async def test_json_read_missing_file(tmp_path):
    assert await JSONStorage(tmp_path / "nope.jsonl").read_all() == []


async def test_json_special_characters(tmp_path):
    record = rec(0, title='Кавычки "x", \\ слэш\nперевод строки\tтаб', text="emoji 🙂")
    path = tmp_path / "out.jsonl"
    async with JSONStorage(path) as storage:
        await storage.save(record)

    assert len(read_lines(path)) == 1  # перевод строки внутри значения экранирован
    assert await JSONStorage(path).read_all() == [record]


# ====================================================================== #
# CSVStorage
# ====================================================================== #


def read_csv_rows(path, encoding="utf-8", delimiter=",") -> list[list[str]]:
    with open(path, encoding=encoding, newline="") as f:
        return list(csv.reader(f, delimiter=delimiter))


async def test_csv_header_from_first_record(tmp_path):
    path = tmp_path / "out.csv"
    async with CSVStorage(path) as storage:
        await storage.save(rec(0))

    rows = read_csv_rows(path)
    assert rows[0] == list(FIELDS)
    assert len(rows) == 2


async def test_csv_header_written_once(tmp_path):
    path = tmp_path / "out.csv"
    async with CSVStorage(path, batch_size=2) as storage:
        for i in range(5):
            await storage.save(rec(i))

    rows = read_csv_rows(path)
    assert len(rows) == 6
    assert sum(row == list(FIELDS) for row in rows) == 1


async def test_csv_special_characters(tmp_path):
    record = rec(0, title='Кавычки "вот", запятая; точка с запятой\nи перевод строки', text="a,b,c\r\nd")
    path = tmp_path / "out.csv"
    async with CSVStorage(path) as storage:
        await storage.save(record)

    assert await CSVStorage(path).read_all() == [record]


async def test_csv_lists_and_dicts_as_json(tmp_path):
    path = tmp_path / "out.csv"
    async with CSVStorage(path) as storage:
        await storage.save(rec(0))

    row = dict(zip(*read_csv_rows(path)))  # заголовок + первая строка → словарь строк
    assert json.loads(row["links"]) == rec(0)["links"]
    assert json.loads(row["metadata"]) == rec(0)["metadata"]
    assert "Описание" in row["metadata"]  # ensure_ascii=False


async def test_csv_none_as_empty(tmp_path):
    path = tmp_path / "out.csv"
    async with CSVStorage(path) as storage:
        await storage.save(rec(0, status_code=None, content_type=None))

    row = dict(zip(*read_csv_rows(path)))
    assert (row["status_code"], row["content_type"]) == ("", "")
    assert (await CSVStorage(path).read_all())[0]["status_code"] is None


@pytest.mark.parametrize("encoding", ["cp1251", "utf-8-sig", "utf-16"])
async def test_csv_encodings(tmp_path, encoding):
    path = tmp_path / "out.csv"
    async with CSVStorage(path, encoding=encoding, batch_size=1) as storage:
        await storage.save(rec(0))
        await storage.save(rec(1))

    raw = path.read_bytes()
    assert "Страница 0" in raw.decode(encoding)
    if encoding == "utf-8-sig":
        assert raw.startswith(b"\xef\xbb\xbf")
        assert raw.count(b"\xef\xbb\xbf") == 1  # BOM один раз, хотя файл открывали дважды
    assert await CSVStorage(path, encoding=encoding).read_all() == [rec(0), rec(1)]


async def test_csv_custom_fields_ignore_extra(tmp_path):
    path = tmp_path / "out.csv"
    async with CSVStorage(path, fields=["url", "status_code"]) as storage:
        await storage.save(rec(0))

    assert read_csv_rows(path) == [["url", "status_code"], [rec(0)["url"], "200"]]
    assert await CSVStorage(path).read_all() == [{"url": rec(0)["url"], "status_code": 200}]


async def test_csv_missing_keys_empty(tmp_path):
    path = tmp_path / "out.csv"
    async with CSVStorage(path, fields=["url", "title"]) as storage:
        await storage.save({"url": "https://a.ru/"})

    assert await CSVStorage(path).read_all() == [{"url": "https://a.ru/", "title": ""}]


async def test_csv_append_uses_existing_header(tmp_path):
    """Второй запуск дописывает в те же колонки, что в заголовке файла, и заголовок не повторяет."""
    path = tmp_path / "out.csv"
    async with CSVStorage(path, fields=["url", "title"]) as storage:
        await storage.save(rec(0))
    async with CSVStorage(path) as storage:  # fields не заданы — берутся из файла, а не из записи
        await storage.save(rec(1))

    rows = read_csv_rows(path)
    assert rows == [["url", "title"], [rec(0)["url"], "Страница 0"], [rec(1)["url"], "Страница 1"]]


async def test_csv_delimiter(tmp_path):
    path = tmp_path / "out.csv"
    async with CSVStorage(path, delimiter=";") as storage:
        await storage.save(rec(0))

    assert read_csv_rows(path, delimiter=";")[0] == list(FIELDS)
    assert await CSVStorage(path, delimiter=";").read_all() == [rec(0)]


async def test_csv_read_missing_file(tmp_path):
    assert await CSVStorage(tmp_path / "nope.csv").read_all() == []


# ====================================================================== #
# SQLiteStorage
# ====================================================================== #


def sqlite_names(path, kind: str) -> set[str]:
    with closing(sqlite3.connect(path)) as db:  # closing: иначе файл БД останется открытым (Windows)
        return {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,))}


async def test_sqlite_init_creates_table_and_indexes(tmp_path):
    path = tmp_path / "crawler.db"
    storage = SQLiteStorage(path)
    await storage.init_db()
    await storage.init_db()  # повторный вызов — без ошибки
    await storage.close()

    assert "pages" in sqlite_names(path, "table")
    assert {"idx_pages_crawled_at", "idx_pages_status_code"} <= sqlite_names(path, "index")


async def test_sqlite_columns(tmp_path):
    path = tmp_path / "crawler.db"
    storage = SQLiteStorage(path)
    await storage.init_db()
    await storage.close()

    with closing(sqlite3.connect(path)) as db:  # closing: иначе файл БД останется открытым (Windows)
        columns = [row[1] for row in db.execute("PRAGMA table_info(pages)")]
    assert columns == ["id", *FIELDS]


async def test_sqlite_custom_table(tmp_path):
    path = tmp_path / "crawler.db"
    async with SQLiteStorage(path, table="quotes") as storage:
        await storage.save(rec(0))

    assert "quotes" in sqlite_names(path, "table")
    assert "idx_quotes_crawled_at" in sqlite_names(path, "index")


async def test_sqlite_lazy_init_and_get(tmp_path):
    storage = SQLiteStorage(tmp_path / "crawler.db", batch_size=1)
    await storage.save(rec(0))  # init_db не вызывали — откроется само

    assert await storage.count() == 1
    assert await storage.get(rec(0)["url"]) == rec(0)
    assert await storage.get("https://site.ru/nope") is None
    await storage.close()


async def test_sqlite_batch_insert_visible_to_other_connection(tmp_path):
    path = tmp_path / "crawler.db"
    storage = SQLiteStorage(path, batch_size=3)
    await storage.init_db()
    await storage.save(rec(0))
    await storage.save(rec(1))

    with closing(sqlite3.connect(path)) as db:  # closing: иначе файл БД останется открытым (Windows)
        assert db.execute("SELECT COUNT(*) FROM pages").fetchone() == (0,)  # ещё в буфере

    await storage.save(rec(2))
    with closing(sqlite3.connect(path)) as db:  # closing: иначе файл БД останется открытым (Windows)
        assert db.execute("SELECT COUNT(*) FROM pages").fetchone() == (3,)  # одним пакетом, закоммичено
    await storage.close()


async def test_sqlite_upsert_same_url(tmp_path):
    path = tmp_path / "crawler.db"
    async with SQLiteStorage(path, batch_size=1) as storage:
        await storage.save(rec(0, title="Старый"))
        await storage.save(rec(0, title="Новый", status_code=304))
        assert await storage.count() == 1
        record = await storage.get(rec(0)["url"])

    assert (record["title"], record["status_code"]) == ("Новый", 304)


async def test_sqlite_fetch_all_order_and_limit(tmp_path):
    async with SQLiteStorage(tmp_path / "crawler.db") as storage:
        for i in range(5):
            await storage.save(rec(i))
        await storage.flush()

        assert [r["url"] for r in await storage.fetch_all()] == [rec(i)["url"] for i in range(5)]
        assert len(await storage.fetch_all(limit=2)) == 2


async def test_sqlite_sql_injection_safe(tmp_path):
    record = rec(0, title="'); DROP TABLE pages; --", url="https://site.ru/?q=1'2\"3")
    async with SQLiteStorage(tmp_path / "crawler.db", batch_size=1) as storage:
        await storage.save(record)
        assert await storage.get(record["url"]) == record


async def test_sqlite_appends_between_runs(tmp_path):
    path = tmp_path / "crawler.db"
    async with SQLiteStorage(path) as storage:
        await storage.save(rec(0))
    async with SQLiteStorage(path) as storage:
        await storage.save(rec(1))
        await storage.flush()
        assert await storage.count() == 2


async def test_sqlite_open_error(tmp_path):
    storage = SQLiteStorage(tmp_path)  # папка вместо файла
    with pytest.raises(StorageError):
        await storage.init_db()
    await storage.close()  # буфер пуст, соединения нет — закрытие без ошибки
