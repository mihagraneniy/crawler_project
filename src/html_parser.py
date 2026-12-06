import copy
import logging
from typing import Any, Callable, Optional
from urllib.parse import urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

ALLOWED_SCHEMES = ("http", "https")


class HTMLParser:
    """
    Асинхронный парсер HTML-документов.

    Предоставляет методы для извлечения:
      - ссылок (<a href>), изображений, заголовков, таблиц, списков
      - текстового содержимого (по CSS-селектору или всей страницы)
      - метаданных (title, description, keywords)
    """

    def __init__(self, parser: str = "html.parser", same_domain_only: bool = False) -> None:
        """
        :param parser: бэкенд BeautifulSoup ('html.parser', 'lxml', 'html5lib').
        :param same_domain_only: оставлять в parse_html только ссылки на домен страницы.
        """
        self.parser = parser
        self.same_domain_only = same_domain_only

    # ------------------------------------------------------------------ #
    # Публичный API
    # ------------------------------------------------------------------ #

    async def parse_html(self, html: str, url: str) -> dict:
        """
        Основной метод: парсит HTML и возвращает агрегированный результат.

        Каждый блок извлекается отдельно: если один упал, остальные всё равно
        возвращаются (частичный результат), а ошибка попадает в "errors".

        :param html: исходный HTML-код страницы
        :param url:  URL страницы (используется как base для ссылок)
        :return: словарь вида
                 {
                     "url": str,
                     "title": str,
                     "text": str,
                     "links": list[str],
                     "metadata": dict,
                     "images": list[dict],
                     "headings": list[dict],
                     "tables": list,
                     "lists": list[dict],
                     "errors": list[str],
                 }
        """
        logger.info("Начало парсинга страницы: %s", url)
        errors: list[str] = []
        result: dict[str, Any] = {
            "url": url,
            "title": "",
            "text": "",
            "links": [],
            "metadata": {"title": "", "description": "", "keywords": []},
            "images": [],
            "headings": [],
            "tables": [],
            "lists": [],
            "errors": errors,
        }

        try:
            soup = self._build_soup(html)
        except Exception as error:
            logger.warning("Не удалось построить дерево HTML для %s: %s", url, error)
            errors.append(f"soup: {type(error).__name__}: {error}")
            return result

        extractors: dict[str, Callable[[], Any]] = {
            "metadata": lambda: self.extract_metadata(soup),
            "links": lambda: self.extract_links(soup, url, same_domain_only=self.same_domain_only),
            "text": lambda: self.extract_text(soup),
            "images": lambda: self.extract_images(soup, url),
            "headings": lambda: self.extract_headings(soup),
            "tables": lambda: self.extract_tables(soup),
            "lists": lambda: self.extract_lists(soup),
        }
        for name, extract in extractors.items():
            try:
                result[name] = extract()
            except Exception as error:
                logger.warning("Ошибка извлечения '%s' на %s: %s", name, url, error)
                errors.append(f"{name}: {type(error).__name__}: {error}")

        result["title"] = result["metadata"].get("title", "")

        logger.info("Завершение парсинга страницы: %s (ошибок: %s)", url, len(errors))
        return result

    @staticmethod
    def normalize_url(href: Optional[str], base_url: str) -> Optional[str]:
        """
        Приводит ссылку к абсолютному виду и проверяет её.

        :return: абсолютный URL без #fragment или None, если ссылка не http(s)
                 (пустая, якорь, javascript:, mailto:, tel:, data: ...)
        """
        if not href:
            return None
        href = href.strip()
        if not href or href.startswith("#"):
            return None

        absolute_url, _fragment = urldefrag(urljoin(base_url, href))
        parts = urlsplit(absolute_url)
        if parts.scheme not in ALLOWED_SCHEMES or not parts.netloc:
            return None
        # urljoin не трогает ссылку со схемой, отличной от base ("HTTP://..." при https-базе),
        # а urlsplit схему уже понизил — подставляем её, чтобы один URL не попадал в очередь дважды
        return parts.scheme + absolute_url[len(parts.scheme) :]

    def extract_links(self, soup: BeautifulSoup, base_url: str, same_domain_only: bool = False) -> list[str]:
        """
        Извлекает все ссылки со страницы и приводит их к абсолютным.

        :param soup:     распарсенное дерево BeautifulSoup
        :param base_url: базовый URL для нормализации относительных ссылок
        :param same_domain_only: отбросить ссылки на другие домены
        :return: список уникальных абсолютных URL (http/https, без #fragment)
        """
        base_domain = urlsplit(base_url).netloc.lower()
        result = []
        for link in soup.find_all("a", href=True):
            absolute_url = self.normalize_url(link.get("href"), base_url)
            if absolute_url is None:
                continue
            if same_domain_only and urlsplit(absolute_url).netloc.lower() != base_domain:
                continue
            result.append(absolute_url)

        return list(dict.fromkeys(result))

    def extract_text(self, soup: BeautifulSoup, selector: Optional[str] = None) -> str:
        """
        Извлекает текстовое содержимое страницы или конкретного узла.

        :param soup:     распарсенное дерево BeautifulSoup
        :param selector: необязательный CSS-селектор (например, "article.main")
        :return: очищенный от лишних пробелов текст
        """
        if selector:
            element = soup.select_one(selector)
        else:
            element = soup.body or soup

        if element is None:
            return ""

        # Работаем с копией, чтобы не удалять <script>/<style> из исходного дерева
        element = copy.copy(element)
        for tag in element.find_all(["script", "style", "noscript"]):
            tag.decompose()

        text = element.get_text(separator=" ", strip=True)

        return self._clean_text(text)

    def extract_metadata(self, soup: BeautifulSoup) -> dict:
        """
        Извлекает мета-теги: title, description, keywords.

        :param soup: распарсенное дерево BeautifulSoup
        :return: словарь вида
                 {"title": str, "description": str, "keywords": list[str]}
        """
        title = self._clean_text(soup.title.get_text()) if soup.title else ""

        description_tag = soup.find("meta", attrs={"name": "description"})
        description = description_tag.get("content", "").strip() if description_tag else ""

        keywords_tag = soup.find("meta", attrs={"name": "keywords"})
        keywords_content = keywords_tag.get("content", "").strip() if keywords_tag else ""

        keywords = [word.strip() for word in keywords_content.split(",") if word.strip()]
        return {
            "title": title,
            "description": description,
            "keywords": keywords,
        }

    def extract_images(self, soup: BeautifulSoup, base_url: str) -> list[dict]:
        """
        Извлекает изображения со страницы.

        :param soup: распарсенное дерево BeautifulSoup
        :param base_url: базовый URL страницы
        :return: список словарей с src и alt
        """
        images = []

        for img in soup.find_all("img"):
            src = (img.get("src") or img.get("data-src") or "").strip()
            if not src:
                continue

            images.append({
                "src": urljoin(base_url, src),
                "alt": img.get("alt", ""),
            })

        return images

    def extract_headings(self, soup: BeautifulSoup) -> list[dict]:
        """
        Извлекает заголовки h1, h2 и h3.

        :param soup: распарсенное дерево BeautifulSoup
        :return: список словарей с тегом и текстом заголовка
        """
        return [
            {"tag": heading.name, "text": heading.get_text(strip=True)}
            for heading in soup.find_all(["h1", "h2", "h3"])
        ]

    def extract_tables(self, soup: BeautifulSoup) -> list[list[list[str]]]:
        """
        Извлекает данные из HTML-таблиц.

        :param soup: распарсенное дерево BeautifulSoup
        :return: список таблиц, каждая таблица представлена списком строк,
                а каждая строка — списком ячеек
        """
        tables = []

        for table in soup.find_all("table"):
            rows = []
            for tr in table.find_all("tr"):
                # строки вложенных таблиц относятся к вложенной таблице, а не к этой
                if tr.find_parent("table") is not table:
                    continue
                cells = [cell.get_text(strip=True) for cell in tr.find_all(["th", "td"], recursive=False)]
                if cells:
                    rows.append(cells)

            if rows:
                tables.append(rows)

        return tables

    def extract_lists(self, soup: BeautifulSoup) -> list[dict]:
        """
        Извлекает маркированные и нумерованные списки из HTML.

        :param soup: распарсенное дерево BeautifulSoup
        :return: список словарей с типом списка и его элементами
        """
        lists = []

        for list_tag in soup.find_all(["ul", "ol"]):
            items = [
                text
                for li in list_tag.find_all("li", recursive=False)
                if (text := li.get_text(" ", strip=True))
            ]
            if items:
                lists.append({"type": list_tag.name, "items": items})

        return lists

    # ------------------------------------------------------------------ #
    # Служебные функции
    # ------------------------------------------------------------------ #

    def _build_soup(self, html: str) -> BeautifulSoup:
        """Создаёт объект BeautifulSoup из строки HTML."""
        if not isinstance(html, (str, bytes)):
            raise TypeError(f"ожидалась строка HTML, получено {type(html).__name__}")
        return BeautifulSoup(html, self.parser)

    def _clean_text(self, text: str) -> str:
        """Нормализует пробелы в строке."""
        return " ".join(text.split())
