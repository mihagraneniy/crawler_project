
import asyncio
import aiohttp
import logging
from typing import Optional


# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)

logger = logging.getLogger(__name__)

class AsyncCrawler():
    """
    Инициализация асинхронного краулера.
    Args:
        max_concurrent: Максимальное количество
                        одновременных запросов.
    """

    TIMEOUTS = {
        "total": 30, 
        "connect": 10, 
        "sock_read":15
    }

    DEFAULT_TIMEOUT = 15

    def __init__(self, max_concurrent: int = 10):
        
        if max_concurrent < 1:
            raise ValueError("max_concurrent должен быть больше 0")
        
        self.max_concurrent = max_concurrent
        self.semaphore = asyncio.Semaphore(max_concurrent)
        self.session: Optional[aiohttp.ClientSession] = None
        self.timeout = aiohttp.ClientTimeout(
            total= AsyncCrawler.TIMEOUTS.get('total', AsyncCrawler.DEFAULT_TIMEOUT), 
            connect= AsyncCrawler.TIMEOUTS.get('connect', AsyncCrawler.DEFAULT_TIMEOUT), 
            sock_read=AsyncCrawler.TIMEOUTS.get('sock_read', AsyncCrawler.DEFAULT_TIMEOUT)
            )

    async def _get_session(self) -> aiohttp.ClientSession:
        if self.session is None or self.session.closed:
            logger.info("Создаем HTTP-Коннектор")
            connector = aiohttp.TCPConnector(
                limit=self.max_concurrent
            )
            
            logger.info("Создаем HTTP-Сессию")
            self.session = aiohttp.ClientSession(
                timeout=self.timeout,
                connector=connector
            )

        return self.session


    async def fetch_url(self, url: str) -> str:
        async with self.semaphore:
            try:
                session = await self._get_session()
                logger.info("Начало загрузки: %s", url)

                async with session.get(url) as response:
                    response.raise_for_status()
                    content = await response.text()
                    logger.info("Успешно загружено: %s", url)
                    
                    return content    

            except aiohttp.ClientResponseError as error:
                # HTTP-ошибки
                logger.warning("HTTP ошибка для %s: статус %s", url, error.status)
                return ""
            except asyncio.TimeoutError:
                # Таймауты
                logger.warning("Таймаут при загрузке %s", url)
                return ""          

            except aiohttp.ClientError as error:
                # Сетевые ошибки
                logger.warning("Сетевая ошибка для %s: %s", url, error)
                return "" 
            

    async def fetch_urls(self, urls: list[str]) -> dict[str, str]:
        tasks = [self.fetch_url(url) for url in urls]
        result = await asyncio.gather(*tasks)
        return dict(zip(urls, result))

    
    async def close(self) -> None:
        if self.session and not self.session.closed:    
            await self.session.close()
            logger.info("HTTP - сессия закрыта")