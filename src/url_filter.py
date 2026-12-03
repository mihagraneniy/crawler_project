"""Фильтр URL для краулера: домен, include- и exclude-шаблоны."""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urlsplit


class UrlFilter:
    """Решает, можно ли ставить URL в очередь.

    Порядок проверок (exclude побеждает include):
      1. схема не http/https → нельзя;
      2. совпал любой exclude-шаблон → нельзя;
      3. same_domain_only и домен не из стартовых → нельзя;
      4. include-шаблоны заданы и ни один не совпал → нельзя;
      5. иначе → можно.

    Шаблоны — регулярные выражения, ищутся через re.search по всему URL.
    www.: www.site.ru и site.ru — один домен 
    """

    ALLOWED_SCHEMES = frozenset({"http", "https"})

    def __init__(
        self,
        start_urls: Iterable[str] = (),
        same_domain_only: bool = False,
        include_patterns: Iterable[str] = (),
        exclude_patterns: Iterable[str] = (),
    ) -> None:
        self.same_domain_only = same_domain_only
        # скомпилировать шаблоны один раз -> list[re.Pattern[str]]
        self._include: list[re.Pattern[str]] = [re.compile(inc_pattern) for inc_pattern in include_patterns]
        self._exclude: list[re.Pattern[str]] = [re.compile(exc_pattern) for exc_pattern in exclude_patterns]
        self._allowed_domains: set[str] = set()
        for url in start_urls:
            self.add_start_url(url)
    # ---------- публичное API ----------

    def allows(self, url: str) -> bool:
        """True, если URL можно ставить в очередь."""
        """Пускать ли URL в очередь."""

        # 1. схема
        try:
            scheme = urlsplit(url).scheme.lower()
        except ValueError:
            return False                 # битый URL (например, незакрытый IPv6)
        if scheme not in self.ALLOWED_SCHEMES:
            return False

        # 2. exclude (перебивает include)
        if self._matches_any(self._exclude, url):
            return False

        # 3. same_domain_only
        if self.same_domain_only and self._domain(url) not in self._allowed_domains:
            return False

        # 4. include
        if self._include and not self._matches_any(self._include, url):
            return False

        return True

    def add_start_url(self, url: str) -> None:
        """Добавить домен стартового URL в разрешённые (если стартовые URL приходят позже конструктора)."""
        domain = self._domain(url)
        if domain: self._allowed_domains.add(domain)

    # ---------- вспомогательное ----------

    @staticmethod
    def _domain(url: str) -> str:
        """Домен URL в нижнем регистре, без порта. Здесь же решается вопрос с www."""
        try: 
            domain = urlsplit(url).hostname
        except ValueError:
            return ""
        if not domain:
            return ""
        if domain.startswith("www."):
            domain = domain[4:]
        return domain.rstrip(".")
    
    def _matches_any(self, patterns: list[re.Pattern[str]], url: str) -> bool:
        return any(pattern.search(url) for pattern in patterns)