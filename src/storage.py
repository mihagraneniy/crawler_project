"""Сохранение результатов обхода: JSON Lines, CSV, SQLite (день 6).

Устройство:
    DataStorage (ABC)       интерфейс для краулера: save(record), flush(), close(), async with
    └── BufferedStorage     буфер + пакетная запись + повторы через RetryStrategy + статистика
        ├── JSONStorage     JSON Lines: одна запись = одна строка (или блок с отступами при indent)
        ├── CSVStorage      заголовки по первой записи, кодировка, разделитель, спецсимволы
        └── SQLiteStorage   aiosqlite: таблица, индексы, executemany, upsert по url

Почему не обычный open(): запись на диск блокирует поток, а с ним и event loop — пока пишется
файл, стоят все воркеры. aiofiles и aiosqlite выполняют блокирующие вызовы в отдельном потоке,
а корутина в это время ждёт через await.

Стандартная запись (make_record) — словарь с ключами FIELDS:
    {"url", "title", "text", "links", "metadata", "crawled_at", "status_code", "content_type"}
"""

import asyncio
import csv
import io
import json
import logging
import sqlite3
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Union

import aiofiles
import aiosqlite

from errors import StorageError
from retry_strategy import RetryStrategy

logger = logging.getLogger(__name__)

PathLike = Union[str, Path]

# порядок ключей стандартной записи; он же — колонки CSV по умолчанию и столбцы таблицы SQLite
FIELDS = ("url", "title", "text", "links", "metadata", "crawled_at", "status_code", "content_type")
# поля со списками/словарями: в CSV и SQLite хранятся JSON-строкой
JSON_FIELDS = ("links", "metadata")


# ---------------------------------------------------------------------- #
# Стандартная запись
# ---------------------------------------------------------------------- #


def make_record(
    url: str,
    page: Optional[dict],
    *,
    status_code: Optional[int] = None,
    content_type: Optional[str] = None,
    crawled_at: Optional[datetime] = None,
) -> dict:
    """Собрать стандартную запись из результата HTMLParser.parse_html и данных ответа.

    :param url:          адрес страницы
    :param page:         результат парсинга ({"title", "text", "links", "metadata", ...}) или None
    :param status_code:  HTTP-статус (FetchResult.status)
    :param content_type: тип содержимого без параметров, например "text/html" (FetchResult.content_type)
    :param crawled_at:   момент загрузки; None — сейчас (UTC)
    :return: словарь ровно с ключами FIELDS в этом порядке
    """
    page = page or {}
    return {
        "url": url,
        "title": page.get("title") or "",
        "text": page.get("text") or "",
        # копии: запись не должна делить изменяемые объекты со страницей
        "links": list(page.get("links") or []),
        "metadata": dict(page.get("metadata") or {}),
        # ISO-строка с часовым поясом: одинаково ложится в JSON, CSV и SQLite и сортируется как время
        "crawled_at": (crawled_at or datetime.now(timezone.utc)).isoformat(),
        "status_code": status_code,
        "content_type": content_type,
    }


# ---------------------------------------------------------------------- #
# Интерфейс
# ---------------------------------------------------------------------- #


class DataStorage(ABC):
    """Интерфейс хранилища для AsyncCrawler(storage=...).

    Краулер вызывает save() после каждой успешной страницы, flush() в конце crawl()
    и close() в AsyncCrawler.close(). @abstractmethod не даст создать подкласс, в котором
    забыли написать save или close: TypeError при создании объекта.
    """

    @abstractmethod
    async def save(self, record: dict) -> None:
        """Сохранить одну запись (можно в буфер — тогда она попадёт на диск при flush)."""

    async def flush(self) -> None:  # noqa: B027 — не абстрактный: у небуферизованного хранилища flush не нужен
        """Записать всё накопленное. По умолчанию ничего не делает."""

    @abstractmethod
    async def close(self) -> None:
        """Записать остатки и освободить ресурсы (файл, соединение с БД). Повторный вызов — без ошибки."""

    async def __aenter__(self) -> "DataStorage":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.close()


# ---------------------------------------------------------------------- #
# Буфер + пакетная запись + повторы
# ---------------------------------------------------------------------- #


@dataclass
class StorageStats:
    """Статистика хранилища."""

    saved: int = 0  # записей, которые реально записаны на диск / в БД
    flushes: int = 0  # успешных пакетных записей
    errors: int = 0  # неудачных попыток записи (каждая попытка, включая повторы)
    write_time: float = 0.0  # секунды на успешные пакетные записи

    def to_dict(self) -> dict:
        return asdict(self)


class BufferedStorage(DataStorage):
    """Общая часть файловых хранилищ: буфер, пакетная запись, повторы, статистика.

    save() кладёт запись в буфер; когда в нём batch_size записей — flush() пишет их ОДНИМ
    вызовом _write_batch (одно открытие файла / одна транзакция вместо batch_size штук).
    Подклассу остаётся реализовать только _write_batch (и при необходимости _on_close).

    Целостность: записи удаляются из буфера только после успешной записи. Если _write_batch
    упал и повторы не помогли — записи остаются в буфере, flush() бросает StorageError,
    и следующий flush()/close() попробует записать их снова. Ничего не теряется и не дублируется.
    """

    def __init__(
        self,
        path: PathLike,
        *,
        batch_size: int = 50,
        retries: int = 2,
        retry_delay: float = 0.1,
    ) -> None:
        """
        :param path:        файл (или файл БД) для записи
        :param batch_size:  сколько записей копить до записи на диск (1 — писать сразу)
        :param retries:     сколько раз повторить неудачную запись пакета
        :param retry_delay: пауза перед первым повтором, с (дальше удваивается)
        """
        if batch_size < 1:
            raise ValueError("batch_size должен быть больше 0")
        if retries < 0:
            raise ValueError("retries не может быть отрицательным")
        if retry_delay < 0:
            raise ValueError("retry_delay не может быть отрицательным")

        self.path = Path(path)
        self.batch_size = batch_size
        self._buffer: list[dict] = []
        # Lock нужен: внутри flush есть await (запись в файл). Без замка два воркера могут
        # одновременно писать в один файл — строки перемешаются, а SQLite скажет "database is locked".
        self._lock = asyncio.Lock()
        self._closed = False
        # повторяем только StorageError: ошибки в нашем коде (TypeError и т. п.) повторять бесполезно
        self.retry = RetryStrategy(max_retries=retries, base_delay=retry_delay, retry_on=[StorageError])
        self.stats = StorageStats()

    @property
    def pending(self) -> int:
        """Сколько записей ждут в буфере."""
        return len(self._buffer)

    @property
    def closed(self) -> bool:
        return self._closed

    async def save(self, record: dict) -> None:
        """Положить запись в буфер; если набралось batch_size — записать пакет.

        :raises StorageError: хранилище закрыто или запись пакета не удалась (запись при этом
            остаётся в буфере и уйдёт со следующим flush)
        """
        if self._closed:
            raise StorageError("хранилище закрыто", url=str(self.path))
        self._buffer.append(record)
        if len(self._buffer) >= self.batch_size:
            await self.flush()

    async def flush(self) -> None:
        """Записать весь буфер одним пакетом (с повторами). При неудаче записи остаются в буфере."""
        # Под замком: забрать буфер атомарно мало — два _write_batch всё равно пошли бы параллельно
        # в один файл. С замком второй flush дождётся первого и запишет то, что накопилось после.
        async with self._lock:
            if not self._buffer:
                return
            # снимок; буфер не очищаем до успешной записи. Пока мы ждём записи, другие save()
            # могут дописать в self._buffer новые записи — они останутся там после del ниже.
            records = list(self._buffer)
            started = time.perf_counter()
            await self.retry.execute_with_retry(self._write_attempt, records)
            del self._buffer[: len(records)]
            self.stats.saved += len(records)
            self.stats.flushes += 1
            self.stats.write_time += time.perf_counter() - started
            logger.debug("%s: записано %s записей", self.path, len(records))

    async def _write_attempt(self, records: list[dict]) -> None:
        """Одна попытка записи пакета: считает ошибки и превращает сбои ввода-вывода в StorageError."""
        try:
            await self._write_batch(records)
        except StorageError:
            self.stats.errors += 1
            raise
        except (OSError, sqlite3.Error, csv.Error) as error:
            # TypeError/ValueError (несериализуемые данные) сюда не попадают: это ошибка в коде,
            # повторять её бессмысленно — пусть летит как есть
            self.stats.errors += 1
            raise StorageError(f"Ошибка записи в {self.path}: {error}", url=str(self.path)) from error

    async def close(self) -> None:
        """Записать остатки буфера и освободить ресурсы. Повторный вызов ничего не делает."""
        if self._closed:
            return
        try:
            await self.flush()
        finally:
            # и при ошибке flush: соединение с БД / файл должны закрыться, ошибка — улететь наверх
            self._closed = True
            await self._on_close()

    @abstractmethod
    async def _write_batch(self, records: list[dict]) -> None:
        """Записать пакет записей (реализуют подклассы). Бросает OSError/sqlite3.Error/StorageError."""

    async def _on_close(self) -> None:  # noqa: B027 — крючок: подкласс переопределяет при необходимости
        """Освободить ресурсы после последнего flush (SQLiteStorage закрывает соединение)."""


# ---------------------------------------------------------------------- #
# JSON
# ---------------------------------------------------------------------- #


class JSONStorage(BufferedStorage):
    """JSON Lines: каждая запись — отдельная строка JSON, файл дописывается (режим "a").

    Почему не один большой массив [...]: массив нельзя дописать в конец — его пришлось бы
    переписывать целиком, а при падении краулера посередине файл остался бы битым.
    В JSON Lines падение стоит максимум последней строки, а файл можно читать построчно.

    indent=None — компактно, строго одна запись на строку (формат .jsonl).
    indent=2   — «красиво»: каждая запись — блок с отступами, блоки идут друг за другом.
                 Это уже не строгий JSON Lines, но read_all() читает оба варианта.
    """

    def __init__(self, path: PathLike, *, indent: Optional[int] = None, encoding: str = "utf-8", **kwargs: Any):
        super().__init__(path, **kwargs)
        self.indent = indent
        self.encoding = encoding

    async def _write_batch(self, records: list[dict]) -> None:
        # сериализуем до открытия файла: если запись не сериализуется, файл останется нетронутым
        text = "".join(json.dumps(record, ensure_ascii=False, indent=self.indent) + "\n" for record in records)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        async with aiofiles.open(self.path, "a", encoding=self.encoding) as f:
            await f.write(text)  # один write на пакет — в этом смысл буферизации

    async def read_all(self) -> list[dict]:
        """Прочитать все записи из файла (и компактного, и с отступами). Нет файла — []."""
        if not self.path.exists():
            return []
        async with aiofiles.open(self.path, encoding=self.encoding) as f:
            text = await f.read()

        # при indent запись занимает несколько строк — splitlines не подойдёт;
        # raw_decode разбирает один объект с позиции pos и сообщает, где он кончился
        decoder = json.JSONDecoder()
        records: list[dict] = []
        pos = 0
        while True:
            while pos < len(text) and text[pos].isspace():
                pos += 1
            if pos == len(text):
                break
            try:
                record, pos = decoder.raw_decode(text, pos)
            except json.JSONDecodeError as error:  # битый хвост: краулер упал посреди записи
                logger.warning("%s: повреждённая запись (позиция %s): %s", self.path, pos, error)
                break
            records.append(record)
        return records


# ---------------------------------------------------------------------- #
# CSV
# ---------------------------------------------------------------------- #


class CSVStorage(BufferedStorage):
    """CSV с автоматическими заголовками.

    Колонки: fields, если переданы; иначе — ключи первой записи. Если файл уже существует и не пуст,
    колонки берутся из его заголовка (дописываем в те же колонки, заголовок второй раз не пишем).
    Списки и словари (links, metadata) пишутся JSON-строкой в ячейке.
    Кавычки, разделители и переводы строк внутри значений экранирует модуль csv — руками не трогаем.

    encoding: "utf-8" по умолчанию; "utf-8-sig" — с BOM, чтобы Excel сам понял кодировку;
    "cp1251" — для старых программ под Windows.
    """

    def __init__(
        self,
        path: PathLike,
        *,
        fields: Optional[list[str]] = None,
        encoding: str = "utf-8",
        delimiter: str = ",",
        **kwargs: Any,
    ):
        super().__init__(path, **kwargs)
        self.fields: Optional[list[str]] = list(fields) if fields else None
        self.encoding = encoding
        self.delimiter = delimiter

    async def _write_batch(self, records: list[dict]) -> None:
        new_file = not self.path.exists() or self.path.stat().st_size == 0

        if self.fields is None:
            if not new_file:
                # дописываем в существующий файл — в его колонки
                async with aiofiles.open(self.path, encoding=self.encoding, newline="") as f:
                    header_line = await f.readline()
                header = next(csv.reader([header_line], delimiter=self.delimiter), [])
                self.fields = header or list(records[0])
            else:
                self.fields = list(records[0])  # автозаголовки по первой записи

        buf = io.StringIO()
        # extrasaction="ignore" — лишние ключи пропускаются; отсутствующие DictWriter заполнит "" (restval)
        writer = csv.DictWriter(
            buf, fieldnames=list(self.fields), delimiter=self.delimiter, extrasaction="ignore", lineterminator="\n"
        )
        if new_file:
            writer.writeheader()
        for record in records:
            writer.writerow(self._to_row(record))

        self.path.parent.mkdir(parents=True, exist_ok=True)
        # newline="" — иначе на Windows "\n" внутри ячеек и между строками превратится в "\r\n".
        # BOM (utf-8-sig, utf-16) при дозаписи не задвоится: в режиме "a" у непустого файла
        # Python сам не пишет BOM повторно.
        async with aiofiles.open(self.path, "a", encoding=self.encoding, newline="") as f:
            await f.write(buf.getvalue())

    @staticmethod
    def _to_row(record: dict) -> dict:
        """Подготовить запись к CSV: списки и словари → JSON-строка, None → пустая строка."""
        row: dict = {}
        for key, value in record.items():
            if isinstance(value, (list, dict)):
                row[key] = json.dumps(value, ensure_ascii=False)
            elif value is None:
                row[key] = ""
            else:
                row[key] = value
        return row

    async def read_all(self) -> list[dict]:
        """Прочитать записи обратно: links/metadata → list/dict, status_code → int. Нет файла — []."""
        if not self.path.exists():
            return []
        async with aiofiles.open(self.path, encoding=self.encoding, newline="") as f:
            text = await f.read()

        records: list[dict] = []
        for row in csv.DictReader(io.StringIO(text, newline=""), delimiter=self.delimiter):
            record: dict = dict(row)
            for name in JSON_FIELDS:
                if record.get(name):
                    record[name] = json.loads(record[name])
            if "status_code" in record:
                record["status_code"] = int(record["status_code"]) if record["status_code"] else None
            records.append(record)
        return records


# ---------------------------------------------------------------------- #
# SQLite
# ---------------------------------------------------------------------- #

_SELECT_COLUMNS = ", ".join(FIELDS)


class SQLiteStorage(BufferedStorage):
    """SQLite через aiosqlite: одна таблица, индексы, пакетная вставка executemany.

    Схема (table="pages" по умолчанию):
        id           INTEGER PRIMARY KEY AUTOINCREMENT
        url          TEXT NOT NULL UNIQUE      — UNIQUE сам создаёт индекс по url
        title        TEXT
        text         TEXT
        links        TEXT                      — JSON-строка
        metadata     TEXT                      — JSON-строка
        crawled_at   TEXT                      — ISO-строка, сортируется как время
        status_code  INTEGER
        content_type TEXT
    Индексы: idx_<table>_crawled_at, idx_<table>_status_code.

    Повторное сохранение того же url ОБНОВЛЯЕТ строку (upsert), а не падает на UNIQUE и не плодит дубли.
    """

    def __init__(self, path: PathLike, *, table: str = "pages", **kwargs: Any):
        super().__init__(path, **kwargs)
        # имя таблицы подставляется в SQL строкой (плейсхолдер ? для имён не работает),
        # поэтому пропускаем только «нормальные» имена — защита от SQL-инъекции
        if not table.isidentifier():
            raise ValueError(f"недопустимое имя таблицы: {table!r}")
        self.table = table
        self._db: Optional[aiosqlite.Connection] = None

    async def init_db(self) -> None:
        """Открыть соединение, создать таблицу и индексы (если их нет). Повторный вызов ничего не делает."""
        if self._db is not None:
            return
        db: Optional[aiosqlite.Connection] = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = await aiosqlite.connect(self.path)
            await db.execute("PRAGMA journal_mode=WAL")  # читатели не мешают писателю
            await db.execute(
                f"CREATE TABLE IF NOT EXISTS {self.table} ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "url TEXT NOT NULL UNIQUE, "
                "title TEXT, "
                "text TEXT, "
                "links TEXT, "
                "metadata TEXT, "
                "crawled_at TEXT, "
                "status_code INTEGER, "
                "content_type TEXT)"
            )
            for column in ("crawled_at", "status_code"):
                await db.execute(f"CREATE INDEX IF NOT EXISTS idx_{self.table}_{column} ON {self.table}({column})")
            await db.commit()
        except (OSError, sqlite3.Error) as error:
            if db is not None:
                await db.close()
            message = f"Не удалось открыть БД {self.path}: {error}"
            raise StorageError(message, url=str(self.path)) from error
        self._db = db  # только после успеха

    async def _connection(self) -> aiosqlite.Connection:
        await self.init_db()
        assert self._db is not None
        return self._db

    async def _write_batch(self, records: list[dict]) -> None:
        db = await self._connection()  # ленивое открытие: init_db можно не вызывать руками
        rows = [
            (
                r.get("url"),
                r.get("title"),
                r.get("text"),
                json.dumps(r.get("links") or [], ensure_ascii=False),
                json.dumps(r.get("metadata") or {}, ensure_ascii=False),
                r.get("crawled_at"),
                r.get("status_code"),
                r.get("content_type"),
            )
            for r in records
        ]
        try:
            # один executemany + один commit на пакет: одна транзакция вместо len(records)
            # значения — только через ?, никогда f-строкой (кавычка в title сломала бы запрос)
            await db.executemany(
                f"INSERT INTO {self.table} ({_SELECT_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(url) DO UPDATE SET title=excluded.title, text=excluded.text, "
                "links=excluded.links, metadata=excluded.metadata, crawled_at=excluded.crawled_at, "
                "status_code=excluded.status_code, content_type=excluded.content_type",
                rows,
            )
            await db.commit()
        except sqlite3.Error:
            await db.rollback()
            raise

    async def _on_close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    # ------------------------------ чтение ------------------------------ #

    async def count(self) -> int:
        """Сколько строк в таблице (записанных; буфер не считается)."""
        db = await self._connection()
        async with db.execute(f"SELECT COUNT(*) FROM {self.table}") as cursor:
            row = await cursor.fetchone()
        return int(row[0]) if row else 0

    async def get(self, url: str) -> Optional[dict]:
        """Запись по url (в формате FIELDS, links/metadata — list/dict) или None."""
        db = await self._connection()
        async with db.execute(f"SELECT {_SELECT_COLUMNS} FROM {self.table} WHERE url = ?", (url,)) as cursor:
            row = await cursor.fetchone()
        return self._row_to_record(row) if row else None

    async def fetch_all(self, limit: Optional[int] = None) -> list[dict]:
        """Все записи в порядке вставки (ORDER BY id); limit — не больше limit штук."""
        db = await self._connection()
        sql = f"SELECT {_SELECT_COLUMNS} FROM {self.table} ORDER BY id"
        params: tuple = ()
        if limit is not None:
            sql += " LIMIT ?"
            params = (limit,)
        async with db.execute(sql, params) as cursor:
            rows = await cursor.fetchall()
        return [self._row_to_record(row) for row in rows]

    @staticmethod
    def _row_to_record(row: Any) -> dict:
        """Кортеж столбцов (в порядке FIELDS) → словарь; links/metadata — из JSON."""
        record = dict(zip(FIELDS, row))
        for name in JSON_FIELDS:
            if record[name] is not None:
                record[name] = json.loads(record[name])
        return record
