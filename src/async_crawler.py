import asyncio
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Optional

import aiohttp

from crawler_queue import CrawlerQueue
from html_parser import HTMLParser
from rate_limiter import RateLimiter, backoff_delay
from robots_parser import RobotsParser
from semaphore_manager import SemaphoreManager
from url_filter import UrlFilter, get_domain

# Настройка вывода логов (logging.basicConfig) делается в точке запуска — в demo-скриптах
logger = logging.getLogger(__name__)

ROBOTS_BLOCKED = "Blocked by robots.txt"

# HTTP-статусы, при которых имеет смысл повторить запрос: перегрузка и временные ошибки сервера
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


@dataclass
class FetchResult:
    """Результат загрузки одной страницы"""

    url: str
    content: str = ""
    status: Optional[int] = None  # HTTP-статус; None, если ответа не было (таймаут, сеть, robots.txt)
    error: Optional[str] = None  # тип и текст ошибки; None при успехе
    elapsed: float = 0.0  # секунды (последней попытки)
    attempts: int = 0  # сколько HTTP-запросов сделано (с повторами); 0 — запрос не отправлялся
    blocked: bool = False  # запрещено robots.txt
    retryable: bool = False  # ошибка временная: 429, 5xx, таймаут, обрыв соединения
    retry_after: Optional[float] = None  # заголовок Retry-After (секунды), если сервер его прислал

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

    После crawl() результаты последнего обхода лежат в атрибутах:
        visited_urls:   все URL, взятые в работу;
        processed_urls: {url: результат HTMLParser.parse_html} для успешно загруженных и распарсенных;
        failed_urls:    {url: текст ошибки} для неудачных;
        blocked_urls:   URL, запрещённые robots.txt (в failed_urls не попадают);
        crawl_stats:    сводка (страницы, ошибки, время, скорость, запросы, повторы, паузы).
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

        self.max_concurrent = max_concurrent
        self.per_domain = per_domain
        self.max_depth = max_depth
        self.headers = dict(headers or {})
        if user_agent is not None:
            self.headers["User-Agent"] = user_agent
        self.user_agent: str = self.headers.get("User-Agent", "*")
        self.semaphore_manager = SemaphoreManager(max_concurrent=max_concurrent, per_domain=per_domain)
        self.session: Optional[aiohttp.ClientSession] = None
        self.timeout = aiohttp.ClientTimeout(**self.TIMEOUTS)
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
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay
        self.retry_max_delay = retry_max_delay
        self.metrics = FetchMetrics()

        # результаты последнего crawl()
        self.visited_urls: set[str] = set()
        self.processed_urls: dict[str, dict] = {}
        self.failed_urls: dict[str, str] = {}
        self.blocked_urls: set[str] = set()
        self.crawl_stats: dict = {}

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
        self.metrics = FetchMetrics()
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

            page = await self.parser.parse_html(result.content, url)
            depth = queue.get_depth(url)
            if depth < self.max_depth:
                for link in page.get("links", []):
                    if url_filter.allows(link):
                        queue.add_url(link, priority=-(depth + 1), depth=depth + 1)
            finish(url, page=page)

        async def worker() -> None:
            while (url := await queue.get_next()) is not None:
                # лимит считаем до первого await: другие воркеры не успеют вклиниться
                self.visited_urls.add(url)
                if len(self.visited_urls) >= max_pages:
                    queue.stop()  # ждущие воркеры получат None, новых URL никто не возьмёт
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
        return dict(self.processed_urls)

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

    async def fetch(self, url: str) -> FetchResult:
        """
        Загружает страницу и возвращает подробный результат. Исключения наружу не выбрасывает.

        Порядок: robots.txt (если respect_robots) → попытка загрузки → при временной ошибке пауза
        backoff_delay (или Retry-After от сервера) и новая попытка, всего до 1 + max_retries попыток.
        Пауза перед повтором — вне семафоров: ожидающий запрос не занимает слот.
        """
        if self.respect_robots and not await self._allowed_by_robots(url):
            self.metrics.blocked_by_robots += 1
            logger.info("Запрещено robots.txt: %s", url)
            return FetchResult(url=url, error=ROBOTS_BLOCKED, blocked=True)

        attempt = 0
        while True:
            result = await self._fetch_once(url)
            result.attempts = attempt + 1
            if result.ok or not result.retryable or attempt >= self.max_retries:
                return result

            delay = backoff_delay(attempt, base=self.retry_base_delay, max_delay=self.retry_max_delay)
            if result.retry_after is not None:
                delay = min(max(delay, result.retry_after), self.retry_max_delay)
            attempt += 1
            self.metrics.retries += 1
            logger.warning("Повтор %s/%s для %s через %.2f с (%s)", attempt, self.max_retries, url, delay, result.error)
            await asyncio.sleep(delay)

    async def _fetch_once(self, url: str) -> FetchResult:
        """Одна попытка: семафоры → пауза RateLimiter → HTTP-запрос."""
        async with self.semaphore_manager.acquire(url):
            # лимитер внутри семафора: иначе запросы, долго ждавшие слот, стартовали бы пачкой
            wait_started = time.perf_counter()
            await self.rate_limiter.acquire(get_domain(url))
            self.metrics.wait_time += time.perf_counter() - wait_started

            started = time.perf_counter()
            result = FetchResult(url=url)
            try:
                session = await self._get_session()
                logger.debug("Начало загрузки: %s", url)
                self.metrics.requests += 1
                # timeout передаём в запрос, чтобы изменение self.timeout действовало и на открытую сессию
                async with session.get(url, timeout=self.timeout) as response:
                    result.status = response.status
                    response.raise_for_status()
                    result.content = await response.text()
                    logger.debug("Успешно загружено: %s (статус %s)", url, response.status)

            except aiohttp.ClientResponseError as error:
                result.error = f"HTTP {error.status}"
                result.retryable = error.status in RETRY_STATUSES
                result.retry_after = _parse_retry_after(error.headers)
                logger.warning("HTTP ошибка для %s: статус %s", url, error.status)
            except asyncio.TimeoutError:
                result.error = "Timeout"
                result.retryable = True
                logger.warning("Таймаут при загрузке %s", url)
            except aiohttp.ClientConnectionError as error:  # отказ в соединении, обрыв, сервер закрыл сокет
                result.error = f"{type(error).__name__}: {error}"
                result.retryable = True
                logger.warning("Сетевая ошибка для %s: %s: %s", url, type(error).__name__, error)
            except aiohttp.ClientError as error:  # битый URL и прочее — повтор не поможет
                result.error = f"{type(error).__name__}: {error}"
                logger.warning("Ошибка запроса для %s: %s: %s", url, type(error).__name__, error)
            except Exception as error:  # например, не удалось декодировать ответ
                result.error = f"{type(error).__name__}: {error}"
                logger.error("Непредвиденная ошибка для %s: %s: %s", url, type(error).__name__, error)
            finally:
                result.elapsed = time.perf_counter() - started
                self.metrics.response_time += result.elapsed

            if not result.ok:
                result.content = ""
            return result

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
