"""Фильтр URL для краулера: домен, include- и exclude-шаблоны."""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urlsplit


def get_domain(url: str) -> str:
    """Домен URL: нижний регистр, без порта и userinfo, без `www.` и точки в конце.

    `www.site.ru` и `site.ru` — один домен; другие поддомены (`news.site.ru`) — разные.
    Для битого URL или URL без хоста возвращает "".
    """
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return ""
    if not host:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host.rstrip(".")


class UrlFilter:
    """Решает, можно ли ставить URL в очередь.

    Порядок проверок (exclude побеждает include):
      1. схема не http/https → нельзя;
      2. совпал любой exclude-шаблон → нельзя;
      3. same_domain_only и домен не из стартовых → нельзя;
      4. include-шаблоны заданы и ни один не совпал → нельзя;
      5. иначе → можно.

    Шаблоны — регулярные выражения, ищутся через re.search по всему URL.
    Домены сравниваются через get_domain: `www.` отрезается, поддомены считаются другими доменами.
    При same_domain_only без стартовых URL фильтр отклоняет всё — добавьте их через add_start_url.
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
        # шаблоны компилируются один раз
        self._include: list[re.Pattern[str]] = [re.compile(p) for p in include_patterns]
        self._exclude: list[re.Pattern[str]] = [re.compile(p) for p in exclude_patterns]
        self._allowed_domains: set[str] = set()
        for url in start_urls:
            self.add_start_url(url)

    # ---------- публичное API ----------

    def allows(self, url: str) -> bool:
        """True, если URL можно ставить в очередь.

        Ожидает URL, уже нормализованный HTMLParser.normalize_url (абсолютный, без #fragment).
        """
        # 1. схема
        try:
            scheme = urlsplit(url).scheme.lower()
        except ValueError:
            return False  # битый URL (например, незакрытый IPv6)
        if scheme not in self.ALLOWED_SCHEMES:
            return False

        # 2. exclude (перебивает include)
        if self._matches_any(self._exclude, url):
            return False

        # 3. same_domain_only
        if self.same_domain_only and get_domain(url) not in self._allowed_domains:
            return False

        # 4. include
        if self._include and not self._matches_any(self._include, url):  # noqa: SIM103 — шаги читаются по порядку
            return False

        return True

    def add_start_url(self, url: str) -> None:
        """Добавить домен стартового URL в разрешённые (можно и после конструктора)."""
        domain = get_domain(url)
        if domain:
            self._allowed_domains.add(domain)

    # ---------- вспомогательное ----------

    @staticmethod
    def _matches_any(patterns: list[re.Pattern[str]], url: str) -> bool:
        return any(pattern.search(url) for pattern in patterns)
