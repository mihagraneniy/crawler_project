
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser


class RobotsParser:
    """
    Синхронный парсер robots.txt.

    Правила хранятся отдельно для каждой схемы, хоста и порта.

    Если правила для хоста ещё не загружены,
    can_fetch() возвращает True.

    Если Crawl-delay не указан,
    get_crawl_delay() возвращает 0.0.
    """

    def __init__(self) -> None:
        self.parsers: dict[str, RobotFileParser] = {}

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

