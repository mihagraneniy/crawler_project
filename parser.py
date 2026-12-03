import logging
from typing import Optional
from urllib.parse import urljoin
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)


class HTMLParser:
    """
    Асинхронный парсер HTML-документов.

    Предоставляет методы для извлечения:
      - всех ссылок (<a href>)
      - текстового содержимого (по CSS-селектору или всей страницы)
      - метаданных (title, description, keywords)
    """

    def __init__(self, parser: str = "html.parser") -> None:
        """
        :param parser: бэкенд BeautifulSoup ('html.parser', 'lxml', 'html5lib').
        """
        self.parser = parser

    # ------------------------------------------------------------------ #
    # Публичный API
    # ------------------------------------------------------------------ #

    async def parse_html(self, html: str, url: str) -> dict:
        """
        Основной метод: парсит HTML и возвращает агрегированный результат.

        :param html: исходный HTML-код страницы
        :param url:  URL страницы (используется как base для ссылок)
        :return: словарь вида
                 {
                     "url": str,
                     "links": list[str],
                     "text": str,
                     "metadata": dict,
                 }
        """
        logger.info("Начало парсинга страницы: %s", url)
        try:
            soup = self._build_soup(html)

            links = self.extract_links(soup, url)
            text = self.extract_text(soup)
            metadata = self.extract_metadata(soup)
            images = self.extract_images(soup, url)
            headings = self.extract_headings(soup)
            tables = self.extract_tables(soup)
            lists = self.extract_lists(soup)

        except Exception as error:
            logger.exception("Ошибка парсинга страницы: %s", url)
            logger.error("Ошибка парсинга: %s", error)
            
            return {}

        logger.info("Завершение парсинга страницы: %s", url)
        return {
            "url": url,
            "links": links,
            "text": text,
            "metadata": metadata,
            "images": images,
            "headings": headings,
            "tables": tables,
            "lists": lists,
        }

    def extract_links(self, soup: BeautifulSoup, base_url: str) -> list[str]:
        """
        Извлекает все ссылки со страницы и приводит их к абсолютным.

        :param soup:     распарсенное дерево BeautifulSoup
        :param base_url: базовый URL для нормализации относительных ссылок
        :return: список уникальных абсолютных URL
        """
        result = []
        links = soup.find_all("a", href=True)
        for link in links:
            href = link.get("href")
            if not href:
                continue
            if href.startswith("#"):
                continue
            if href.lower().startswith("javascript:"):
                continue
            absolute_url = urljoin(base_url, href)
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

        for tag in element.find_all(["script", "style"]):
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
        title = soup.title.get_text(strip=True) if soup.title else ""

        description_tag = soup.find("meta", attrs={"name": "description"})
        if description_tag:
            description = description_tag.get("content", "").strip()
        else:
            description = ""

        keywords_tag = soup.find("meta", attrs={"name": "keywords"})
        if keywords_tag:
            keywords_content = keywords_tag.get("content", "").strip()
        else:
            keywords_content = ""
        
        keywords =[word.strip() for word in keywords_content.split(",") if word.strip()]
        return {
            "title": title,
            "description": description,
            "keywords": keywords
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
            src = img.get("src") or img.get("data-src")

            src = src.strip() if src is not None else ""

            if not src:
                continue

            alt = img.get("alt", "")
            absolute_url = urljoin(base_url, src)

            images.append({
                "src": absolute_url,
                "alt": alt
            })

        return images

    def extract_headings(self, soup: BeautifulSoup) -> list[dict]:
        """
        Извлекает заголовки h1, h2 и h3.

        :param soup: распарсенное дерево BeautifulSoup
        :return: список словарей с тегом и текстом заголовка
        """
        headings = []

        headings_tags = soup.find_all(["h1", "h2", "h3"])

        for heading in headings_tags:
            tag = heading.name

            text = heading.get_text(strip=True)

            headings.append({
            "tag": tag,
            "text": text
        })

        return headings

            
    def extract_tables(self, soup: BeautifulSoup) -> list[list[list[str]]]:
        """
        Извлекает данные из HTML-таблиц.

        :param soup: распарсенное дерево BeautifulSoup
        :return: список таблиц, каждая таблица представлена списком строк,
                а каждая строка — списком ячеек
        """
        tables = []

        table_tags = soup.find_all("table")

        for table in table_tags:
            rows = []

            tr_tags = table.find_all("tr")
            
            for tr in tr_tags:
                cells = []
                cell_tags = tr.find_all(["th", "td"], recursive=False)

                for cell in cell_tags:
                    text = cell.get_text(strip=True)
                    cells.append(text)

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

        list_tags = soup.find_all(["ul", "ol"])

        for list_tag in list_tags:

            list_type = list_tag.name

            items = []

            li_tags = list_tag.find_all("li", recursive=False)

            for li in li_tags:

                text = li.get_text(" ", strip=True)

                if text:
                    items.append(text)

            if items:
                lists.append({
                    "type": list_type,
                    "items": items
                })

        return lists
        
    # ------------------------------------------------------------------ #
    # Служебные функции
    # ------------------------------------------------------------------ #

    def _build_soup(self, html: str) -> BeautifulSoup:
        """Создаёт объект BeautifulSoup из строки HTML."""
        return BeautifulSoup(html, self.parser)


    def _clean_text(self, text: str) -> str:
        """Нормализует пробелы в строке."""
        return " ".join(text.split())
