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
├── rate_limiter.py      RateLimiter, backoff_delay — частота запросов, паузы, Crawl-delay, задержка повторов (день 4)
├── robots_parser.py     RobotsParser — разбор robots.txt и асинхронная загрузка с кэшем (день 4)
├── errors.py            CrawlerError, TransientError, PermanentError, NetworkError, ParseError, classify_* (день 5)
├── retry_strategy.py    RetryStrategy, RetryPolicy, RetryStats — повторы с backoff и статистика (день 5)
├── circuit_breaker.py   CircuitBreaker — временная блокировка домена с ошибками подряд (день 5)
├── storage.py           DataStorage, JSONStorage, CSVStorage, SQLiteStorage, make_record — сохранение (день 6)
├── sitemap_parser.py    SitemapParser, parse_sitemap — sitemap.xml: индексы, gzip, поиск через robots.txt (день 7)
├── crawler_stats.py     CrawlerStats — статистика обхода, экспорт в JSON и HTML-отчёт (день 7)
├── crawler_config.py    CrawlerConfig, load_config — конфигурация из YAML/JSON и параметров CLI (день 7)
├── logging_setup.py     setup_logging — консоль и файл с ротацией (день 7)
├── progress_monitor.py  ProgressMonitor — прогресс-бар: процент, скорость, ETA, активные задачи (день 7)
├── crawler.py           AdvancedCrawler и командная строка (день 7)
└── mosgorsud/
    └── url_builder.py   MosGorsudUrlBuilder — URL поиска на mos-gorsud.ru
demo/                    демонстрационные скрипты
├── demo_day1.py         последовательная и параллельная загрузка, статусы, время
├── demo_day2.py         загрузка и парсинг страниц со статистикой
├── demo_day3.py         обход сайта с глубиной, лимитами и прогрессом
├── demo_day4.py         robots.txt и вежливый обход с метриками
├── demo_day5.py         ошибки и повторы на локальном «капризном» сайте, отчёт об ошибках
├── demo_day6.py         обход с сохранением в SQLite, экспорт в JSON/CSV, замер буферизации, чтение
└── demo_day7.py         AdvancedCrawler по config.example.yaml: прогресс-бар, SQLite, HTML/JSON-отчёты
benchmarks/benchmark.py  производительность: sync против async, память, 100/500/1000 страниц
config.example.yaml      пример конфигурации со всеми параметрами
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
python demo/demo_day4.py
python demo/demo_day5.py
python demo/demo_day6.py
python demo/demo_day7.py
python src/crawler.py --help
python benchmarks/benchmark.py --sizes 100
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

## Вежливый краулер (день 4)

```python
crawler = AsyncCrawler(
    max_concurrent=5,
    requests_per_second=2.0,   # не чаще 2 запросов в секунду к одному домену
    min_delay=0.5,             # минимальная пауза между запросами к домену, с
    jitter=0.2,                # случайная добавка к паузе 0…0.2 с
    respect_robots=True,       # соблюдать robots.txt
    user_agent="MyBot/1.0",    # заголовок User-Agent и имя бота для правил robots.txt
    max_retries=3,             # повторы при 429, 5xx, таймауте, обрыве соединения
)
```

Все новые параметры только именованные и по умолчанию выключены — без них краулер работает как в днях 1–3.

- **Частота**: `RateLimiter` выдаёт каждому запросу к домену свой момент старта; интервал — самое строгое из `1 / requests_per_second`, `min_delay` и `Crawl-delay`. Семафоры ограничивают, *сколько* запросов идёт одновременно, лимитер — *как часто* они стартуют.
- **robots.txt** загружается один раз на хост (`RobotsParser.fetch_robots`, одновременные запросы ждут одну загрузку). 200 — правила из файла, 4xx — ограничений нет, 5xx и сетевая ошибка — ограничений нет + warning. Запрещённые URL не загружаются, пишутся в лог и попадают в `blocked_urls` (не в `failed_urls`). `Crawl-delay` увеличивает интервал для домена.
- **Повторы**: 429, 500, 502, 503, 504, таймаут и обрыв соединения повторяются до `max_retries` раз с паузой `retry_base_delay * 2**попытка` (не больше `retry_max_delay`); заголовок `Retry-After` учитывается. 404, 403 и остальные 4xx не повторяются.
- **Метрики** в `crawl_stats`: `requests` (HTTP-запросы с повторами), `retries`, `requests_per_second`, `avg_wait` (средняя пауза лимитера), `avg_response_time`, `blocked_by_robots`.

Особенности `urllib.robotparser`, на котором построен разбор: порядок Allow/Disallow зависит от версии Python (старые версии берут первое совпавшее правило, новые — самое длинное, как в RFC 9309); дробный `Crawl-delay` игнорируется.

## Ошибки и повторы (день 5)

```python
from errors import NetworkError, TransientError
from retry_strategy import RetryPolicy, RetryStrategy
from circuit_breaker import CircuitBreaker

retry_strategy = RetryStrategy(
    max_retries=3,
    backoff_factor=2.0,                       # паузы 1, 2, 4 с
    retry_on=[TransientError, NetworkError],
    status_policies={
        429: RetryPolicy(base_delay=5.0),     # Too Many Requests — пауза больше
        500: RetryPolicy(max_retries=1),      # Server Error — ограниченно
    },
)
crawler = AsyncCrawler(
    retry_strategy=retry_strategy,
    circuit_breaker=CircuitBreaker(failure_threshold=5, recovery_timeout=30),
    connect_timeout=5, read_timeout=10, total_timeout=20,
    timeout_factor=1.5,                       # каждый повтор — таймауты ×1.5
)

# стратегию можно использовать и отдельно — с функцией, которая БРОСАЕТ ошибку:
page = await retry_strategy.execute_with_retry(crawler.fetch_or_raise, "https://example.com")
```

**Классификация** (`errors.py`):

| Ошибка | Когда | Повтор |
|---|---|---|
| `TransientError` | таймаут, 408, 425, 429, 500, 502, 503, 504 | да (500 — ограниченно, 429 — с увеличенной паузой и `Retry-After`) |
| `NetworkError` | отказ в соединении, DNS, обрыв | да |
| `PermanentError` | 404, 403, 401 и прочие 4xx, битый URL, ошибка декодирования | нет |
| `ParseError` | страница загрузилась, но парсер упал | нет |
| `CircuitOpenError` | домен заблокирован circuit breaker'ом | запрос не отправляется |

**Как устроено:**
- `_fetch_once` делает одну попытку и **бросает** классифицированную ошибку; `RetryStrategy.execute_with_retry` ловит её, решает, повторять ли, и ждёт паузу; `fetch()` превращает итоговую ошибку в `FetchResult` (наружу по-прежнему ничего не бросает). Поэтому `execute_with_retry(crawler.fetch_url, …)` повторять не будет: `fetch_url` возвращает `""` вместо исключения — используйте `fetch_or_raise`.
- **Политики** (`RetryPolicy`): правило выбирается по статусу (`status_policies`), затем по типу ошибки (`policies`, побеждает самый точный тип), иначе — по умолчанию. Счётчик попыток общий, лимит — из политики текущей ошибки.
- **Таймауты** растут с каждым повтором в `timeout_factor` раз: медленная страница, не успевшая с первой попытки, получает больше времени.
- **Circuit breaker**: после `failure_threshold` временных/сетевых неудач подряд домен блокируется на `recovery_timeout` секунд, потом пропускается проба; 404 и другие постоянные ошибки домен не блокируют.
- **Логирование** (логгер `retry_strategy`): каждый повтор — WARNING с типом ошибки, URL, номером попытки и паузой; успех после повторов — INFO; окончательная неудача — ERROR.
- Если `retry_strategy` не передан, он собирается из `max_retries`, `retry_base_delay`, `retry_max_delay` (как в дне 4) с правилами: 429 — пауза ×3, 500 — не больше 2 повторов. По умолчанию `max_retries=0` — повторов нет.

**Результаты:** `crawler.error_details` — `{url: {"type", "error", "status", "attempts", "elapsed"}}`; `crawl_stats["errors"]` — ошибки по типам (каждая неудачная попытка), `retries`, `successful_retries`, `avg_retry_time` (среднее время на повтор), `permanent_errors` (`{url: ошибка}`), срабатывания circuit breaker. Демо сохраняет всё это в `demo/output/day5_errors.json`.

## Сохранение данных (день 6)

```python
from storage import CSVStorage, JSONStorage, SQLiteStorage

crawler = AsyncCrawler(max_depth=1, storage=SQLiteStorage("crawler.db", batch_size=20))
try:
    await crawler.crawl(["https://quotes.toscrape.com/"], max_pages=30)
finally:
    await crawler.close()          # закроет и хранилище (остаток буфера запишется)
print(crawler.crawl_stats["storage"])   # {"saved": 30, "errors": 0}

# хранилище можно использовать и отдельно
async with JSONStorage("results.jsonl") as storage:
    await storage.save(record)
records = await JSONStorage("results.jsonl").read_all()
```

**Стандартная запись** (`make_record`): `{url, title, text, links, metadata, crawled_at, status_code, content_type}`.
`crawled_at` — ISO-строка в UTC, `content_type` — без параметров (`text/html`), берётся из ответа (`FetchResult.content_type`).

| Хранилище | Формат | Особенности |
|---|---|---|
| `JSONStorage(path, indent=None)` | JSON Lines: запись = строка | файл дописывается; при падении теряется максимум последняя строка; `indent=2` — блоки с отступами; `read_all()` читает оба вида |
| `CSVStorage(path, fields=None, encoding="utf-8", delimiter=",")` | CSV | колонки — `fields` или ключи первой записи, при дозаписи — из заголовка файла; списки/словари — JSON в ячейке; кавычки, запятые, переводы строк экранирует `csv`; `utf-8-sig` — для Excel, `cp1251` — для старых программ |
| `SQLiteStorage(path, table="pages")` | SQLite (aiosqlite) | `init_db()` создаёт таблицу и индексы по `crawled_at` и `status_code` (по `url` — UNIQUE); пакет — один `executemany` и один commit; тот же `url` обновляет строку (upsert); чтение — `count()`, `get(url)`, `fetch_all(limit)` |

**Как устроено:**
- Все три наследуют `BufferedStorage`: `save()` кладёт запись в буфер, при `batch_size` записях `flush()` пишет их **одним пакетом**. Запись — через `aiofiles`/`aiosqlite`, event loop не блокируется. `asyncio.Lock` не даёт двум пакетам писаться одновременно.
- **Ошибки записи**: сбой ввода-вывода (`OSError`, `sqlite3.Error`) → `StorageError` и повтор через `RetryStrategy` (`retries`, `retry_delay`). Записи удаляются из буфера только после успешной записи: при неудаче они остаются и уходят со следующим `flush()` — без потерь и дублей. Ошибки в коде (`TypeError`) не повторяются.
- **В краулере**: каждая успешная страница сохраняется сразу после обработки; ошибка сохранения логируется и считается в `crawl_stats["storage"]["errors"]`, но обход не останавливает. `crawl()` в конце вызывает `flush()`, `close()` закрывает хранилище.
- **Статистика хранилища**: `storage.stats` — `saved`, `flushes`, `errors` (каждая неудачная попытка), `write_time`.

Своё хранилище — подкласс `DataStorage` (методы `save`, `close`, по желанию `flush`) или `BufferedStorage` (только `_write_batch`).

## Полный краулер (день 7)

**Командная строка** (после `pip install -e .` доступна и команда `crawler`):

```
python src/crawler.py --urls https://quotes.toscrape.com/ --max-pages 50 --output results.jsonl --report report.html
python src/crawler.py --config config.yaml --max-pages 10          # файл + переопределение
python src/crawler.py --sitemap https://example.com/sitemap.xml --max-depth 0 --output pages.db
```

| Параметр | Что делает |
|---|---|
| `--urls URL...` / `--sitemap URL...` / `--use-sitemap` | стартовые URL; адреса sitemap.xml; найти sitemap самому (robots.txt → `/sitemap.xml`) |
| `--max-pages`, `--max-depth`, `--max-concurrent` | объём обхода и параллельность |
| `--rate-limit RPS`, `--respect-robots` / `--no-respect-robots` | вежливость |
| `--output FILE` | сохранение; формат по расширению: `.json`/`.jsonl`, `.csv`, `.db`/`.sqlite` |
| `--config FILE` | YAML/JSON-конфигурация (пример — `config.example.yaml`) |
| `--report FILE`, `--stats-json FILE` | HTML-отчёт и статистика в JSON |
| `--log-level`, `--log-file`, `--no-progress` | логирование и прогресс-бар |

Коды выхода: `0` — успех, `2` — ошибка параметров или конфига, `130` — прервано Ctrl+C.

**Из кода:**

```python
from crawler import AdvancedCrawler

async with AdvancedCrawler.from_config("config.yaml", max_pages=30) as crawler:
    await crawler.crawl()
    print(crawler.get_stats())
    crawler.export_to_html_report("report.html")
```

**Как устроено:**
- **Конфигурация** (`crawler_config.py`): dataclass-ы `CrawlerConfig`, `StorageConfig`, `LoggingConfig`. Приоритет: значения по умолчанию < файл < CLI. YAML читается через `yaml.safe_load` (обычный `load` умеет создавать Python-объекты из файла). Неизвестный ключ (опечатка) и неверное значение — `ValueError` с именем поля. `with_overrides()` возвращает копию; `None` значит «не указан, берём из файла».
- **Sitemap** (`sitemap_parser.py`): `<urlset>` даёт страницы, `<sitemapindex>` раскрывается рекурсивно. От циклов защищает множество `seen`, от слишком глубоких индексов `max_depth`. Gzip распознаётся по первым байтам, а не по расширению. Ошибки не прерывают разбор: битый или недоступный файл попадает в `parser.errors`, остальные обрабатываются. URL из sitemap становятся стартовыми.
- **Статистика** (`crawler_stats.py`): `AsyncCrawler(on_result=...)` вызывает функцию для каждого `FetchResult`, `CrawlerStats.record_result` считает успешные, ошибки, запреты robots.txt, статус-коды, домены, время ответа и типы ошибок. HTML-отчёт — один файл без JavaScript и внешних библиотек: карточки, таблицы, графики-полоски на CSS; всё, что пришло из сети, экранируется (`html.escape`).
- **Прогресс** (`progress_monitor.py`): раз в секунду строка перерисовывается через `\r`. Скорость считается по скользящему окну последних замеров, поэтому ETA реагирует на замедление сайта. Число активных задач берётся из `AsyncCrawler.active_tasks`.
- **Логирование** (`logging_setup.py`): консоль на уровне `INFO`, файл на `DEBUG` с ротацией (`RotatingFileHandler`, utf-8). Повторный вызов `setup_logging` не дублирует строки.
- **Бенчмарк** (`benchmarks/benchmark.py`) поднимает локальный сайт с задержкой ответа и сравнивает синхронный обход (urllib) с `AsyncCrawler` при `max_concurrent` 1, 10 и 50. Он замеряет время, страниц в секунду и пик памяти (`tracemalloc`) и в конце выводит узкие места.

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
