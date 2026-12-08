"""Конфигурация краулера: dataclass-ы, загрузка из YAML/JSON, наложение параметров CLI (день 7).

Пример файла с описанием всех полей — config.example.yaml в корне проекта.

Приоритет настроек: значения по умолчанию (dataclass) < файл конфигурации < параметры командной строки.
"""

import json
import re
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

import yaml

from storage import CSVStorage, DataStorage, JSONStorage, SQLiteStorage

STORAGE_TYPES = ("json", "csv", "sqlite")
# расширение файла → тип хранилища (для --output results.json и storage.path без type)
STORAGE_BY_SUFFIX = {".json": "json", ".jsonl": "json", ".csv": "csv", ".db": "sqlite", ".sqlite": "sqlite"}
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LIST_FIELDS = ("start_urls", "sitemaps", "include_patterns", "exclude_patterns")


@dataclass
class StorageConfig:
    """Куда сохранять страницы. type=None и path=None — не сохранять."""

    type: str | None = None  # "json" | "csv" | "sqlite"; None — определить по расширению path
    path: str | None = None
    batch_size: int = 50
    encoding: str = "utf-8"  # для CSV (utf-8-sig — для Excel)


@dataclass
class LoggingConfig:
    level: str = "INFO"  # уровень консоли
    file: str | None = None  # файл лога; None — только консоль
    file_level: str = "DEBUG"  # уровень файла (обычно подробнее консоли)
    max_bytes: int = 1_000_000  # размер файла до ротации
    backup_count: int = 3  # сколько старых файлов хранить (crawler.log.1, .2, .3)
    console: bool = True


def _check(condition: bool, name: str, message: str) -> None:
    if not condition:
        raise ValueError(f"{name}: {message}")


def _is_number(value: Any) -> bool:
    """int или float, но не bool (в Python True — тоже int: max_pages: yes прошло бы как 1)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_int(value: Any, name: str, minimum: int, *, optional: bool = False) -> None:
    if optional and value is None:
        return
    _check(isinstance(value, int) and not isinstance(value, bool), name, f"нужно целое число, получено {value!r}")
    _check(value >= minimum, name, f"должно быть не меньше {minimum}, получено {value}")


def _check_float(value: Any, name: str, *, positive: bool, optional: bool = False) -> None:
    if optional and value is None:
        return
    _check(_is_number(value), name, f"нужно число, получено {value!r}")
    if positive:
        _check(value > 0, name, f"должно быть больше 0, получено {value}")
    else:
        _check(value >= 0, name, f"не может быть отрицательным, получено {value}")


def _build_section(cls: Any, value: Any, name: str) -> Any:
    """Словарь из YAML → StorageConfig / LoggingConfig; неизвестный ключ — ValueError с именем секции."""
    if isinstance(value, cls):
        return value
    if value is None:
        return cls()
    _check(isinstance(value, dict), name, f"ожидается словарь, получено {type(value).__name__}")
    unknown = set(value) - {f.name for f in fields(cls)}
    _check(not unknown, name, f"неизвестные параметры {sorted(unknown)}")
    return cls(**value)


@dataclass
class CrawlerConfig:
    """Все настройки AdvancedCrawler. Имена полей совпадают с ключами YAML/JSON."""

    start_urls: list[str] = field(default_factory=list)
    sitemaps: list[str] = field(default_factory=list)  # адреса sitemap.xml — источник URL
    use_sitemap: bool = False  # True — найти sitemap стартовых сайтов самому (robots.txt / /sitemap.xml)

    max_pages: int = 100
    max_depth: int = 2
    max_concurrent: int = 10
    per_domain: int | None = None

    rate_limit: float | None = None  # запросов в секунду к домену (requests_per_second)
    min_delay: float = 0.0
    jitter: float = 0.0
    respect_robots: bool = False
    user_agent: str | None = None

    max_retries: int = 0
    timeout: float | None = None  # общий таймаут запроса, с (total_timeout)

    same_domain_only: bool = True
    include_patterns: list[str] = field(default_factory=list)
    exclude_patterns: list[str] = field(default_factory=list)

    storage: StorageConfig = field(default_factory=StorageConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)

    progress: bool = True  # прогресс-бар в консоли
    report_html: str | None = None  # куда сохранить HTML-отчёт после обхода
    report_json: str | None = None  # куда сохранить статистику в JSON

    def validate(self) -> None:
        """Проверить значения; при ошибке — ValueError с именем поля в тексте."""
        _check_int(self.max_pages, "max_pages", 1)
        _check_int(self.max_depth, "max_depth", 0)
        _check_int(self.max_concurrent, "max_concurrent", 1)
        _check_int(self.per_domain, "per_domain", 1, optional=True)
        _check_float(self.rate_limit, "rate_limit", positive=True, optional=True)
        _check_float(self.min_delay, "min_delay", positive=False)
        _check_float(self.jitter, "jitter", positive=False)
        _check_int(self.max_retries, "max_retries", 0)
        _check_float(self.timeout, "timeout", positive=True, optional=True)

        for name in ("start_urls", "sitemaps"):
            urls = getattr(self, name)
            _check(isinstance(urls, list), name, "ожидается список адресов")
            for url in urls:
                _check(
                    isinstance(url, str) and url.startswith(("http://", "https://")),
                    name, f"адрес должен начинаться с http:// или https://: {url!r}",
                )
        for name in ("include_patterns", "exclude_patterns"):
            for pattern in getattr(self, name):
                try:
                    re.compile(pattern)
                except (re.error, TypeError) as error:
                    raise ValueError(f"{name}: некорректное регулярное выражение {pattern!r}: {error}") from error

        storage = self.storage
        _check(
            storage.type is None or storage.type in STORAGE_TYPES,
            "storage.type", f"допустимо {', '.join(STORAGE_TYPES)}, получено {storage.type!r}",
        )
        _check_int(storage.batch_size, "storage.batch_size", 1)
        if storage.type and not storage.path:
            raise ValueError(f"storage.path: для storage.type={storage.type} нужен путь к файлу")
        if storage.path and not storage.type:
            suffix = Path(storage.path).suffix.lower()
            _check(
                suffix in STORAGE_BY_SUFFIX, "storage.type",
                f"по расширению {suffix or '(нет)'} тип не определить — укажите type или "
                f"путь с расширением {', '.join(STORAGE_BY_SUFFIX)}",
            )

        for name in ("level", "file_level"):
            value = getattr(self.logging, name)
            _check(
                isinstance(value, str) and value.upper() in LOG_LEVELS,
                f"logging.{name}", f"допустимо {', '.join(LOG_LEVELS)}, получено {value!r}",
            )
        _check_int(self.logging.max_bytes, "logging.max_bytes", 0)
        _check_int(self.logging.backup_count, "logging.backup_count", 0)

    @classmethod
    def from_dict(cls, data: dict) -> "CrawlerConfig":
        """Собрать конфиг из словаря (содержимое YAML/JSON) и проверить его.

        Неизвестные ключи — ValueError со списком (опечатка "max_page" не должна молча игнорироваться).
        """
        unknown = set(data) - {f.name for f in fields(cls)}
        if unknown:
            raise ValueError(f"Неизвестные параметры: {sorted(unknown)}")

        data = dict(data)  # не портим словарь вызывающего
        if "storage" in data:
            data["storage"] = _build_section(StorageConfig, data["storage"], "storage")
        if "logging" in data:
            data["logging"] = _build_section(LoggingConfig, data["logging"], "logging")
        for name in LIST_FIELDS:
            value = data.get(name)
            if isinstance(value, str):  # "start_urls: https://a.ru" — одна строка вместо списка
                data[name] = [value]
            elif value is None and name in data:  # "sitemaps:" без значения — пустой список
                data[name] = []

        config = cls(**data)
        config.validate()
        return config

    def to_dict(self) -> dict:
        return asdict(self)

    def with_overrides(self, **overrides: Any) -> "CrawlerConfig":
        """Новый конфиг: поля из overrides со значением не None заменяют текущие (параметры CLI поверх файла).

        Ключи "storage" и "logging" могут быть словарями — тогда заменяются только переданные в них поля:
        with_overrides(storage={"path": "out.csv"}) не сбрасывает batch_size.
        Неизвестный ключ — ValueError. Результат проверяется validate(). Исходный конфиг не меняется.
        """
        # None — «параметр CLI не указан»; только на верхнем уровне:
        # внутри storage={"path": ..., "type": None} None — осознанный сброс типа
        changes = {key: value for key, value in overrides.items() if value is not None}
        unknown = set(changes) - {f.name for f in fields(self)}
        if unknown:
            raise ValueError(f"Неизвестные параметры: {sorted(unknown)}")

        sections: dict[str, StorageConfig | LoggingConfig] = {"storage": self.storage, "logging": self.logging}
        for name, section in sections.items():
            value = changes.get(name)
            if isinstance(value, dict):
                try:
                    changes[name] = replace(section, **value)
                except TypeError as error:  # неизвестное поле внутри секции
                    raise ValueError(f"{name}: {error}") from error
        for name in LIST_FIELDS:
            if isinstance(changes.get(name), str):
                changes[name] = [changes[name]]
            elif name in changes:
                changes[name] = list(changes[name])  # копия: replace списки не копирует

        new = replace(self, **changes)  # replace создаёт копию — исходный объект не меняется
        new.validate()
        return new


def load_config(path: str | Path) -> CrawlerConfig:
    """Прочитать YAML (.yaml/.yml) или JSON (.json) и собрать CrawlerConfig.

    :raises FileNotFoundError: файла нет
    :raises ValueError: неизвестное расширение, синтаксическая ошибка, корень — не словарь, неверные значения
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in (".yaml", ".yml", ".json"):
        raise ValueError(f"Формат конфигурации: .yaml, .yml или .json (получено {path.name})")
    text = path.read_text(encoding="utf-8")  # FileNotFoundError — пусть летит

    if suffix == ".json":
        try:
            data = json.loads(text) if text.strip() else {}
        except json.JSONDecodeError as error:
            raise ValueError(f"Ошибка в {path}: {error}") from error
    else:
        try:
            # safe_load, НЕ load: load умеет создавать произвольные Python-объекты из файла
            data = yaml.safe_load(text)
        except yaml.YAMLError as error:
            raise ValueError(f"Ошибка в {path}: {error}") from error

    if data is None:  # пустой YAML
        data = {}
    if not isinstance(data, dict):
        raise ValueError(f"Ошибка в {path}: корень конфигурации должен быть словарём, а не {type(data).__name__}")
    return CrawlerConfig.from_dict(data)


def storage_type_for(config: StorageConfig) -> str | None:
    """Тип хранилища: явный type или по расширению path; None — не сохранять."""
    if config.type:
        return config.type
    if config.path:
        return STORAGE_BY_SUFFIX.get(Path(config.path).suffix.lower())
    return None


def storage_from_config(config: StorageConfig) -> DataStorage | None:
    """Создать хранилище по настройкам (JSONStorage / CSVStorage / SQLiteStorage) или None."""
    kind = storage_type_for(config)
    if kind is None or not config.path:
        return None
    if kind == "json":
        return JSONStorage(config.path, batch_size=config.batch_size)
    if kind == "csv":
        return CSVStorage(config.path, batch_size=config.batch_size, encoding=config.encoding)
    if kind == "sqlite":
        return SQLiteStorage(config.path, batch_size=config.batch_size)
    raise ValueError(f"storage.type: неизвестный тип {kind!r}")
