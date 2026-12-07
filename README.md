# crawler_project

Асинхронный веб-краулер на `asyncio` + `aiohttp` (учебный проект) и построитель URL поиска для mos-gorsud.ru.

## Структура

```
src/                     код
├── async_crawler.py     AsyncCrawler, FetchResult — загрузка (день 1), fetch_and_parse (день 2), crawl (день 3)
├── html_parser.py       HTMLParser — ссылки, текст, метаданные, картинки, заголовки, таблицы, списки (день 2)
├── crawler_queue.py     CrawlerQueue — очередь URL с приоритетами, глубиной и статусами (день 3)
├── url_filter.py        UrlFilter, get_domain — фильтр ссылок: схема, домен, include/exclude (день 3)
├── semaphore_manager.py SemaphoreManager — общий лимит запросов и лимит на домен (день 3)
└── mosgorsud/
    └── url_builder.py   MosGorsudUrlBuilder — URL поиска на mos-gorsud.ru
demo/                    демонстрационные скрипты
├── demo_day1.py         последовательная и параллельная загрузка, статусы, время
├── demo_day2.py         загрузка и парсинг страниц со статистикой
└── demo_day3.py         обход сайта с глубиной, лимитами и прогрессом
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
python demo/demo_day3.py
```

## Обход сайта (день 3)

```python
import asyncio
from async_crawler import AsyncCrawler

async def main():
    crawler = AsyncCrawler(max_concurrent=5, per_domain=3, max_depth=2)
    try:
        pages = await crawler.crawl(
            ["https://quotes.toscrape.com/"],
            max_pages=30,
            same_domain_only=True,
            exclude_patterns=[r"/login"],
        )
    finally:
        await crawler.close()
    for url, page in pages.items():          # {url: результат HTMLParser.parse_html}
        print(url, page["title"], len(page["links"]))
    print(crawler.failed_urls, crawler.crawl_stats)

asyncio.run(main())
```

Как устроен `crawl()`:
- **воркеры** (`max_concurrent` штук) берут URL из `CrawlerQueue`; очередь выдаёт ближние страницы раньше дальних и не пускает дубли;
- **глубина**: `max_depth=0` — только стартовые страницы, `1` — плюс ссылки с них и т. д. (по умолчанию 2);
- **фильтр**: найденные ссылки проходят `UrlFilter` (только http/https, `same_domain_only`, `include_patterns`, `exclude_patterns`); стартовые URL фильтр не проверяет;
- **лимиты**: `max_pages` — сколько страниц взять в работу всего (включая неудачные); `SemaphoreManager` ограничивает одновременные запросы — всего и к одному домену (`per_domain`);
- **результаты**: `crawl()` возвращает `{url: результат парсинга}` — заголовок, текст, ссылки, метаданные, картинки, заголовки, таблицы, списки (всё сериализуется в JSON); после обхода доступны также `visited_urls`, `processed_urls` (тот же словарь), `failed_urls` (`{url: ошибка}`), `crawl_stats` (счётчики, время, страниц в секунду);
- **демо** `demo/demo_day3.py` сохраняет результаты в `demo/output/day3_pages.json` (папка `output/` в `.gitignore`);
- **прогресс** пишется в лог `async_crawler` на уровне INFO каждые `progress_every` страниц.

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
