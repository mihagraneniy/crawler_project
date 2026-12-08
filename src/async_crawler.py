import asyncio
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Optional

import aiohttp

from circuit_breaker import CircuitBreaker
from crawler_queue import CrawlerQueue
from errors import (
    CircuitOpenError,
    CrawlerError,
    NetworkError,
    ParseError,
    TransientError,
    classify_exception,
)
from html_parser import HTMLParser
from rate_limiter import RateLimiter
from retry_strategy import RetryPolicy, RetryStrategy
from robots_parser import RobotsParser
from semaphore_manager import SemaphoreManager
from storage import DataStorage, make_record  # noqa: F401 — make_record понадобится в _store_page (TODO)
from url_filter import UrlFilter, get_domain

# Настройка вывода логов (logging.basicConfig) делается в точке запуска — в demo-скриптах
logger = logging.getLogger(__name__)

ROBOTS_BLOCKED = "Blocked by robots.txt"

# Стратегия по умолчанию (если retry_strategy не передан): 429 ждёт дольше, 500 повторяется не больше 2 раз
RATE_LIMIT_DELAY_FACTOR = 3.0
SERVER_ERROR_MAX_RETRIES = 2


@dataclass
class FetchResult:
    """Результат загрузки одной страницы"""

    url: str
    content: str = ""
    status: Optional[int] = None  # HTTP-статус; None, если ответа не было (таймаут, сеть, robots.txt)
    error: Optional[str] = None  # тип и текст ошибки; None при успехе
    elapsed: float = 0.0  # секунды на все попытки вместе с паузами между ними
    attempts: int = 0  # сколько HTTP-запросов сделано (с повторами); 0 — запрос не отправлялся
    blocked: bool = False  # запрещено robots.txt
    retryable: bool = False  # ошибка временная (тип из retry_on стратегии): 429, 5xx, таймаут, сеть
    retry_after: Optional[float] = None  # заголовок Retry-After (секунды), если сервер его прислал
    error_type: Optional[str] = None  # класс ошибки: TransientError, PermanentError, NetworkError…
    # День 6. TODO: заполнять в fetch() из ответа сервера (см. TODO в _fetch_once) — "text/html" и т. п.
    content_type: Optional[str] = None  # тип содержимого без параметров (response.content_type); None — нет ответа

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass
class FetchMetrics:
    """Счётчики загрузок: сколько запросов, повторов, блокировок и сколько времени ушло на ожидание."""

    requests: int = 0  # HTTP-запросы к страницам, включая повторы (без robots.txt)
    retries: int = 0
    blocked_by_robots: int = 0
    wait_time: float = 0.0  # суммарное ожидание RateLimiter (вежливые паузы)
    response_time: float = 0.0  # суммарное время ответов

    @property
    def avg_wait(self) -> float:
        return self.wait_time / self.requests if self.requests else 0.0

    @property
    def avg_response_time(self) -> float:
        return self.response_time / self.requests if self.requests else 0.0


class AsyncCrawler:
    """
    Асинхронный краулер.

    Args:
        max_concurrent: Максимальное количество одновременных запросов.
        headers: Заголовки по умолчанию для всех запросов (например, User-Agent).
        per_domain: Максимум одновременных запросов к одному домену.
        max_depth: Глубина обхода в crawl(): 0 — только стартовые страницы,
            1 — плюс страницы по ссылкам с них, и так далее.

    Вежливость (день 4, все параметры только именованные, по умолчанию выключены):
        requests_per_second, min_delay, jitter: частота запросов к одному домену (RateLimiter);
        respect_robots: загружать robots.txt и не ходить на запрещённые URL; Crawl-delay
            из robots.txt увеличивает интервал для домена;
        user_agent: заголовок User-Agent и имя бота для правил robots.txt;
        max_retries, retry_base_delay, retry_max_delay: повторы при 429, 5xx, таймауте и обрыве
            соединения с экспоненциальной задержкой (404, 403 и прочие 4xx не повторяются).

    Ошибки и повторы (день 5, именованные):
        retry_strategy: своя RetryStrategy; если не передана, собирается из max_retries,
            retry_base_delay, retry_max_delay (429 — пауза ×3, 500 — не больше 2 повторов);
        circuit_breaker: CircuitBreaker — блокировать домен, который подряд отвечает ошибками;
        connect_timeout, read_timeout, total_timeout: таймауты запроса, с;
        timeout_factor: во сколько раз растут таймауты с каждым повтором (1 — не растут).

    Сохранение (день 6, именованный):
        storage: DataStorage (JSONStorage, CSVStorage, SQLiteStorage…) — каждая успешная страница
            сохраняется стандартной записью (storage.make_record); ошибки записи логируются
            и считаются, но обход не останавливают. crawl() в конце вызывает storage.flush(),
            close() закрывает хранилище.

    Наблюдение (день 7, именованный):
        on_result: функция, которую fetch() вызывает с каждым FetchResult (успех, ошибка, robots.txt) —
            так CrawlerStats собирает статистику, не залезая внутрь краулера;
        active_tasks: сколько страниц обрабатывается прямо сейчас (для прогресс-бара).

    После crawl() результаты последнего обхода лежат в атрибутах:
        visited_urls:   все URL, взятые в работу;
        processed_urls: {url: результат HTMLParser.parse_html} для успешно загруженных и распарсенных;
        failed_urls:    {url: текст ошибки} для неудачных;
        blocked_urls:   URL, запрещённые robots.txt (в failed_urls не попадают);
        error_details:  {url: {"type", "error", "status", "attempts", "elapsed"}} — подробности ошибок;
        crawl_stats:    сводка (страницы, ошибки, время, скорость, запросы, повторы, паузы,
                        статистика ошибок в crawl_stats["errors"]).
    """

    DEFAULT_MAX_DEPTH = 2

    TIMEOUTS = {
        "total": 30,
        "connect": 10,
        "sock_read": 15,
    }

    def __init__(
        self,
        max_concurrent: int = 10,
        headers: Optional[dict] = None,
        per_domain: Optional[int] = None,
        max_depth: int = DEFAULT_MAX_DEPTH,
        *,
        requests_per_second: Optional[float] = None,
        min_delay: float = 0.0,
        jitter: float = 0.0,
        respect_robots: bool = False,
        user_agent: Optional[str] = None,
        max_retries: int = 0,
        retry_base_delay: float = 1.0,
        retry_max_delay: float = 30.0,
        retry_strategy: Optional[RetryStrategy] = None,
        circuit_breaker: Optional[CircuitBreaker] = None,
        connect_timeout: Optional[float] = None,
        read_timeout: Optional[float] = None,
        total_timeout: Optional[float] = None,
        timeout_factor: float = 1.5,
        storage: Optional[DataStorage] = None,
        on_result: Optional[Callable[[FetchResult], None]] = None,
    ):
        """
        :param max_concurrent:      сколько запросов всего выполняется одновременно
        :param headers:             HTTP-заголовки для всех запросов
        :param per_domain:          сколько запросов одновременно к одному домену;
                                    по умолчанию = max_concurrent (лимит на домен не действует)
        :param max_depth:           глубина обхода в crawl(); 0 — только стартовые страницы
        :param requests_per_second: сколько запросов в секунду к одному домену; None — без ограничения
        :param min_delay:           минимальная пауза между запросами к одному домену, с
        :param jitter:              случайная добавка к паузе от 0 до jitter, с
        :param respect_robots:      соблюдать robots.txt (Disallow/Allow и Crawl-delay)
        :param user_agent:          User-Agent запросов и имя бота в robots.txt;
                                    по умолчанию — User-Agent из headers, иначе "*"
        :param max_retries:         сколько раз повторять временно неудачный запрос (0 — не повторять)
        :param retry_base_delay:    задержка перед первым повтором, с; дальше удваивается
        :param retry_max_delay:     верхняя граница задержки перед повтором, с
        :param retry_strategy:      своя стратегия повторов (тогда max_retries и retry_* не используются)
        :param circuit_breaker:     блокировка доменов с ошибками подряд; None — выключено
        :param connect_timeout:     таймаут установки соединения, с (по умолчанию TIMEOUTS["connect"])
        :param read_timeout:        таймаут чтения ответа, с (по умолчанию TIMEOUTS["sock_read"])
        :param total_timeout:       общий таймаут запроса, с (по умолчанию TIMEOUTS["total"])
        :param timeout_factor:      множитель таймаутов на каждый повтор (>= 1): 1.5 → ×1, ×1.5, ×2.25…
        :param storage:             куда сохранять страницы в crawl(); None — только в processed_urls
        :param on_result:           вызывается с каждым FetchResult из fetch() (статистика, день 7)
        """
        if max_concurrent < 1:
            raise ValueError("max_concurrent должен быть больше 0")
        if per_domain is None:
            per_domain = max_concurrent
        if per_domain < 1:
            raise ValueError("per_domain должен быть больше 0")
        if max_depth < 0:
            raise ValueError("max_depth не может быть отрицательным")
        if requests_per_second is not None and requests_per_second <= 0:
            raise ValueError("requests_per_second должен быть больше 0")
        if max_retries < 0:
            raise ValueError("max_retries не может быть отрицательным")
        if retry_base_delay < 0 or retry_max_delay < 0:
            raise ValueError("retry_base_delay и retry_max_delay не могут быть отрицательными")
        if timeout_factor < 1:
            raise ValueError("timeout_factor должен быть не меньше 1")
        for name, value in (("connect_timeout", connect_timeout), ("read_timeout", read_timeout),
                            ("total_timeout", total_timeout)):
            if value is not None and value <= 0:
                raise ValueError(f"{name} должен быть больше 0")

        self.max_concurrent = max_concurrent
        self.per_domain = per_domain
        self.max_depth = max_depth
        self.headers = dict(headers or {})
        if user_agent is not None:
            self.headers["User-Agent"] = user_agent
        self.user_agent: str = self.headers.get("User-Agent", "*")
        self.semaphore_manager = SemaphoreManager(max_concurrent=max_concurrent, per_domain=per_domain)
        self.session: Optional[aiohttp.ClientSession] = None
        self.timeout = aiohttp.ClientTimeout(
            total=self.TIMEOUTS["total"] if total_timeout is None else total_timeout,
            connect=self.TIMEOUTS["connect"] if connect_timeout is None else connect_timeout,
            sock_read=self.TIMEOUTS["sock_read"] if read_timeout is None else read_timeout,
        )
        self.timeout_factor = timeout_factor
        self.parser = HTMLParser()

        # вежливость: без requests_per_second лимитер с бесконечной частотой (интервал 0) не мешает,
        # но остаётся на месте — в него попадут min_delay, jitter и Crawl-delay из robots.txt
        self.rate_limiter = RateLimiter(
            requests_per_second=requests_per_second or float("inf"),
            per_domain=True,
            min_delay=min_delay,
            jitter=jitter,
        )
        self.respect_robots = respect_robots
        self.robots = RobotsParser()
        self.retry_strategy = retry_strategy or self._default_retry_strategy(
            max_retries, retry_base_delay, retry_max_delay
        )
        self.max_retries = self.retry_strategy.max_retries
        self.retry_base_delay = retry_base_delay
        self.retry_max_delay = retry_max_delay
        self.circuit_breaker = circuit_breaker
        self.metrics = FetchMetrics()

        # день 6: сохранение результатов
        self.storage = storage
        self.storage_saved = 0  # успешных storage.save() за последний crawl()
        self.storage_errors = 0  # неудачных сохранений (после всех повторов хранилища)

        # день 7: наблюдение за обходом
        self.on_result = on_result
        self.active_tasks = 0  # TODO (день 7): поддерживать в worker() — см. TODO там

        # результаты последнего crawl()
        self.visited_urls: set[str] = set()
        self.processed_urls: dict[str, dict] = {}
        self.failed_urls: dict[str, str] = {}
        self.blocked_urls: set[str] = set()
        self.error_details: dict[str, dict] = {}
        self.crawl_stats: dict = {}

    @staticmethod
    def _default_retry_strategy(max_retries: int, base_delay: float, max_delay: float) -> RetryStrategy:
        """Повторы TransientError и NetworkError; 429 — с увеличенной паузой, 500 — ограниченно."""
        return RetryStrategy(
            max_retries=max_retries,
            backoff_factor=2.0,
            base_delay=base_delay,
            max_delay=max_delay,
            status_policies={
                429: RetryPolicy(
                    max_retries=max_retries, base_delay=base_delay * RATE_LIMIT_DELAY_FACTOR, max_delay=max_delay
                ),
                500: RetryPolicy(
                    max_retries=min(max_retries, SERVER_ERROR_MAX_RETRIES), base_delay=base_delay, max_delay=max_delay
                ),
            },
        )

    def _timeout_for(self, attempt: int) -> aiohttp.ClientTimeout:
        """Таймаут для попытки номер attempt (0 — первая): каждый повтор получает в timeout_factor раз больше."""
        if attempt == 0 or self.timeout_factor == 1:
            return self.timeout
        factor = self.timeout_factor**attempt

        def scale(value: Optional[float]) -> Optional[float]:
            return None if value is None else value * factor

        return aiohttp.ClientTimeout(
            total=scale(self.timeout.total),
            connect=scale(self.timeout.connect),
            sock_read=scale(self.timeout.sock_read),
            sock_connect=scale(self.timeout.sock_connect),
        )

    async def _get_session(self) -> aiohttp.ClientSession:
        if self.session is None or self.session.closed:
            logger.info("Создаем HTTP-сессию (пул до %s соединений)", self.max_concurrent)
            connector = aiohttp.TCPConnector(limit=self.max_concurrent)
            self.session = aiohttp.ClientSession(
                timeout=self.timeout,
                headers=self.headers,
                connector=connector,
            )
        return self.session

    # ------------------------------------------------------------------ #
    # Crawl
    # ------------------------------------------------------------------ #

    async def crawl(
        self,
        start_urls: list[str],
        max_pages: int = 100,
        same_domain_only: bool = False,
        include_patterns: Iterable[str] = (),
        exclude_patterns: Iterable[str] = (),
        progress_every: int = 10,
    ) -> dict[str, dict]:
        """
        Обходит сайт в ширину, начиная со start_urls.

        Стартовые URL ставятся в очередь без проверки фильтром; найденные ссылки — только
        если их пропускает UrlFilter и глубина страницы меньше self.max_depth.
        Ближние страницы обходятся раньше дальних (priority = -depth).
        Если включён respect_robots, запрещённые URL не загружаются и попадают в blocked_urls
        (они тоже считаются в max_pages: страница взята в работу, но запроса не было).

        :param start_urls:       с каких страниц начать (глубина 0)
        :param max_pages:        сколько страниц взять в работу максимум (включая неудачные)
        :param same_domain_only: ходить только по доменам стартовых URL
        :param include_patterns: регулярки; если заданы, ссылка должна совпасть хотя бы с одной
        :param exclude_patterns: регулярки; совпавшие ссылки отбрасываются
        :param progress_every:   писать прогресс в лог через каждые N завершённых страниц
        :return: {url: результат парсинга страницы} — копия self.processed_urls
        """
        if max_pages < 1:
            raise ValueError("max_pages должен быть больше 0")
        if progress_every < 1:
            raise ValueError("progress_every должен быть больше 0")

        queue = CrawlerQueue()
        url_filter = UrlFilter(
            start_urls=start_urls,
            same_domain_only=same_domain_only,
            include_patterns=include_patterns,
            exclude_patterns=exclude_patterns,
        )
        for url in start_urls:
            queue.add_url(url, depth=0)

        self.visited_urls = set()
        self.processed_urls = {}
        self.failed_urls = {}
        self.blocked_urls = set()
        self.error_details = {}
        self.metrics = FetchMetrics()
        self.retry_strategy.stats.reset()
        # TODO (день 6): обнулить self.storage_saved и self.storage_errors — счётчики за этот обход
        started = time.perf_counter()
        logger.info(
            "Старт обхода: %s стартовых URL, max_pages=%s, max_depth=%s", len(start_urls), max_pages, self.max_depth
        )

        def finish(url: str, page: Optional[dict] = None, error: Optional[str] = None) -> None:
            """Отметить страницу завершённой (с результатом парсинга или ошибкой) и вывести прогресс."""
            if error is None:
                queue.mark_processed(url)
                self.processed_urls[url] = page or {}
            elif error == ROBOTS_BLOCKED:
                queue.mark_failed(url, error)
                self.blocked_urls.add(url)
            else:
                queue.mark_failed(url, error)
                self.failed_urls[url] = error
            done = len(self.processed_urls) + len(self.failed_urls) + len(self.blocked_urls)
            if done % progress_every == 0:
                self._log_progress(queue, started, max_pages)

        async def handle(url: str) -> None:
            result = await self.fetch(url)
            if not result.ok:
                finish(url, error=result.error or "unknown error")
                return

            try:
                page = await self.parser.parse_html(result.content, url)
            except Exception as error:  # страница загрузилась, но не разобралась — ParseError, без повторов
                parse_error = ParseError(f"{type(error).__name__}: {error}", url=url, status=result.status)
                self.retry_strategy.stats.record_error(parse_error)
                self._save_error(url, parse_error, attempts=result.attempts, elapsed=result.elapsed)
                logger.error("Ошибка парсинга %s: %s", url, parse_error)
                finish(url, error=str(parse_error))
                return

            depth = queue.get_depth(url)
            if depth < self.max_depth:
                for link in page.get("links", []):
                    if url_filter.allows(link):
                        queue.add_url(link, priority=-(depth + 1), depth=depth + 1)
            finish(url, page=page)
            # TODO (день 6): автосохранение после каждой страницы:
            #     if self.storage is not None:
            #         await self._store_page(url, page, result)
            # Именно ПОСЛЕ finish: страница уже в processed_urls, и даже если запись упадёт,
            # результат обхода не потеряется. Ссылки уже в очереди — другие воркеры не ждут записи.

        async def worker() -> None:
            while (url := await queue.get_next()) is not None:
                # лимит считаем до первого await: другие воркеры не успеют вклиниться
                self.visited_urls.add(url)
                if len(self.visited_urls) >= max_pages:
                    queue.stop()  # ждущие воркеры получат None, новых URL никто не возьмёт
                # TODO (день 7): считать активные задачи для прогресс-бара:
                #     self.active_tasks += 1  перед try, а  self.active_tasks -= 1  в finally
                #     (finally — чтобы счётчик не «утёк» при ошибке или отмене).
                try:
                    await handle(url)
                except Exception as error:  # ошибка парсинга не должна останавливать воркер
                    logger.exception("Ошибка обработки %s", url)
                    finish(url, error=f"{type(error).__name__}: {error}")

        workers = [asyncio.create_task(worker()) for _ in range(min(self.max_concurrent, max_pages))]
        try:
            await asyncio.gather(*workers)
        finally:
            for task in workers:  # при отмене crawl() или неожиданной ошибке не оставляем «висящих» воркеров
                task.cancel()

        # TODO (день 6): дописать остаток буфера хранилища:
        #     if self.storage is not None:
        #         try:
        #             await self.storage.flush()
        #         except Exception as error:   — ошибка записи не должна ронять crawl()
        #             self.storage_errors += 1
        #             logger.error("Ошибка сохранения (flush): %s", error)
        # Почему flush, а не close: хранилище передал пользователь — может, он запустит ещё один crawl()
        # в тот же файл. Закрывает его AsyncCrawler.close() (или сам пользователь через async with).

        elapsed = time.perf_counter() - started
        self.crawl_stats = {
            "visited": len(self.visited_urls),
            "processed": len(self.processed_urls),
            "failed": len(self.failed_urls),
            "blocked_by_robots": len(self.blocked_urls),
            "queued_left": queue.get_stats()["queued"],
            "elapsed": elapsed,
            "pages_per_second": len(self.visited_urls) / elapsed if elapsed > 0 else 0.0,
            "requests": self.metrics.requests,
            "retries": self.metrics.retries,
            "requests_per_second": self.metrics.requests / elapsed if elapsed > 0 else 0.0,
            "avg_wait": self.metrics.avg_wait,
            "avg_response_time": self.metrics.avg_response_time,
            "errors": self.error_stats,
            # TODO (день 6): "storage": {"saved": self.storage_saved, "errors": self.storage_errors},
        }
        logger.info(
            "Обход завершён: обработано %s, ошибок %s, запрещено robots.txt %s, осталось в очереди %s, "
            "%.2f с (%.1f стр/с)",
            self.crawl_stats["processed"],
            self.crawl_stats["failed"],
            self.crawl_stats["blocked_by_robots"],
            self.crawl_stats["queued_left"],
            elapsed,
            self.crawl_stats["pages_per_second"],
        )
        logger.info(
            "Запросы: %s (повторов %s), %.2f запр/с, средняя пауза лимитера %.3f с, средний ответ %.3f с",
            self.crawl_stats["requests"],
            self.crawl_stats["retries"],
            self.crawl_stats["requests_per_second"],
            self.crawl_stats["avg_wait"],
            self.crawl_stats["avg_response_time"],
        )
        errors = self.crawl_stats["errors"]
        if errors["errors_by_type"]:
            logger.info(
                "Ошибки по типам: %s; успешных повторов %s, среднее время на повтор %.2f с, постоянных ошибок %s",
                errors["errors_by_type"],
                errors["successful_retries"],
                errors["avg_retry_time"],
                len(errors["permanent_errors"]),
            )
        return dict(self.processed_urls)

    @property
    def error_stats(self) -> dict:
        """Статистика ошибок: по типам, повторы, среднее время на повтор, URL с постоянными ошибками."""
        stats = self.retry_strategy.stats.to_dict()
        stats["circuit_breaker_trips"] = self.circuit_breaker.trips if self.circuit_breaker else 0
        stats["open_domains"] = self.circuit_breaker.open_domains if self.circuit_breaker else []
        return stats

    async def _store_page(self, url: str, page: dict, result: FetchResult) -> None:
        """Сохранить страницу в self.storage стандартной записью. Исключения наружу не выбрасывает (день 6)."""
        # TODO 1. record = make_record(url, page, status_code=result.status, content_type=result.content_type)
        # TODO 2. try:
        #             await self.storage.save(record)
        #         except Exception as error:
        #             self.storage_errors += 1
        #             logger.error("Ошибка сохранения %s: %s", url, error)
        #         else:
        #             self.storage_saved += 1
        #     Повторы здесь НЕ нужны: BufferedStorage сам повторяет запись пакета (RetryStrategy внутри flush).
        #     Повторять save() снаружи нельзя — запись уже лежит в буфере, повтор положил бы её второй раз.
        #     except Exception (а не только StorageError): обход важнее сохранения, даже баг в хранилище
        #     не должен останавливать воркеры. CancelledError — не Exception, отмена пройдёт.
        raise NotImplementedError("TODO: AsyncCrawler._store_page")

    def _save_error(
        self, url: str, error: CrawlerError, attempts: int, elapsed: float, message: Optional[str] = None
    ) -> None:
        """Сохранить подробности ошибки в self.error_details (для отчёта)."""
        self.error_details[url] = {
            "type": type(error).__name__,
            "error": message or str(error),
            "status": error.status,
            "attempts": attempts,
            "elapsed": elapsed,
        }

    def _log_progress(self, queue: CrawlerQueue, started: float, max_pages: int) -> None:
        stats = queue.get_stats()
        logger.info(
            "Прогресс: взято %s/%s, обработано %s, ошибок %s, в работе %s, в очереди %s, %.1f с",
            len(self.visited_urls),
            max_pages,
            stats["processed"],
            stats["failed"],
            stats["in_flight"],
            stats["queued"],
            time.perf_counter() - started,
        )

    # ------------------------------------------------------------------ #
    # Вежливость: robots.txt
    # ------------------------------------------------------------------ #

    async def _allowed_by_robots(self, url: str) -> bool:
        """Загрузить robots.txt хоста (один раз), передать Crawl-delay в лимитер и проверить URL."""
        try:
            await self.robots.fetch_robots(url, await self._get_session(), timeout=self.timeout)
        except ValueError:  # URL без хоста — пусть обычная загрузка вернёт понятную ошибку
            return True

        delay = self.robots.get_crawl_delay(url, self.user_agent)
        domain = get_domain(url)
        if delay > self.rate_limiter.crawl_delays.get(domain, 0.0):
            logger.info("Crawl-delay %.1f с для %s (из robots.txt)", delay, domain)
            self.rate_limiter.set_crawl_delay(domain, delay)

        return self.robots.can_fetch(url, self.user_agent)

    # ------------------------------------------------------------------ #
    # Загрузка
    # ------------------------------------------------------------------ #

    # TODO (день 7): вызывать self.on_result(result) для КАЖДОГО результата fetch().
    #     У fetch три выхода (robots.txt, circuit breaker, обычный), поэтому проще всего так:
    #     переименовать текущий fetch в _fetch_impl и добавить
    #         async def fetch(self, url: str) -> FetchResult:
    #             result = await self._fetch_impl(url)
    #             if self.on_result is not None:
    #                 try:
    #                     self.on_result(result)
    #                 except Exception:                       — сбой статистики не должен ломать загрузку
    #                     logger.exception("Ошибка в on_result для %s", url)
    #             return result
    async def fetch(self, url: str) -> FetchResult:
        """
        Загружает страницу и возвращает подробный результат. Исключения наружу не выбрасывает.

        Порядок: robots.txt (если respect_robots) → circuit breaker (если задан) →
        retry_strategy.execute_with_retry(одна попытка). Попытка бросает классифицированную ошибку
        (TransientError, NetworkError, PermanentError), стратегия решает, повторять ли, и ждёт паузу.
        Каждый повтор получает таймауты в timeout_factor раз больше. Пауза перед повтором — вне
        семафоров: ожидающий запрос не занимает слот. Итоговая ошибка сохраняется в error_details.
        """
        if self.respect_robots and not await self._allowed_by_robots(url):
            self.metrics.blocked_by_robots += 1
            logger.info("Запрещено robots.txt: %s", url)
            return FetchResult(url=url, error=ROBOTS_BLOCKED, blocked=True)

        domain = get_domain(url)
        if self.circuit_breaker is not None and not self.circuit_breaker.allow(domain):
            circuit_error = CircuitOpenError(
                f"Circuit open: {domain} (повтор через {self.circuit_breaker.retry_in(domain):.0f} с)", url=url
            )
            self.retry_strategy.stats.record_error(circuit_error)
            self._save_error(url, circuit_error, attempts=0, elapsed=0.0)
            logger.warning("Пропуск %s: %s", url, circuit_error)
            return FetchResult(url=url, error=str(circuit_error), error_type="CircuitOpenError")

        attempts = 0

        async def attempt() -> tuple[int, str]:
            nonlocal attempts
            timeout = self._timeout_for(attempts)
            attempts += 1
            return await self._fetch_once(url, timeout)

        started = time.perf_counter()
        try:
            status, content = await self.retry_strategy.execute_with_retry(attempt)
        except CrawlerError as error:
            result = FetchResult(
                url=url,
                status=error.status,
                error=_describe(error),
                error_type=type(error).__name__,
                retryable=isinstance(error, self.retry_strategy.retry_on),
                retry_after=error.retry_after,
            )
            result.attempts = attempts
            result.elapsed = time.perf_counter() - started
            self._save_error(url, error, attempts=attempts, elapsed=result.elapsed, message=result.error)
            if self.circuit_breaker is not None:
                # сайт «болен» только при временных и сетевых ошибках; 404 — ответ живого сервера
                if isinstance(error, (TransientError, NetworkError)):
                    self.circuit_breaker.record_failure(domain)
                else:
                    self.circuit_breaker.record_success(domain)
        else:
            result = FetchResult(url=url, content=content, status=status, attempts=attempts)
            result.elapsed = time.perf_counter() - started
            if self.circuit_breaker is not None:
                self.circuit_breaker.record_success(domain)

        self.metrics.retries += max(0, attempts - 1)
        return result

    async def fetch_or_raise(self, url: str) -> str:
        """Одна попытка загрузки без повторов; при ошибке бросает TransientError / NetworkError / PermanentError.

        Удобна для RetryStrategy: strategy.execute_with_retry(crawler.fetch_or_raise, url).
        (fetch_url для этого не годится — он «проглатывает» ошибки и возвращает "".)
        """
        _, content = await self._fetch_once(url, self.timeout)
        return content

    async def _fetch_once(self, url: str, timeout: aiohttp.ClientTimeout) -> tuple[int, str]:
        """Одна попытка: семафоры → пауза RateLimiter → HTTP-запрос → (статус, текст) или CrawlerError."""
        async with self.semaphore_manager.acquire(url):
            # лимитер внутри семафора: иначе запросы, долго ждавшие слот, стартовали бы пачкой
            wait_started = time.perf_counter()
            await self.rate_limiter.acquire(get_domain(url))
            self.metrics.wait_time += time.perf_counter() - wait_started

            started = time.perf_counter()
            try:
                session = await self._get_session()
                logger.debug("Начало загрузки: %s", url)
                self.metrics.requests += 1
                # timeout передаём в запрос, чтобы изменение self.timeout действовало и на открытую сессию
                async with session.get(url, timeout=timeout) as response:
                    response.raise_for_status()
                    content = await response.text()
                    logger.debug("Успешно загружено: %s (статус %s)", url, response.status)
                    # TODO (день 6): вернуть ещё и response.content_type ("text/html" — без "; charset=…"):
                    #     return response.status, content, response.content_type
                    # и поправить всех, кто распаковывает результат: attempt() и аннотации в fetch()
                    # (status, content, content_type = ... → FetchResult(..., content_type=content_type)),
                    # fetch_or_raise (_, content, _ = ...) и аннотацию -> tuple[int, str, str] здесь.
                    return response.status, content
            except Exception as error:  # CancelledError — не Exception, отмена пролетает мимо
                crawler_error = classify_exception(error, url)
                if isinstance(error, aiohttp.ClientResponseError):
                    crawler_error.retry_after = _parse_retry_after(error.headers)
                logger.debug("Попытка загрузки %s не удалась: %s", url, _describe_exception(error))
                raise crawler_error from error
            finally:
                self.metrics.response_time += time.perf_counter() - started

    async def fetch_url(self, url: str) -> str:
        """Загружает страницу; при любой ошибке возвращает пустую строку."""
        return (await self.fetch(url)).content

    async def fetch_all(self, urls: list[str]) -> dict[str, FetchResult]:
        """Параллельно загружает список URL с подробными результатами."""
        results = await asyncio.gather(*(self.fetch(url) for url in urls))
        return dict(zip(urls, results))

    async def fetch_urls(self, urls: list[str]) -> dict[str, str]:
        """Параллельно загружает список URL: {url: html}, пустая строка при ошибке."""
        return {url: result.content for url, result in (await self.fetch_all(urls)).items()}

    async def close(self) -> None:
        self.robots.cancel_pending()
        # TODO (день 6): закрыть хранилище (дописать буфер, закрыть файл/БД), не роняя close():
        #     if self.storage is not None:
        #         try:
        #             await self.storage.close()
        #         except Exception as error:
        #             logger.error("Ошибка при закрытии хранилища: %s", error)
        # Сессию закрываем в любом случае — поэтому ошибку хранилища ловим, а не пробрасываем.
        if self.session and not self.session.closed:
            await self.session.close()
            logger.info("HTTP-сессия закрыта")

    # ------------------------------------------------------------------ #
    # Загрузка + парсинг
    # ------------------------------------------------------------------ #

    async def fetch_and_parse(self, url: str) -> dict:
        """
        Загружает и парсит страницу.

        :return: {"url", "title", "text", "links", "metadata", "images", "headings", "tables", "lists"}
                 или {} если страницу не удалось загрузить
        """
        logger.info("Получение HTML и парсинг: %s", url)
        html = await self.fetch_url(url)
        if not html:
            logger.warning("Страница не загружена, парсинг пропущен: %s", url)
            return {}

        result = await self.parser.parse_html(html, url)
        if not result:
            logger.warning("Не удалось распарсить страницу: %s", url)
            return {}

        logger.info("Успешно обработана страница: %s", url)
        return result


def _parse_retry_after(headers) -> Optional[float]:
    """Retry-After в секундах ("120"); дату и мусор игнорируем."""
    value = (headers or {}).get("Retry-After", "")
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds >= 0 else None


def _describe_exception(error: BaseException) -> str:
    """Короткий текст исходной ошибки: "HTTP 404", "Timeout", "ClientConnectorError: …"."""
    if isinstance(error, aiohttp.ClientResponseError):
        return f"HTTP {error.status}"
    if isinstance(error, asyncio.TimeoutError):
        return "Timeout"
    return f"{type(error).__name__}: {error}"


def _describe(error: CrawlerError) -> str:
    """Текст для FetchResult.error и failed_urls: по исходной ошибке aiohttp, если она есть (raise … from …)."""
    return _describe_exception(error.__cause__) if error.__cause__ is not None else str(error)
