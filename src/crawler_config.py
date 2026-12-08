# ruff: noqa: F401
# ↑ каркас: часть импортов нужна только в TODO — удалите эти две строки, когда допишете
"""Конфигурация краулера: dataclass-ы, загрузка из YAML/JSON, наложение параметров CLI (день 7).

КАРКАС: всё, что помечено TODO, нужно дописать. Спецификация — tests/test_crawler_config.py.
Пример файла с описанием всех полей — config.example.yaml в корне проекта.

Приоритет настроек: значения по умолчанию (dataclass) < файл конфигурации < параметры командной строки.
"""

import json
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Optional, Union

import yaml

from storage import CSVStorage, DataStorage, JSONStorage, SQLiteStorage

STORAGE_TYPES = ("json", "csv", "sqlite")
# расширение файла → тип хранилища (для --output results.json и storage.path без type)
STORAGE_BY_SUFFIX = {".json": "json", ".jsonl": "json", ".csv": "csv", ".db": "sqlite", ".sqlite": "sqlite"}
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


@dataclass
class StorageConfig:
    """Куда сохранять страницы. type=None и path=None — не сохранять."""

    type: Optional[str] = None  # "json" | "csv" | "sqlite"; None — определить по расширению path
    path: Optional[str] = None
    batch_size: int = 50
    encoding: str = "utf-8"  # для CSV (utf-8-sig — для Excel)


@dataclass
class LoggingConfig:
    level: str = "INFO"  # уровень консоли
    file: Optional[str] = None  # файл лога; None — только консоль
    file_level: str = "DEBUG"  # уровень файла (обычно подробнее консоли)
    max_bytes: int = 1_000_000  # размер файла до ротации
    backup_count: int = 3  # сколько старых файлов хранить (crawler.log.1, .2, .3)
    console: bool = True


@dataclass
class CrawlerConfig:
    """Все настройки AdvancedCrawler. Имена полей совпадают с ключами YAML/JSON."""

    start_urls: list[str] = field(default_factory=list)
    sitemaps: list[str] = field(default_factory=list)  # адреса sitemap.xml — источник URL
    use_sitemap: bool = False  # True — найти sitemap стартовых сайтов самому (robots.txt / /sitemap.xml)

    max_pages: int = 100
    max_depth: int = 2
    max_concurrent: int = 10
    per_domain: Optional[int] = None

    rate_limit: Optional[float] = None  # запросов в секунду к домену (requests_per_second)
    min_delay: float = 0.0
    jitter: float = 0.0
    respect_robots: bool = False
    user_agent: Optional[str] = None

    max_retries: int = 0
    timeout: Optional[float] = None  # общий таймаут запроса, с (total_timeout)

    same_domain_only: bool = True
    include_patterns: list[str] = field(default_factory=list)
    exclude_patterns: list[str] = field(default_factory=list)

    storage: StorageConfig = field(default_factory=StorageConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)

    progress: bool = True  # прогресс-бар в консоли
    report_html: Optional[str] = None  # куда сохранить HTML-отчёт после обхода
    report_json: Optional[str] = None  # куда сохранить статистику в JSON

    def validate(self) -> None:
        """Проверить значения; при ошибке — ValueError с именем поля в тексте."""
        # TODO: проверки (в сообщении обязательно имя поля — тесты ищут его через match=):
        #   max_pages >= 1, max_depth >= 0, max_concurrent >= 1, per_domain is None или >= 1,
        #   rate_limit is None или > 0, min_delay >= 0, jitter >= 0, max_retries >= 0,
        #   timeout is None или > 0,
        #   storage.type is None или in STORAGE_TYPES; storage.batch_size >= 1;
        #   если storage.type задан, а storage.path нет — ошибка "storage.path";
        #   если path задан без type и расширение не из STORAGE_BY_SUFFIX — ошибка "storage.type";
        #   logging.level и logging.file_level (upper()) in LOG_LEVELS;
        #   каждый URL в start_urls и sitemaps начинается с http:// или https:// — иначе ошибка "start_urls"/"sitemaps";
        #   regex в include_patterns/exclude_patterns компилируется (re.compile) — иначе ошибка с именем поля.
        raise NotImplementedError("TODO: CrawlerConfig.validate")

    @classmethod
    def from_dict(cls, data: dict) -> "CrawlerConfig":
        """Собрать конфиг из словаря (содержимое YAML/JSON) и проверить его.

        Неизвестные ключи — ValueError со списком (опечатка "max_page" не должна молча игнорироваться).
        """
        # TODO 1. known = {f.name for f in fields(cls)}; unknown = set(data) - known
        #         если unknown — ValueError(f"Неизвестные параметры: {sorted(unknown)}")
        # TODO 2. data = dict(data); вложенные секции:
        #         data["storage"] = StorageConfig(**data["storage"]) если там dict (неизвестные ключи внутри —
        #         тоже ValueError: поймайте TypeError от конструктора и превратите в ValueError с "storage");
        #         так же для "logging".
        # TODO 3. Списки: start_urls / sitemaps / include_patterns / exclude_patterns — в YAML можно написать
        #         одну строку вместо списка ("start_urls: https://a.ru") — превратите строку в [строку].
        # TODO 4. config = cls(**data); config.validate(); return config
        raise NotImplementedError("TODO: CrawlerConfig.from_dict")

    def to_dict(self) -> dict:
        return asdict(self)

    def with_overrides(self, **overrides: Any) -> "CrawlerConfig":
        """Новый конфиг: поля из overrides со значением не None заменяют текущие (параметры CLI поверх файла).

        Ключи "storage" и "logging" могут быть словарями — тогда заменяются только переданные в них поля:
        with_overrides(storage={"path": "out.csv"}) не сбрасывает batch_size.
        Неизвестный ключ — ValueError. Результат проверяется validate(). Исходный конфиг не меняется.
        """
        # TODO 1. Отбросить пары со значением None (параметр CLI не указан → берём из файла).
        #         Только на верхнем уровне: внутри storage={"path": ..., "type": None} None — осознанный сброс типа.
        # TODO 2. Неизвестные ключи → ValueError (как в from_dict).
        # TODO 3. Для "storage"/"logging" со значением dict:
        #         replace(self.storage, **value) / replace(self.logging, **value)
        #         (неизвестный ключ внутри → TypeError от replace → превратить в ValueError).
        # TODO 4. new = replace(self, **changes); new.validate(); return new
        #         dataclasses.replace создаёт КОПИЮ — исходный объект не меняется (тест это проверяет).
        #         Внимание: списки replace не копирует — если меняете списки на месте, скопируйте их.
        raise NotImplementedError("TODO: CrawlerConfig.with_overrides")


def load_config(path: Union[str, Path]) -> CrawlerConfig:
    """Прочитать YAML (.yaml/.yml) или JSON (.json) и собрать CrawlerConfig.

    :raises FileNotFoundError: файла нет
    :raises ValueError: неизвестное расширение, синтаксическая ошибка, корень — не словарь, неверные значения
    """
    # TODO 1. path = Path(path); text = path.read_text(encoding="utf-8")   (FileNotFoundError — пусть летит)
    # TODO 2. По path.suffix.lower():
    #         .yaml/.yml → data = yaml.safe_load(text)   — safe_load, НЕ load: load умеет создавать
    #                      произвольные Python-объекты из файла (выполнение кода);
    #                      yaml.YAMLError → ValueError(f"Ошибка в {path}: {error}")
    #         .json      → json.loads(text); json.JSONDecodeError → ValueError
    #         иначе      → ValueError("Формат конфигурации: .yaml, .yml или .json")
    # TODO 3. Пустой YAML даёт None → считать {}. Корень не dict → ValueError.
    # TODO 4. return CrawlerConfig.from_dict(data)
    raise NotImplementedError("TODO: load_config")


def storage_type_for(config: StorageConfig) -> Optional[str]:
    """Тип хранилища: явный type или по расширению path; None — не сохранять."""
    # TODO: if config.type: return config.type
    #       if config.path: return STORAGE_BY_SUFFIX.get(Path(config.path).suffix.lower())
    #       return None
    raise NotImplementedError("TODO: storage_type_for")


def storage_from_config(config: StorageConfig) -> Optional[DataStorage]:
    """Создать хранилище по настройкам (JSONStorage / CSVStorage / SQLiteStorage) или None."""
    # TODO: kind = storage_type_for(config); None или нет path → None
    #       "json"   → JSONStorage(config.path, batch_size=config.batch_size)
    #       "csv"    → CSVStorage(config.path, batch_size=config.batch_size, encoding=config.encoding)
    #       "sqlite" → SQLiteStorage(config.path, batch_size=config.batch_size)
    raise NotImplementedError("TODO: storage_from_config")
