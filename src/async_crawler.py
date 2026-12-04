import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Optional

import aiohttp

from html_parser import HTMLParser
from crawler_queue import CrawlerQueue
from url_filter import UrlFilter
from semaphore_manager import SemaphoreManager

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
    """

    TIMEOUTS = {
        "total": 30,
        "connect": 10,
        "sock_read": 15,
    }

    def __init__(
        self,
        max_concurrent: int = 10,
        max_depth: int = 0,
        headers: Optional[dict] = None,
        per_domain: Optional[int] = None,
    ):
        """
        :param max_concurrent: сколько запросов всего выполняется одновременно
        :param headers:        HTTP-заголовки для всех запросов
        :param per_domain:     сколько запросов одновременно к одному домену;
                               по умолчанию = max_concurrent (лимит на домен не действует)
        """
        if max_concurrent < 1:
            raise ValueError("max_concurrent должен быть больше 0")
        if per_domain is None:
            per_domain = max_concurrent
        if per_domain < 1:
            raise ValueError("per_domain должен быть больше 0")

        self.max_concurrent = max_concurrent
        self.per_domain = per_domain
        self.max_depth = max_depth
        self.headers = dict(headers or {})
        self.semaphore_manager = SemaphoreManager(max_concurrent=max_concurrent, per_domain=per_domain)
        self.session: Optional[aiohttp.ClientSession] = None
        self.timeout = aiohttp.ClientTimeout(**self.TIMEOUTS)
        self.parser = HTMLParser()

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
    ) -> set[str]:
        queue = CrawlerQueue()
        url_filter = UrlFilter(start_urls=start_urls, same_domain_only=same_domain_only)
        for url in start_urls:
            queue.add_url(url, depth=0)

        processed: set[str] = set()
        taken = 0  # сколько страниц взято в работу

        async def worker() -> None:
            nonlocal taken
            while (url := await queue.get_next()) is not None:
                # 1. лимит страниц
                if taken >= max_pages:
                    queue.stop()
                    break
                taken += 1

                # 2. загрузка
                result = await self.fetch(url)
                if not result.ok:
                    queue.mark_failed(url, result.error)
                    continue

                # 3. ссылки → в очередь
                page = await self.parser.parse_html(result.content, url)
                depth = queue.get_depth(url)
                if depth < self.max_depth:
                    for link in page.get("links", []):
                        if url_filter.allows(link):
                            queue.add_url(link, depth=depth + 1)

                queue.mark_processed(url)
                processed.add(url)

        workers = [asyncio.create_task(worker()) for _ in range(self.max_concurrent)]
        await asyncio.gather(*workers)
        return processed
        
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
                logger.info("Начало загрузки: %s", url)
                # timeout передаём в запрос, чтобы изменение self.timeout действовало и на открытую сессию
                async with session.get(url, timeout=self.timeout) as response:
                    result.status = response.status
                    response.raise_for_status()
                    result.content = await response.text()
                    logger.info("Успешно загружено: %s (статус %s)", url, response.status)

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
