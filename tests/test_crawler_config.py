"""Тесты конфигурации (день 7): YAML/JSON, проверка значений, неизвестные ключи, наложение параметров CLI."""

import json
from pathlib import Path

import pytest

from crawler_config import (
    CrawlerConfig,
    LoggingConfig,
    StorageConfig,
    load_config,
    storage_from_config,
    storage_type_for,
)
from storage import CSVStorage, JSONStorage, SQLiteStorage

EXAMPLE = Path(__file__).parent.parent / "config.example.yaml"

YAML_TEXT = """
start_urls:
  - https://quotes.toscrape.com/
max_pages: 50
max_depth: 1
rate_limit: 2.5
respect_robots: true
exclude_patterns: ["/login"]
storage:
  type: sqlite
  path: output/crawler.db
  batch_size: 20
logging:
  level: warning
  file: logs/crawler.log
"""


def write(tmp_path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# ------------------------------ загрузка ------------------------------ #


def test_load_yaml(tmp_path):
    config = load_config(write(tmp_path, "config.yaml", YAML_TEXT))

    assert config.start_urls == ["https://quotes.toscrape.com/"]
    assert (config.max_pages, config.max_depth, config.rate_limit) == (50, 1, 2.5)
    assert config.respect_robots is True
    assert config.exclude_patterns == ["/login"]
    assert config.storage == StorageConfig(type="sqlite", path="output/crawler.db", batch_size=20)
    assert config.logging.file == "logs/crawler.log"
    assert config.max_concurrent == 10  # не указано — по умолчанию


def test_load_json(tmp_path):
    data = {"start_urls": ["https://a.ru/"], "max_pages": 5, "storage": {"path": "out.csv"}}
    config = load_config(write(tmp_path, "config.json", json.dumps(data)))

    assert config.max_pages == 5
    assert config.storage.path == "out.csv"


def test_load_yml_extension(tmp_path):
    assert load_config(write(tmp_path, "c.yml", "max_pages: 3\n")).max_pages == 3


def test_empty_yaml_gives_defaults(tmp_path):
    assert load_config(write(tmp_path, "c.yaml", "")) == CrawlerConfig()


def test_example_config_is_valid():
    """config.example.yaml в корне проекта — рабочий пример: загружается без ошибок."""
    config = load_config(EXAMPLE)
    assert config.start_urls


def test_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "nope.yaml")


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("c.txt", "max_pages: 1"),  # неизвестное расширение
        ("c.yaml", "max_pages: [1, 2"),  # синтаксис YAML
        ("c.json", "{bad json"),  # синтаксис JSON
        ("c.yaml", "- just\n- a list\n"),  # корень — не словарь
    ],
)
def test_bad_files(tmp_path, name, text):
    with pytest.raises(ValueError):
        load_config(write(tmp_path, name, text))


def test_yaml_safe_load(tmp_path):
    """safe_load: теги, создающие Python-объекты, не выполняются."""
    with pytest.raises(ValueError):
        load_config(write(tmp_path, "c.yaml", "max_pages: !!python/object/apply:os.getcwd []\n"))


# ------------------------------ from_dict / validate ------------------------------ #


def test_unknown_key():
    with pytest.raises(ValueError, match="max_page"):
        CrawlerConfig.from_dict({"max_page": 10})


def test_unknown_nested_key():
    with pytest.raises(ValueError, match="storage"):
        CrawlerConfig.from_dict({"storage": {"pathh": "x.db"}})


def test_string_instead_of_list():
    config = CrawlerConfig.from_dict({"start_urls": "https://a.ru/", "exclude_patterns": "/login"})
    assert config.start_urls == ["https://a.ru/"]
    assert config.exclude_patterns == ["/login"]


@pytest.mark.parametrize(
    ("data", "name"),
    [
        ({"max_pages": 0}, "max_pages"),
        ({"max_depth": -1}, "max_depth"),
        ({"max_concurrent": 0}, "max_concurrent"),
        ({"per_domain": 0}, "per_domain"),
        ({"rate_limit": 0}, "rate_limit"),
        ({"min_delay": -1}, "min_delay"),
        ({"max_retries": -1}, "max_retries"),
        ({"timeout": 0}, "timeout"),
        ({"start_urls": ["ftp://a.ru/"]}, "start_urls"),
        ({"sitemaps": ["sitemap.xml"]}, "sitemaps"),
        ({"exclude_patterns": ["(unclosed"]}, "exclude_patterns"),
        ({"storage": {"type": "mongo", "path": "x"}}, "storage"),
        ({"storage": {"type": "csv"}}, "storage.path"),
        ({"storage": {"path": "out.xlsx"}}, "storage.type"),
        ({"storage": {"path": "out.csv", "batch_size": 0}}, "batch_size"),
        ({"logging": {"level": "LOUD"}}, "level"),
    ],
)
def test_validation(data, name):
    with pytest.raises(ValueError, match=name):
        CrawlerConfig.from_dict(data)


def test_log_level_case_insensitive():
    CrawlerConfig.from_dict({"logging": {"level": "debug"}})


def test_to_dict_roundtrip():
    config = CrawlerConfig.from_dict({"start_urls": ["https://a.ru/"], "storage": {"path": "x.db"}})
    assert CrawlerConfig.from_dict(config.to_dict()) == config


# ------------------------------ with_overrides ------------------------------ #


def test_overrides_skip_none():
    base = CrawlerConfig(max_pages=50, max_depth=1)
    new = base.with_overrides(max_pages=10, max_depth=None)

    assert (new.max_pages, new.max_depth) == (10, 1)
    assert base.max_pages == 50  # исходный не изменился


def test_overrides_nested_partial():
    base = CrawlerConfig(storage=StorageConfig(type="sqlite", path="a.db", batch_size=7))
    new = base.with_overrides(storage={"path": "b.db"})

    assert new.storage == StorageConfig(type="sqlite", path="b.db", batch_size=7)
    assert base.storage.path == "a.db"


def test_overrides_logging():
    new = CrawlerConfig().with_overrides(logging={"level": "DEBUG"})
    assert new.logging == LoggingConfig(level="DEBUG")


def test_overrides_validated():
    with pytest.raises(ValueError, match="max_pages"):
        CrawlerConfig().with_overrides(max_pages=0)


def test_overrides_unknown_key():
    with pytest.raises(ValueError, match="bogus"):
        CrawlerConfig().with_overrides(bogus=1)


# ------------------------------ хранилище ------------------------------ #


@pytest.mark.parametrize(
    ("storage", "kind"),
    [
        (StorageConfig(), None),
        (StorageConfig(path="out.json"), "json"),
        (StorageConfig(path="out.JSONL"), "json"),
        (StorageConfig(path="out.csv"), "csv"),
        (StorageConfig(path="out.db"), "sqlite"),
        (StorageConfig(path="out.sqlite"), "sqlite"),
        (StorageConfig(type="csv", path="out.txt"), "csv"),  # явный тип важнее расширения
    ],
)
def test_storage_type_for(storage, kind):
    assert storage_type_for(storage) == kind


async def test_storage_from_config(tmp_path):
    assert storage_from_config(StorageConfig()) is None

    json_storage = storage_from_config(StorageConfig(path=str(tmp_path / "a.jsonl"), batch_size=5))
    csv_storage = storage_from_config(StorageConfig(path=str(tmp_path / "a.csv"), encoding="utf-8-sig"))
    db_storage = storage_from_config(StorageConfig(type="sqlite", path=str(tmp_path / "a.db")))

    assert isinstance(json_storage, JSONStorage) and json_storage.batch_size == 5
    assert isinstance(csv_storage, CSVStorage) and csv_storage.encoding == "utf-8-sig"
    assert isinstance(db_storage, SQLiteStorage)
    for storage in (json_storage, csv_storage, db_storage):
        await storage.close()
