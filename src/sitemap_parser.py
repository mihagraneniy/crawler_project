"""Загрузка и разбор sitemap.xml (день 7).

Два вида sitemap (https://www.sitemaps.org/protocol.html):

    обычный — список страниц:                индексный — список других sitemap:
    <urlset xmlns="http://www.sitemaps.org/   <sitemapindex xmlns="http://www.sitemaps.org/
            schemas/sitemap/0.9">                          schemas/sitemap/0.9">
      <url><loc>https://a.ru/</loc></url>       <sitemap><loc>https://a.ru/s1.xml</loc></sitemap>
      <url><loc>https://a.ru/x</loc></url>      <sitemap><loc>https://a.ru/s2.xml.gz</loc></sitemap>
    </urlset>                                 </sitemapindex>

Индексный sitemap обрабатывается рекурсивно; защита — от циклов (seen) и от глубины (max_depth).
Файл может быть сжат gzip (s2.xml.gz). Где искать sitemap сайта: строки "Sitemap: ..." в robots.txt,
иначе — /sitemap.xml в корне.
"""

import gzip
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import aiohttp

logger = logging.getLogger(__name__)

SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
GZIP_MAGIC = b"\x1f\x8b"  # первые байты любого gzip-файла
CHILD_TAGS = {"urlset": "url", "sitemapindex": "sitemap"}  # корневой тег → тег элементов списка


@dataclass
class SitemapEntries:
    """Результат разбора одного файла: страницы (urlset) и вложенные sitemap (sitemapindex)."""

    urls: list[str] = field(default_factory=list)
    sitemaps: list[str] = field(default_factory=list)


def _local_name(tag: str) -> str:
    """'{http://www.sitemaps.org/schemas/sitemap/0.9}url' → 'url' (пространство имён отбрасываем)."""
    return tag.rsplit("}", 1)[-1]


def parse_sitemap(content: str | bytes) -> SitemapEntries:
    """Разобрать XML sitemap: <urlset> → urls, <sitemapindex> → sitemaps.

    Пространство имён не обязательно (встречаются sitemap без xmlns) — сравниваем локальные имена тегов.
    Пустые <loc> и пробелы вокруг адреса игнорируются. Другие корневые теги — пустой результат.

    :raises ValueError: если это не XML
    """
    try:
        # принимает str и bytes; у bytes кодировка берётся из <?xml ... encoding="..."?>
        root = ET.fromstring(content)
    except ET.ParseError as error:
        raise ValueError(f"Некорректный XML sitemap: {error}") from error

    kind = _local_name(root.tag)
    child_name = CHILD_TAGS.get(kind)
    if child_name is None:
        return SitemapEntries()

    locs = []
    for child in root:
        if _local_name(child.tag) != child_name:
            continue
        for sub in child:
            if _local_name(sub.tag) == "loc":
                loc = (sub.text or "").strip()
                if loc:
                    locs.append(loc)

    if kind == "urlset":
        return SitemapEntries(urls=locs)
    return SitemapEntries(sitemaps=locs)


def sitemaps_from_robots(robots_text: str, base_url: str = "") -> list[str]:
    """Адреса из строк 'Sitemap: <url>' в robots.txt (регистр 'Sitemap' не важен; относительные — от base_url)."""
    found: dict[str, None] = {}  # упорядоченное множество: без дублей, порядок сохранён
    for raw_line in robots_text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line.lower().startswith("sitemap:"):
            continue
        value = line.split(":", 1)[1].strip()
        if value:
            found.setdefault(urljoin(base_url, value))
    return list(found)


class SitemapParser:
    """Загрузка sitemap с рекурсией по индексам.

    Ошибки (HTTP-статус не 200, сеть, битый XML, битый gzip) наружу не выбрасываются:
    пишутся в self.errors {url: текст} и в лог (warning), обход остальных sitemap продолжается.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession | None = None,
        *,
        max_depth: int = 3,
        max_urls: int = 50_000,
        timeout: float = 30.0,
        headers: dict | None = None,
    ) -> None:
        """
        :param session:   готовая сессия aiohttp (например, краулера); None — создать свою при первом запросе
        :param max_depth: сколько уровней индексов раскрывать (0 — только сам файл, без вложенных sitemap)
        :param max_urls:  остановиться, набрав столько URL страниц (50 000 — лимит одного sitemap по протоколу)
        :param timeout:   таймаут загрузки одного файла, с
        :param headers:   заголовки для своей сессии (User-Agent)
        """
        if max_depth < 0:
            raise ValueError("max_depth не может быть отрицательным")
        if max_urls < 1:
            raise ValueError("max_urls должен быть больше 0")
        self._session = session
        self._own_session = session is None  # свою сессию закрываем в close(), чужую — нет
        self.max_depth = max_depth
        self.max_urls = max_urls
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self.headers = dict(headers or {})
        self.errors: dict[str, str] = {}
        self.fetched: list[str] = []  # какие файлы sitemap загружены (по порядку)

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers=self.headers, timeout=self.timeout)
            self._own_session = True
        return self._session

    async def close(self) -> None:
        if self._own_session and self._session is not None and not self._session.closed:
            await self._session.close()

    async def __aenter__(self) -> "SitemapParser":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def fetch_sitemap(self, sitemap_url: str) -> list[str]:
        """Загрузить sitemap (обычный или индексный) и вернуть все URL страниц — без дублей, по порядку.

        Повторные вызовы независимы: errors и fetched очищаются в начале.
        """
        self.errors = {}
        self.fetched = []
        urls: dict[str, None] = {}  # dict как «упорядоченное множество»
        seen: set[str] = set()  # уже обработанные sitemap — защита от циклов A → B → A
        await self._collect(sitemap_url, depth=0, seen=seen, urls=urls)
        logger.info("Sitemap %s: %s URL из %s файлов", sitemap_url, len(urls), len(self.fetched))
        return list(urls)

    async def _collect(self, url: str, depth: int, seen: set[str], urls: dict[str, None]) -> None:
        """Загрузить один файл; страницы добавить в urls, вложенные sitemap обработать рекурсивно."""
        if url in seen or len(urls) >= self.max_urls:
            return
        seen.add(url)

        try:
            content = await self._download(url)
            entries = parse_sitemap(content)
        except (aiohttp.ClientError, TimeoutError, ValueError, OSError, EOFError) as error:
            # gzip.BadGzipFile — подкласс OSError; обрезанный gzip — EOFError
            self.errors[url] = f"{type(error).__name__}: {error}"
            logger.warning("Sitemap %s не загружен: %s", url, self.errors[url])
            return
        self.fetched.append(url)

        for page in entries.urls:
            if len(urls) >= self.max_urls:
                logger.warning("Sitemap: набрано %s URL (max_urls), остальные пропущены", self.max_urls)
                return
            urls.setdefault(urljoin(url, page))

        if not entries.sitemaps:
            return
        if depth >= self.max_depth:
            logger.warning(
                "Sitemap %s: достигнута глубина %s, вложенных sitemap пропущено: %s",
                url, depth, len(entries.sitemaps),
            )
            return
        # последовательно, а не gather: sitemap обычно немного, а порядок URL остаётся предсказуемым
        for child in entries.sitemaps:
            await self._collect(urljoin(url, child), depth + 1, seen, urls)

    async def _download(self, url: str) -> bytes:
        """Скачать файл; распаковать gzip (по магическим байтам — расширению .gz верить нельзя)."""
        session = await self._get_session()
        async with session.get(url, timeout=self.timeout) as response:
            if response.status != 200:
                raise ValueError(f"HTTP {response.status}")
            # байты, а не text(): кодировку объявляет сам XML, а gzip — вообще не текст
            data = await response.read()
        # .xml.gz сервер может отдать уже распакованным (Content-Encoding: gzip — aiohttp распакует сам)
        # или сжатым файлом (Content-Type: application/x-gzip), поэтому проверяем сами байты
        if data[:2] == GZIP_MAGIC:
            data = gzip.decompress(data)
        return data

    async def discover(self, site_url: str) -> list[str]:
        """Найти sitemap сайта: строки Sitemap: в robots.txt, иначе /sitemap.xml. Возвращает адреса sitemap."""
        parts = urlsplit(site_url)
        root = f"{parts.scheme}://{parts.netloc}/"
        text = ""
        try:
            session = await self._get_session()
            async with session.get(root + "robots.txt", timeout=self.timeout) as response:
                if response.status == 200:
                    text = await response.text(errors="replace")
        except (aiohttp.ClientError, TimeoutError, OSError) as error:
            logger.debug("robots.txt %s недоступен: %s", root, error)  # как будто файла нет
        return sitemaps_from_robots(text, root) or [root + "sitemap.xml"]
