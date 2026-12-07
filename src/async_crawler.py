import asyncio
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Optional

import aiohttp

from crawler_queue import CrawlerQueue
from html_parser import HTMLParser
from semaphore_manager import SemaphoreManager
from url_filter import UrlFilter

# Настройка вывода логов (logging.basicConfig) делается в точке запуска — в demo-скриптах
logger = logging.getLogger(__name__)


@dataclass
class FetchResult:
    """Результат загрузки одной страницы"""

    url: str
    content: str = ""
    status: Optional[int] = None  # HTTP-статус; None, если ответа не было (таймаут, сеть)
    error: Optional[str] = None  # тип и текст ошибки; None при успехе
    elapsed: float = 0.0  # секунды

    @property
    def ok(self) -> bool:
        return self.error is None


class AsyncCrawler:
    """
    Асинхронный краулер.

    Args:
        max_concurrent: Максимальное количество одновременных запросов.
        headers: Заголовки по умолчанию для всех запросов (например, User-Agent).
        per_domain: Максимум одновременных запросов к одному домену.
        max_depth: Глубина обхода в crawl(): 0 — только стартовые страницы,
            1 — плюс страницы по ссылкам с них, и так далее.

    После crawl() результаты последнего обхода лежат в атрибутах:
        visited_urls:   все URL, взятые в работу;
        processed_urls: {url: результат HTMLParser.parse_html} для успешно загруженных и распарсенных;
        failed_urls:    {url: текст ошибки} для неудачных;
        crawl_stats:    сводка (страницы, ошибки, время, скорость).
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
    ):
        """
        :param max_concurrent: сколько запросов всего выполняется одновременно
        :param headers:        HTTP-заголовки для всех запросов
        :param per_domain:     сколько запросов одновременно к одному домену;
                               по умолчанию = max_concurrent (лимит на домен не действует)
        :param max_depth:      глубина обхода в crawl(); 0 — только стартовые страницы
        """
        if max_concurrent < 1:
            raise ValueError("max_concurrent должен быть больше 0")
        if per_domain is None:
            per_domain = max_concurrent
        if per_domain < 1:
            raise ValueError("per_domain должен быть больше 0")
        if max_depth < 0:
            raise ValueError("max_depth не может быть отрицательным")

        self.max_concurrent = max_concurrent
        self.per_domain = per_domain
        self.max_depth = max_depth
        self.headers = dict(headers or {})
        self.semaphore_manager = SemaphoreManager(max_concurrent=max_concurrent, per_domain=per_domain)
        self.session: Optional[aiohttp.ClientSession] = None
        self.timeout = aiohttp.ClientTimeout(**self.TIMEOUTS)
        self.parser = HTMLParser()

        # результаты последнего crawl()
        self.visited_urls: set[str] = set()
        self.processed_urls: dict[str, dict] = {}
        self.failed_urls: dict[str, str] = {}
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
        started = time.perf_counter()
        logger.info(
            "Старт обхода: %s стартовых URL, max_pages=%s, max_depth=%s", len(start_urls), max_pages, self.max_depth
        )

        def finish(url: str, page: Optional[dict] = None, error: Optional[str] = None) -> None:
            """Отметить страницу завершённой (с результатом парсинга или ошибкой) и вывести прогресс."""
            if error is None:
                queue.mark_processed(url)
                self.processed_urls[url] = page or {}
            else:
                queue.mark_failed(url, error)
                self.failed_urls[url] = error
            done = len(self.processed_urls) + len(self.failed_urls)
            if done % progress_every == 0:
                self._log_progress(queue, started, max_pages)

        async def handle(url: str) -> None:
            result = await self.fetch(url)
            if not result.ok:
                finish(url, error=result.error or "unknown error")
                return

            page = await self.parser.parse_html(result.content, url)
            self.processed_urls[url] = page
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
            "queued_left": queue.get_stats()["queued"],
            "elapsed": elapsed,
            "pages_per_second": len(self.visited_urls) / elapsed if elapsed > 0 else 0.0,
        }
        logger.info(
            "Обход завершён: обработано %s, ошибок %s, осталось в очереди %s, %.2f с (%.1f стр/с)",
            self.crawl_stats["processed"],
            self.crawl_stats["failed"],
            self.crawl_stats["queued_left"],
            elapsed,
            self.crawl_stats["pages_per_second"],
        )
<<<<<<< HEAD
        return self.processed_urls.copy()
=======
        return dict(self.processed_urls)
>>>>>>> 40ba0b5c62f8c3110d81f0de6321481174311ecb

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
    # Загрузка
    # ------------------------------------------------------------------ #

    async def fetch(self, url: str) -> FetchResult:
        """Загружает страницу и возвращает подробный результат. Исключения наружу не выбрасывает."""
        async with self.semaphore_manager.acquire(url):
            started = time.perf_counter()
            result = FetchResult(url=url)
            try:
                session = await self._get_session()
                logger.debug("Начало загрузки: %s", url)
                # timeout передаём в запрос, чтобы изменение self.timeout действовало и на открытую сессию
                async with session.get(url, timeout=self.timeout) as response:
                    result.status = response.status
                    response.raise_for_status()
                    result.content = await response.text()
                    logger.debug("Успешно загружено: %s (статус %s)", url, response.status)

            except aiohttp.ClientResponseError as error:
                result.error = f"HTTP {error.status}"
                logger.warning("HTTP ошибка для %s: статус %s", url, error.status)
            except asyncio.TimeoutError:
                result.error = "Timeout"
                logger.warning("Таймаут при загрузке %s", url)
            except aiohttp.ClientError as error:
                result.error = f"{type(error).__name__}: {error}"
                logger.warning("Сетевая ошибка для %s: %s: %s", url, type(error).__name__, error)
            except Exception as error:  # например, не удалось декодировать ответ
                result.error = f"{type(error).__name__}: {error}"
                logger.error("Непредвиденная ошибка для %s: %s: %s", url, type(error).__name__, error)
            finally:
                result.elapsed = time.perf_counter() - started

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
