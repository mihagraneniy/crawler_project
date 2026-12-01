import logging
from typing import Optional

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
        # TODO: создать BeautifulSoup(html, self.parser)
        # TODO: вызвать extract_links / extract_text / extract_metadata
        # TODO: собрать и вернуть результат
        raise NotImplementedError("parse_html is not implemented yet")

    def extract_links(self, soup: BeautifulSoup, base_url: str) -> list[str]:
        """
        Извлекает все ссылки со страницы и приводит их к абсолютным.

        :param soup:     распарсенное дерево BeautifulSoup
        :param base_url: базовый URL для нормализации относительных ссылок
        :return: список уникальных абсолютных URL
        """
        # TODO: найти все теги <a> с атрибутом href
        # TODO: нормализовать относительные ссылки через urljoin(base_url, href)
        # TODO: отфильтровать пустые / якорные (#) / javascript:
        # TODO: вернуть уникальные значения
        raise NotImplementedError("extract_links is not implemented yet")

    def extract_text(self, soup: BeautifulSoup, selector: Optional[str] = None) -> str:
        """
        Извлекает текстовое содержимое страницы или конкретного узла.

        :param soup:     распарсенное дерево BeautifulSoup
        :param selector: необязательный CSS-селектор (например, "article.main")
        :return: очищенный от лишних пробелов текст
        """
        # TODO: если selector задан — soup.select_one(selector)
        # TODO: иначе использовать soup.body или soup целиком
        # TODO: удалить <script> и <style> перед извлечением текста
        # TODO: вернуть нормализованную строку (схлопнуть пробелы)
        raise NotImplementedError("extract_text is not implemented yet")

    def extract_metadata(self, soup: BeautifulSoup) -> dict:
        """
        Извлекает мета-теги: title, description, keywords.

        :param soup: распарсенное дерево BeautifulSoup
        :return: словарь вида
                 {"title": str, "description": str, "keywords": list[str]}
        """
        # TODO: title = soup.title.string (если есть)
        # TODO: description из <meta name="description" content="...">
        # TODO: keywords из <meta name="keywords" content="..."> — split(",")
        # TODO: вернуть словарь с дефолтными пустыми значениями
        raise NotImplementedError("extract_metadata is not implemented yet")

    # ------------------------------------------------------------------ #
    # Внутренние помощники (можно расширять по мере необходимости)
    # ------------------------------------------------------------------ #

    def _build_soup(self, html: str) -> BeautifulSoup:
        """Создаёт объект BeautifulSoup из строки HTML."""
        # TODO: return BeautifulSoup(html, self.parser)
        raise NotImplementedError("_build_soup is not implemented yet")

    def _clean_text(self, text: str) -> str:
        """Нормализует пробелы в строке."""
        # TODO: " ".join(text.split())
        raise NotImplementedError("_clean_text is not implemented yet")