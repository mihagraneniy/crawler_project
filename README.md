# crawler_project

Асинхронный веб-краулер на `asyncio` + `aiohttp` (учебный проект) и построитель URL поиска для mos-gorsud.ru.

## Структура

```
src/                     код
├── async_crawler.py     AsyncCrawler, FetchResult — загрузка страниц (день 1) и fetch_and_parse (день 2)
├── html_parser.py       HTMLParser — ссылки, текст, метаданные, картинки, заголовки, таблицы, списки (день 2)
└── mosgorsud/
    └── url_builder.py   MosGorsudUrlBuilder — URL поиска на mos-gorsud.ru
demo/                    демонстрационные скрипты
├── demo_day1.py         последовательная и параллельная загрузка, статусы, время
├── demo_day2.py         загрузка и парсинг страниц со статистикой
└── demo_parser.py       парсинг битого HTML без сети
tests/                   pytest
.github/                 CI (GitHub Actions)
pyproject.toml           зависимости и настройки ruff, mypy, pytest, coverage
```

## Установка

```
python -m venv .venv
.venv\Scripts\activate          # Windows; на Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
```

`-e` (editable) ставит код из `src/` так, что `import async_crawler` работает из любой папки — в том числе в демо.

## Запуск

```
python demo/demo_day1.py
python demo/demo_day2.py
python demo/demo_parser.py
```

## Проверки локально

```
pytest                       # тесты
pytest --cov                 # тесты + покрытие
ruff check .                 # линтер
ruff check . --fix           # исправить то, что исправляется автоматически
ruff format .                # отформатировать код
mypy                         # проверка типов (src/)
```

## CI

`.github/workflows/ci.yml` запускается на каждый push и pull request: ruff, ruff format, mypy, pytest с покрытием.

Проверки **не блокируют** сборку — каждая выполняется с `continue-on-error`. Результаты:
- **Summary запуска** — таблица статусов, итоги тестов, список упавших тестов, покрытие по файлам, замечания линтера, diff форматера, ошибки mypy;
- **аннотации** ruff прямо в файлах (во вкладке Files changed у PR);
- **артефакт `ci-reports`** — `junit.xml`, `coverage.xml` и полные тексты отчётов.

Когда кодовая база будет приведена в порядок, проверку можно сделать блокирующей, убрав `continue-on-error: true` у нужного шага.
