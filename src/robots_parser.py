"""Правила robots.txt: разбор (RobotsParser.parse) и асинхронная загрузка с кэшем (fetch_robots).

Разбор построен на urllib.robotparser, поэтому наследует его особенности:
- порядок Allow/Disallow зависит от версии Python: старый robotparser берёт первое совпавшее
  правило, новый (RFC 9309, с шаблонами * и $) — самое длинное;
- Crawl-delay принимается только целым числом: "0.5" молча игнорируется;
- если у бота есть своя группа без Crawl-delay, значение из группы "*" к нему не применяется.

Метод read() из urllib.robotparser не используется: он синхронный и заблокировал бы event loop.
Файл скачивает aiohttp, а RobotFileParser только разбирает текст.
"""

import asyncio
import logging
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import aiohttp

logger = logging.getLogger(__name__)


class RobotsParser:
    """
    Парсер robots.txt.

    Правила хранятся отдельно для каждой схемы, хоста и порта.

    Если правила для хоста ещё не загружены,
    can_fetch() возвращает True.

    Если Crawl-delay не указан,
    get_crawl_delay() возвращает 0.0.

    URL без хоста (mailto:, относительный путь) — ValueError.
    """

    def __init__(self) -> None:
        self.parsers: dict[str, RobotFileParser] = {}
        # хост → задача загрузки robots.txt; одна на хост, сколько бы корутин ни спросили
        self._tasks: dict[str, asyncio.Task[dict]] = {}

    @staticmethod
    def _host_key(url: str) -> str:
        """Формирует ключ по схеме, имени хоста и порту."""
        parts = urlparse(url)

        if parts.hostname is None:
            raise ValueError(f"Invalid URL: {url}")

        key = f"{parts.scheme}://{parts.hostname}"

        if parts.port is not None:
            key += f":{parts.port}"

        return key

    def _get_parser(self, url: str) -> RobotFileParser | None:
        """Возвращает парсер для URL или None."""
        return self.parsers.get(self._host_key(url))

    def parse(self, base_url: str, text: str) -> None:
        """Разбирает robots.txt и сохраняет правила для хоста."""
        key = self._host_key(base_url)

        parser = RobotFileParser()
        parser.parse(text.splitlines())

        self.parsers[key] = parser

    def can_fetch(
        self,
        url: str,
        user_agent: str = "*"
    ) -> bool:
        """Проверяет, разрешён ли доступ к URL."""
        parser = self._get_parser(url)

        return True if parser is None else parser.can_fetch(user_agent, url)

    def get_crawl_delay(
        self,
        url: str,
        user_agent: str = "*"
    ) -> float:
        """Возвращает Crawl-delay или 0.0, если он не задан."""
        parser = self._get_parser(url)

        if parser is None:
            return 0.0

        delay = parser.crawl_delay(user_agent)

        return float(delay) if delay is not None else 0.0

    # ------------------------------------------------------------------ #
    # Загрузка
    # ------------------------------------------------------------------ #

    async def fetch_robots(
        self,
        base_url: str,
        session: aiohttp.ClientSession,
        timeout: aiohttp.ClientTimeout | None = None,
    ) -> dict:
        """
        Загружает robots.txt хоста (один раз) и сохраняет правила.

        Повторные и одновременные вызовы для того же хоста в сеть не ходят: задача загрузки
        кладётся в self._tasks до первого await, поэтому все остальные ждут ту же задачу.

        Политика: 200 — правила из файла; 4xx — файла нет, можно всё;
        5xx или сетевая ошибка — можно всё + warning в лог. Исключения наружу не выбрасывает
        (кроме ValueError для URL без хоста).

        :param base_url: любой URL сайта — важны только схема, хост и порт
        :param session:  сессия aiohttp (её заголовки, в том числе User-Agent, уйдут в запрос)
        :param timeout:  таймаут запроса; по умолчанию — таймаут сессии
        :return: {"robots_url": str, "status": int | None, "found": bool, "error": str | None}
        """
        key = self._host_key(base_url)

        task = self._tasks.get(key)
        if task is None:
            # между проверкой и записью нет await — две корутины не создадут две задачи
            task = asyncio.create_task(self._download(key, session, timeout))
            self._tasks[key] = task

        # shield: если отменят одного из ждущих, общая загрузка для остальных продолжится
        return await asyncio.shield(task)

    async def _download(
        self,
        key: str,
        session: aiohttp.ClientSession,
        timeout: aiohttp.ClientTimeout | None,
    ) -> dict:
        robots_url = key + "/robots.txt"
        info: dict = {"robots_url": robots_url, "status": None, "found": False, "error": None}
        text = ""

        try:
            async with session.get(robots_url, timeout=timeout) as response:
                info["status"] = response.status
                if response.status == 200:
                    text = await response.text(errors="replace")
                    info["found"] = True
                elif 400 <= response.status < 500:
                    logger.info("robots.txt не найден (%s): %s — ограничений нет", response.status, robots_url)
                else:
                    info["error"] = f"HTTP {response.status}"
        except asyncio.TimeoutError:
            info["error"] = "Timeout"
        except Exception as error:  # сеть, битый ответ — краулер не должен падать из-за robots.txt
            info["error"] = f"{type(error).__name__}: {error}"

        if info["error"] is not None:
            logger.warning("Не удалось загрузить %s (%s) — считаем, что ограничений нет", robots_url, info["error"])

        self.parse(key, text)
        return info

    def cancel_pending(self) -> None:
        """Отменить незавершённые загрузки (например, при закрытии сессии краулера).

        Отменённые задачи убираются из кэша: следующий fetch_robots для хоста загрузит файл заново.
        """
        for key, task in list(self._tasks.items()):
            if not task.done():
                task.cancel()
                del self._tasks[key]
