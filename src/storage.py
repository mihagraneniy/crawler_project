# ruff: noqa: F401
# ↑ каркас: часть импортов нужна только в TODO — удалите эти две строки, когда допишете
"""Сохранение результатов обхода: JSON Lines, CSV, SQLite (день 6).

КАРКАС: всё, что помечено TODO, нужно дописать. Готовы сигнатуры, атрибуты, проверки параметров
и статистика; тесты-спецификация лежат в tests/test_storage.py и tests/test_storage_integration.py.
Рекомендуемый порядок: make_record → BufferedStorage → JSONStorage → CSVStorage → SQLiteStorage.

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
    # TODO 1. page = page or {}  — None превращаем в пустой словарь, чтобы дальше не проверять.
    # TODO 2. Вернуть словарь в порядке FIELDS:
    #         "url":          url
    #         "title":        page.get("title") or ""            — у страницы без <title> парсер даёт None/""
    #         "text":         page.get("text") or ""
    #         "links":        list(page.get("links") or [])      — КОПИЯ: запись не должна делить список с page
    #         "metadata":     dict(page.get("metadata") or {})   — тоже копия
    #         "crawled_at":   ISO-строка: (crawled_at or datetime.now(timezone.utc)).isoformat()
    #                         Строка, а не datetime: одинаково ляжет в JSON, CSV и SQLite и отсортируется.
    #                         timezone.utc обязательно — «наивное» время непонятно в каком поясе.
    #         "status_code":  status_code
    #         "content_type": content_type
    # Остальные поля parse_html (images, headings, tables…) в стандартную запись не входят.
    raise NotImplementedError("TODO: make_record")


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
        """Положить запись в буфер; если набралось batch_size — записать пакет."""
        # TODO 1. Если self._closed — raise StorageError("хранилище закрыто", url=str(self.path)).
        #         Тихо терять записи после close() хуже, чем упасть с понятной ошибкой.
        # TODO 2. self._buffer.append(record)
        # TODO 3. Если len(self._buffer) >= self.batch_size — await self.flush().
        #         Ошибку flush НЕ ловим: пусть краулер узнает, что запись не удалась (и залогирует).
        #         Запись при этом уже в буфере и попадёт на диск при следующем flush.
        raise NotImplementedError("TODO: BufferedStorage.save")

    async def flush(self) -> None:
        """Записать весь буфер одним пакетом (с повторами). При неудаче записи остаются в буфере."""
        # TODO 1. async with self._lock:  — всё дальнейшее под замком.
        #         Подумайте: почему недостаточно «забрать буфер до первого await», как в RateLimiter?
        #         (Подсказка: буфер-то заберём атомарно, но два _write_batch всё равно пойдут параллельно.)
        # TODO 2. if not self._buffer: return  — пустой flush ничего не делает (и не считается в stats).
        # TODO 3. records = list(self._buffer)  — снимок того, что пишем.
        #         Буфер пока НЕ очищаем: если запись упадёт, записи должны остаться.
        #         (Пока мы под замком, другие save() могут дописать в self._buffer новые записи — это нормально.)
        # TODO 4. started = time.perf_counter()
        #         await self.retry.execute_with_retry(self._write_attempt, records)
        #         RetryStrategy сама повторит StorageError с паузой и залогирует попытки (логгер retry_strategy);
        #         после последней неудачи она пробросит StorageError — его не ловим, пусть летит в save()/краулер.
        # TODO 5. Успех: del self._buffer[: len(records)]  — удаляем ровно записанные, новые остаются.
        #         self.stats.saved += len(records); self.stats.flushes += 1;
        #         self.stats.write_time += time.perf_counter() - started
        #         logger.debug("%s: записано %s записей", self.path, len(records))
        raise NotImplementedError("TODO: BufferedStorage.flush")

    async def _write_attempt(self, records: list[dict]) -> None:
        """Одна попытка записи пакета: считает ошибки и превращает любые сбои ввода-вывода в StorageError."""
        # TODO 1. try: await self._write_batch(records)
        # TODO 2. except StorageError: self.stats.errors += 1; raise
        # TODO 3. except (OSError, sqlite3.Error, csv.Error) as error:   (import sqlite3 наверху —
        #             aiosqlite бросает исключения стандартного sqlite3)
        #             self.stats.errors += 1
        #             raise StorageError(f"Ошибка записи в {self.path}: {error}", url=str(self.path)) from error
        #         Почему не except Exception: TypeError/ValueError от несериализуемых данных — ошибка
        #         в коде, повторять её бессмысленно. Пусть летит как есть (RetryStrategy не будет повторять
        #         то, чего нет в retry_on).
        raise NotImplementedError("TODO: BufferedStorage._write_attempt")

    async def close(self) -> None:
        """Записать остатки буфера и освободить ресурсы. Повторный вызов ничего не делает."""
        # TODO 1. if self._closed: return
        # TODO 2. try: await self.flush()
        #         finally: self._closed = True; await self._on_close()
        #         finally — чтобы соединение с БД закрылось даже при ошибке flush (а ошибка улетела наверх).
        raise NotImplementedError("TODO: BufferedStorage.close")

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
        # TODO 1. Собрать ВЕСЬ пакет в одну строку заранее (сериализация — до открытия файла:
        #         если запись не сериализуется, файл останется нетронутым):
        #         text = "".join(json.dumps(r, ensure_ascii=False, indent=self.indent) + "\n" for r in records)
        #         ensure_ascii=False — кириллица пишется как есть, а не "Пр…".
        # TODO 2. self.path.parent.mkdir(parents=True, exist_ok=True)  — создать папку, если её нет.
        # TODO 3. async with aiofiles.open(self.path, "a", encoding=self.encoding) as f:
        #             await f.write(text)
        #         Используйте именно self.path (а не сохранённую где-то копию): тест чинит путь после ошибки.
        #         Один write на пакет — в этом и смысл буферизации.
        raise NotImplementedError("TODO: JSONStorage._write_batch")

    async def read_all(self) -> list[dict]:
        """Прочитать все записи из файла (и компактного, и с отступами). Нет файла — []."""
        # TODO 1. Если файла нет — return [].
        # TODO 2. async with aiofiles.open(self.path, encoding=self.encoding) as f: text = await f.read()
        # TODO 3. Разобрать подряд идущие JSON-объекты. При indent запись занимает несколько строк,
        #         поэтому splitlines не подойдёт — используйте json.JSONDecoder().raw_decode:
        #             decoder = json.JSONDecoder(); records = []; pos = 0
        #             while True:
        #                 пропустить пробелы и переводы строк (while pos < len(text) and text[pos].isspace())
        #                 если pos == len(text) — break
        #                 record, pos = decoder.raw_decode(text, pos)   — возвращает объект и позицию конца
        #                 records.append(record)
        #         Битый хвост (краулер упал на середине записи) — json.JSONDecodeError; можно залогировать
        #         warning и вернуть то, что успели прочитать.
        raise NotImplementedError("TODO: JSONStorage.read_all")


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
        # TODO 1. Узнать, новый ли файл: new_file = not self.path.exists() or self.path.stat().st_size == 0
        # TODO 2. Определить колонки (только один раз — потом self.fields уже заполнен):
        #         - если self.fields задан — используем его;
        #         - иначе, если файл НЕ новый — прочитать первую строку файла и взять колонки из неё:
        #               async with aiofiles.open(self.path, encoding=self.encoding, newline="") as f:
        #                   header_line = await f.readline()
        #               self.fields = next(csv.reader([header_line], delimiter=self.delimiter))
        #           (с encoding="utf-8-sig" BOM при чтении съедается сам);
        #         - иначе — self.fields = list(records[0].keys())  — автозаголовки по первой записи.
        # TODO 3. Собрать текст в памяти:
        #         buf = io.StringIO()
        #         writer = csv.DictWriter(buf, fieldnames=self.fields, delimiter=self.delimiter,
        #                                 extrasaction="ignore", lineterminator="\n")
        #             extrasaction="ignore" — лишние ключи записи молча пропускаются (по умолчанию — ValueError);
        #             отсутствующие ключи DictWriter сам заполнит пустой строкой (restval="").
        #         if new_file: writer.writeheader()
        #         for record in records: writer.writerow(self._to_row(record))
        # TODO 4. self.path.parent.mkdir(parents=True, exist_ok=True)
        #         async with aiofiles.open(self.path, "a", encoding=self.encoding, newline="") as f:
        #             await f.write(buf.getvalue())
        #         newline="" обязательно: иначе на Windows "\n" внутри ячеек и между строками
        #         превратится в "\r\n", и при чтении появятся лишние пустые строки.
        #         BOM (utf-8-sig, utf-16) при дозаписи не задвоится: если файл открыт в режиме "a"
        #         и он не пуст, Python сам не пишет BOM повторно (тест test_csv_encodings это проверяет).
        raise NotImplementedError("TODO: CSVStorage._write_batch")

    @staticmethod
    def _to_row(record: dict) -> dict:
        """Подготовить запись к CSV: списки и словари → JSON-строка, None → пустая строка."""
        # TODO: вернуть новый словарь:
        #       значение list/dict → json.dumps(value, ensure_ascii=False)
        #       None → ""
        #       остальное — как есть (csv сам вызовет str())
        raise NotImplementedError("TODO: CSVStorage._to_row")

    async def read_all(self) -> list[dict]:
        """Прочитать записи обратно: links/metadata → list/dict, status_code → int. Нет файла — []."""
        # TODO 1. Нет файла — [].
        # TODO 2. async with aiofiles.open(self.path, encoding=self.encoding, newline="") as f: text = await f.read()
        # TODO 3. reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=self.delimiter)
        #         Для каждой строки row (dict строк):
        #           - поля из JSON_FIELDS, если есть и не пустые → json.loads(...)
        #           - "status_code", если есть: int(...) если не пусто, иначе None
        #           - остальное — строки как есть
        #         Вернуть список словарей.
        raise NotImplementedError("TODO: CSVStorage.read_all")


# ---------------------------------------------------------------------- #
# SQLite
# ---------------------------------------------------------------------- #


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
        # TODO 1. if self._db is not None: return
        # TODO 2. try:
        #             self.path.parent.mkdir(parents=True, exist_ok=True)
        #             db = await aiosqlite.connect(self.path)
        #             await db.execute("PRAGMA journal_mode=WAL")  — читатели не мешают писателю
        #             await db.execute(f"CREATE TABLE IF NOT EXISTS {self.table} (... схема из docstring ...)")
        #             for column in ("crawled_at", "status_code"):
        #                 await db.execute(
        #                     f"CREATE INDEX IF NOT EXISTS idx_{self.table}_{column} ON {self.table}({column})"
        #                 )
        #             await db.commit()
        #         except (OSError, sqlite3.Error) as error:
        #             (если db успели открыть — закрыть его)
        #             message = f"Не удалось открыть БД {self.path}: {error}"
        #             raise StorageError(message, url=str(self.path)) from error
        #         self._db = db   — присваиваем только после успеха
        #         IF NOT EXISTS — чтобы второй запуск краулера дописывал в существующую БД.
        raise NotImplementedError("TODO: SQLiteStorage.init_db")

    async def _write_batch(self, records: list[dict]) -> None:
        # TODO 1. await self.init_db()  — ленивое открытие: можно не вызывать init_db руками.
        # TODO 2. rows = [(r.get("url"), r.get("title"), r.get("text"),
        #                 json.dumps(r.get("links") or [], ensure_ascii=False),
        #                 json.dumps(r.get("metadata") or {}, ensure_ascii=False),
        #                 r.get("crawled_at"), r.get("status_code"), r.get("content_type")) for r in records]
        # TODO 3. Один executemany + один commit на весь пакет (в этом выигрыш batch-вставки:
        #         100 INSERT с commit после каждого — 100 записей журнала на диск, а тут одна транзакция):
        #         await self._db.executemany(
        #             f"INSERT INTO {self.table} "
        #             "(url, title, text, links, metadata, crawled_at, status_code, content_type) "
        #             "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        #             "ON CONFLICT(url) DO UPDATE SET title=excluded.title, text=excluded.text, "
        #             "links=excluded.links, metadata=excluded.metadata, crawled_at=excluded.crawled_at, "
        #             "status_code=excluded.status_code, content_type=excluded.content_type",
        #             rows,
        #         )
        #         await self._db.commit()
        #         Значения — ТОЛЬКО через ?, никогда через f-строку:
        #         иначе кавычка в title сломает запрос (а это уже SQL-инъекция).
        #         Если commit упал — await self._db.rollback() перед тем, как пробросить ошибку
        #         (её превратит в StorageError _write_attempt).
        raise NotImplementedError("TODO: SQLiteStorage._write_batch")

    async def _on_close(self) -> None:
        # TODO: если self._db не None — await self._db.close(); self._db = None
        raise NotImplementedError("TODO: SQLiteStorage._on_close")

    # ------------------------------ чтение ------------------------------ #

    async def count(self) -> int:
        """Сколько строк в таблице (записанных; буфер не считается)."""
        # TODO: await self.init_db(); async with self._db.execute(f"SELECT COUNT(*) FROM {self.table}") as cur:
        #       (row,) = await cur.fetchone(); return row
        raise NotImplementedError("TODO: SQLiteStorage.count")

    async def get(self, url: str) -> Optional[dict]:
        """Запись по url (в формате FIELDS, links/metadata — list/dict) или None."""
        # TODO: SELECT url, title, text, links, metadata, crawled_at, status_code, content_type
        #       FROM <table> WHERE url = ?   — url через плейсхолдер!
        #       Нет строки — None; есть — self._row_to_record(row).
        raise NotImplementedError("TODO: SQLiteStorage.get")

    async def fetch_all(self, limit: Optional[int] = None) -> list[dict]:
        """Все записи в порядке вставки (ORDER BY id); limit — не больше limit штук."""
        # TODO: тот же SELECT, но ORDER BY id и, если limit задан, " LIMIT ?" с параметром (limit,).
        #       Вернуть [self._row_to_record(row) for row in rows].
        raise NotImplementedError("TODO: SQLiteStorage.fetch_all")

    @staticmethod
    def _row_to_record(row: Any) -> dict:
        """Кортеж столбцов (в порядке FIELDS) → словарь; links/metadata — из JSON."""
        # TODO: record = dict(zip(FIELDS, row)); для JSON_FIELDS — json.loads(record[name]) если не None.
        raise NotImplementedError("TODO: SQLiteStorage._row_to_record")
