"""Построители URL поиска.

Пример:
    >>> b = MosGorsudUrlBuilder().participant("Иванов И.И.").case_date("01.01.2024", "31.12.2024")
    >>> b.page(2).build()
    'https://mos-gorsud.ru/search?formType=fullForm&courtAlias=all&...&page=2'

Билдер неизменяемый: каждый метод возвращает новый экземпляр, поэтому
один и тот же "базовый" билдер можно безопасно переиспользовать для разных страниц.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, datetime
from typing import Any, Dict, Iterator, Mapping, Optional, Union
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

DateLike = Union[date, datetime, str, None]


class UrlBuilder(ABC):
    """Абстрактный базовый класс для построителей URL"""

    @abstractmethod
    def build_url(self, params: Optional[Mapping[str, Any]] = None) -> str:
        """Строит URL по словарю параметров"""


class MosGorsudUrlBuilder(UrlBuilder):
    """Построитель URL поиска на mos-gorsud.ru"""

    BASE_URL = "https://mos-gorsud.ru/search"
    DATE_FORMAT = "%d.%m.%Y"

    # Порядок ключей важен: в таком порядке параметры попадают в URL
    DEFAULT_PARAMS: Dict[str, str] = {
        "formType": "fullForm",
        "courtAlias": "all",
        "uid": "",
        "instance": "",
        "processType": "",
        "category": "",
        "letterNumber": "",
        "caseNumber": "",
        "participant": "",
        "codex": "",
        "judge": "",
        "publishingState": "",
        "baseDecision": "",
        "documentType": "",
        "documentText": "",
        "year": "",
        "caseDateFrom": "",
        "caseDateTo": "",
        "caseFinalDateFrom": "",
        "caseFinalDateTo": "",
        "caseLegalForceDateFrom": "",
        "caseLegalForceDateTo": "",
        "docsDateFrom": "",
        "docsDateTo": "",
        "documentStatus": "",
    }
    EXTRA_PARAMS = ("page",)
    ALLOWED_PARAMS = frozenset(DEFAULT_PARAMS) | frozenset(EXTRA_PARAMS)

    def __init__(self, params: Optional[Mapping[str, Any]] = None, base_url: Optional[str] = None):
        self.base_url = base_url or self.BASE_URL
        self._params: Dict[str, str] = {}
        if params:
            self._params = self._normalize(params)

    # ---------- служебное ----------

    def _copy(self, updates: Mapping[str, Any]) -> "MosGorsudUrlBuilder":
        new = MosGorsudUrlBuilder(base_url=self.base_url)
        new._params = {**self._params, **self._normalize(updates)}
        return new

    @classmethod
    def _normalize(cls, params: Mapping[str, Any]) -> Dict[str, str]:
        """Проверяет ключи и приводит значения к строкам.

        None пропускается (значит "не задано", останется значение по умолчанию).
        """
        unknown = set(params) - cls.ALLOWED_PARAMS
        if unknown:
            raise ValueError(f"Неизвестные параметры поиска: {sorted(unknown)}")

        result: Dict[str, str] = {}
        for key, value in params.items():
            if value is None:
                continue
            if key == "page":
                result[key] = str(cls._validate_page(value))
            elif isinstance(value, (date, datetime)):
                result[key] = cls.format_date(value)
            elif key == "participant" and "%" in str(value):
                # Значение уже закодировано — раскодируем, чтобы не закодировать дважды
                result[key] = unquote(str(value))
            else:
                result[key] = str(value)
        return result

    @staticmethod
    def _validate_page(page: Any) -> int:
        if isinstance(page, bool):
            raise ValueError(f"Некорректный номер страницы: {page!r}")
        try:
            number = int(page)
        except (TypeError, ValueError):
            raise ValueError(f"Некорректный номер страницы: {page!r}") from None
        if number < 1 or str(number) != str(page).strip():
            raise ValueError(f"Некорректный номер страницы: {page!r}")
        return number

    @classmethod
    def format_date(cls, value: DateLike) -> Optional[str]:
        """date/datetime -> 'дд.мм.гггг'; строки 'гггг-мм-дд' тоже переводятся, прочие строки — как есть"""
        if value is None:
            return None
        if isinstance(value, (date, datetime)):
            return value.strftime(cls.DATE_FORMAT)
        text = str(value).strip()
        try:
            return datetime.strptime(text, "%Y-%m-%d").strftime(cls.DATE_FORMAT)
        except ValueError:
            return text

    def _date_range(self, key_from: str, key_to: str, date_from: DateLike, date_to: DateLike):
        return self._copy({key_from: self.format_date(date_from), key_to: self.format_date(date_to)})

    # ---------- fluent-методы ----------

    @property
    def params(self) -> Dict[str, str]:
        """Итоговые параметры запроса (дефолты + заданные)"""
        # page не входит в DEFAULT_PARAMS, поэтому попадает в конец и только если задан
        return {**self.DEFAULT_PARAMS, **self._params}

    def with_params(self, params: Optional[Mapping[str, Any]] = None, **kwargs: Any) -> "MosGorsudUrlBuilder":
        """Задать произвольные параметры (словарём и/или именованными аргументами)"""
        return self._copy({**(params or {}), **kwargs})

    def without(self, *keys: str) -> "MosGorsudUrlBuilder":
        """Сбросить параметры к значениям по умолчанию"""
        new = self._copy({})
        for key in keys:
            new._params.pop(key, None)
        return new

    def court(self, alias: str) -> "MosGorsudUrlBuilder":
        return self._copy({"courtAlias": alias})

    def instance(self, value: str) -> "MosGorsudUrlBuilder":
        return self._copy({"instance": value})

    def process_type(self, value: str) -> "MosGorsudUrlBuilder":
        return self._copy({"processType": value})

    def category(self, value: str) -> "MosGorsudUrlBuilder":
        return self._copy({"category": value})

    def case_number(self, value: str) -> "MosGorsudUrlBuilder":
        return self._copy({"caseNumber": value})

    def uid(self, value: str) -> "MosGorsudUrlBuilder":
        return self._copy({"uid": value})

    def participant(self, value: str) -> "MosGorsudUrlBuilder":
        return self._copy({"participant": value})

    def judge(self, value: str) -> "MosGorsudUrlBuilder":
        return self._copy({"judge": value})

    def case_date(self, date_from: DateLike = None, date_to: DateLike = None) -> "MosGorsudUrlBuilder":
        """Дата регистрации дела"""
        return self._date_range("caseDateFrom", "caseDateTo", date_from, date_to)

    def final_date(self, date_from: DateLike = None, date_to: DateLike = None) -> "MosGorsudUrlBuilder":
        """Дата окончательного решения"""
        return self._date_range("caseFinalDateFrom", "caseFinalDateTo", date_from, date_to)

    def legal_force_date(self, date_from: DateLike = None, date_to: DateLike = None) -> "MosGorsudUrlBuilder":
        """Дата вступления в силу"""
        return self._date_range("caseLegalForceDateFrom", "caseLegalForceDateTo", date_from, date_to)

    def docs_date(self, date_from: DateLike = None, date_to: DateLike = None) -> "MosGorsudUrlBuilder":
        """Дата документов"""
        return self._date_range("docsDateFrom", "docsDateTo", date_from, date_to)

    def page(self, number: int) -> "MosGorsudUrlBuilder":
        return self._copy({"page": self._validate_page(number)})

    # ---------- построение ----------

    def build(self) -> str:
        """Строит итоговый URL"""
        query = urlencode(self.params, quote_via=quote, safe="/")
        return f"{self.base_url}?{query}"

    def build_url(self, params: Optional[Mapping[str, Any]] = None) -> str:
        """Совместимость со старым API: построить URL по словарю параметров"""
        return self.with_params(params).build()

    def iter_page_urls(self, start: int = 1, max_pages: Optional[int] = None) -> Iterator[str]:
        """Генерирует URL страниц start, start+1, ... (не более max_pages штук, если задано)"""
        number = self._validate_page(start)
        produced = 0
        while max_pages is None or produced < max_pages:
            yield self.page(number).build()
            number += 1
            produced += 1

    # ---------- разбор ----------

    @classmethod
    def from_url(cls, url: str) -> "MosGorsudUrlBuilder":
        """Восстанавливает билдер из готового URL (неизвестные параметры игнорируются)"""
        parts = urlsplit(url)
        params = {k: v for k, v in parse_qsl(parts.query, keep_blank_values=True) if k in cls.ALLOWED_PARAMS}
        # пустые значения = значения по умолчанию, кроме тех, где дефолт непустой
        params = {k: v for k, v in params.items() if v != "" or cls.DEFAULT_PARAMS.get(k)}
        base_url = f"{parts.scheme}://{parts.netloc}{parts.path}"
        return cls(params, base_url=base_url)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, MosGorsudUrlBuilder):
            return NotImplemented
        return self.base_url == other.base_url and self.params == other.params

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self._params!r})"
