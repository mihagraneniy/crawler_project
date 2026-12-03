"""Тесты UrlFilter: схема, домен, www., include/exclude и их приоритет."""

import re

import pytest

from html_parser import HTMLParser
from url_filter import UrlFilter, get_domain

START = "https://example.com/"
SAME = {"same_domain_only": True}
NEWS = {"include_patterns": [r"/news/"]}
NO_PDF = {"exclude_patterns": [r"\.pdf$"]}


@pytest.mark.parametrize(
    ("kwargs", "url", "expected"),
    [
        # ---------- схема и битые URL ----------
        pytest.param({}, "https://other.org/page", True, id="no-limits-any-domain"),
        pytest.param({}, "http://example.com/", True, id="http-allowed"),
        pytest.param({}, "HTTPS://example.com/", True, id="scheme-case-insensitive"),
        pytest.param({}, "ftp://example.com/file", False, id="ftp-rejected"),
        pytest.param({}, "mailto:a@example.com", False, id="mailto-rejected"),
        pytest.param({}, "javascript:void(0)", False, id="javascript-rejected"),
        pytest.param({}, "/relative/path", False, id="relative-rejected"),
        pytest.param({}, "//example.com/page", False, id="scheme-relative-rejected"),
        pytest.param({}, "", False, id="empty-rejected"),
        pytest.param({}, "https://[::1", False, id="broken-ipv6-no-exception"),
        # ---------- same_domain_only ----------
        pytest.param(SAME, "https://example.com/page", True, id="same-domain"),
        pytest.param(SAME, "http://example.com/page", True, id="same-domain-other-scheme"),
        pytest.param(SAME, "https://Example.COM/page", True, id="domain-case-insensitive"),
        pytest.param(SAME, "https://example.com:8080/", True, id="port-ignored"),
        pytest.param(SAME, "https://user@example.com/", True, id="userinfo-ignored"),
        pytest.param(SAME, "https://www.example.com/", True, id="www-stripped"),
        pytest.param(SAME, "https://example.com./page", True, id="trailing-dot-stripped"),
        pytest.param(SAME, "https://other.org/", False, id="other-domain"),
        pytest.param(SAME, "https://news.example.com/", False, id="subdomain-is-other-domain"),
        pytest.param(SAME, "https://evil-example.com/", False, id="similar-domain"),
        pytest.param(SAME, "https://example.com.evil.org/", False, id="domain-as-subdomain-of-other"),
        # ---------- exclude ----------
        pytest.param(NO_PDF, "https://example.com/doc.pdf", False, id="exclude-match"),
        pytest.param(NO_PDF, "https://example.com/doc.html", True, id="exclude-no-match"),
        pytest.param(NO_PDF, "https://example.com/pdf/page", True, id="exclude-anchored-end"),
        # ---------- include ----------
        pytest.param(NEWS, "https://example.com/news/1", True, id="include-match"),
        pytest.param(NEWS, "https://example.com/about", False, id="include-no-match"),
        pytest.param(NEWS, "https://example.com/NEWS/1", False, id="include-case-sensitive"),
        pytest.param(
            {"include_patterns": [r"/news/", r"/blog/"]}, "https://example.com/blog/1", True, id="include-any-of"
        ),
        # ---------- комбинации ----------
        pytest.param({**NEWS, **NO_PDF}, "https://example.com/news/a.pdf", False, id="exclude-beats-include"),
        pytest.param({**NEWS, **NO_PDF}, "https://example.com/news/a.html", True, id="include-and-not-excluded"),
        pytest.param({**SAME, **NEWS}, "https://other.org/news/1", False, id="include-does-not-bypass-domain"),
        pytest.param({**SAME, **NO_PDF}, "https://www.example.com/a.pdf", False, id="same-domain-but-excluded"),
    ],
)
def test_allows(kwargs, url, expected):
    f = UrlFilter(start_urls=[START], **kwargs)
    assert f.allows(url) is expected


# ---------- стартовые URL ----------


def test_www_in_start_url_matches_bare_domain():
    f = UrlFilter(start_urls=["https://www.example.com/"], same_domain_only=True)
    assert f.allows("https://example.com/page") is True


def test_several_start_domains():
    f = UrlFilter(start_urls=["https://example.com/", "https://other.org/"], same_domain_only=True)
    assert f.allows("https://other.org/x") is True
    assert f.allows("https://third.net/x") is False


def test_same_domain_without_start_urls_rejects_all():
    """Без стартовых URL фильтр с same_domain_only молча отклоняет всё — это задокументированное поведение."""
    f = UrlFilter(same_domain_only=True)
    assert f.allows("https://example.com/") is False


def test_add_start_url_later():
    f = UrlFilter(same_domain_only=True)
    f.add_start_url("https://example.com/")
    assert f.allows("https://example.com/page") is True
    assert f.allows("https://other.org/") is False


@pytest.mark.parametrize("bad", ["", "not a url", "https://[::1", "mailto:a@example.com"])
def test_add_bad_start_url_is_ignored(bad):
    f = UrlFilter(same_domain_only=True)
    f.add_start_url(bad)  # не должно бросать исключение
    assert f._allowed_domains == set()


# ---------- шаблоны ----------


def test_patterns_compiled_once():
    f = UrlFilter(include_patterns=[r"/news/"], exclude_patterns=[r"\.pdf$"])
    assert all(isinstance(p, re.Pattern) for p in f._include + f._exclude)


def test_invalid_regex_fails_at_construction():
    with pytest.raises(re.error):
        UrlFilter(exclude_patterns=["("])


# ---------- связка с нормализацией ----------


def test_fragment_removed_by_normalize_before_filter():
    """Фильтр ожидает нормализованный URL: #fragment отрезает HTMLParser.normalize_url.

    Сырой "doc.pdf#page=2" не совпал бы с r"\\.pdf$", поэтому порядок такой: normalize → allows.
    """
    f = UrlFilter(start_urls=[START], **NO_PDF)
    url = HTMLParser.normalize_url("doc.pdf#page=2", START)
    assert url == "https://example.com/doc.pdf"
    assert f.allows(url) is False


# ---------- get_domain ----------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/page", "example.com"),
        ("https://Example.COM/", "example.com"),
        ("https://www.example.com/", "example.com"),
        ("https://user@example.com:8080/", "example.com"),
        ("https://example.com./", "example.com"),
        ("https://news.example.com/", "news.example.com"),
        ("https://[::1", ""),
        ("mailto:a@example.com", ""),
        ("", ""),
    ],
)
def test_get_domain(url, expected):
    assert get_domain(url) == expected
