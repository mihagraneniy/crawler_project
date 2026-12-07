"""Тесты RobotsParser: Disallow/Allow, группы user-agent, Crawl-delay, ключ хоста.

Часть тестов фиксирует особенности urllib.robotparser, на котором построен RobotsParser:
- порядок Allow/Disallow зависит от версии Python: старый robotparser берёт первое совпавшее правило,
  новый (по RFC 9309, с поддержкой * и $) — самое длинное;
- дробный Crawl-delay игнорируется.
Если поведение изменится (новая версия Python или свой парсер), эти тесты об этом скажут.
"""

import urllib.robotparser

import pytest

from robots_parser import RobotsParser

# Новый robotparser (RFC 9309) появился вместе с поддержкой шаблонов * и $ — по ней и определяем версию.
STDLIB_LONGEST_MATCH = hasattr(urllib.robotparser, "translate_pattern")

BASE = "https://site.ru"
ROBOTS = """
User-agent: *
Disallow: /admin/
Disallow: /search
Crawl-delay: 2

User-agent: BadBot
Disallow: /

User-agent: Bot1
User-agent: Bot2
Disallow: /private/
Crawl-delay: 5
"""


@pytest.fixture
def robots() -> RobotsParser:
    parser = RobotsParser()
    parser.parse(BASE, ROBOTS)
    return parser


def parsed(text: str, base: str = BASE) -> RobotsParser:
    parser = RobotsParser()
    parser.parse(base, text)
    return parser


# ---------- Disallow ----------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param("/", True, id="root"),
        pytest.param("/about", True, id="other-page"),
        pytest.param("/admin/", False, id="exact"),
        pytest.param("/admin/users", False, id="prefix"),
        pytest.param("/admin", True, id="without-trailing-slash"),
        pytest.param("/administrator", True, id="similar-prefix"),
        pytest.param("/Admin/", True, id="path-case-sensitive"),
        pytest.param("/search", False, id="no-slash-rule"),
        pytest.param("/search?q=python", False, id="query-string"),
        pytest.param("/searching", False, id="rule-without-slash-is-pure-prefix"),
    ],
)
def test_disallow_is_prefix_match(robots, path, expected):
    assert robots.can_fetch(BASE + path) is expected


def test_empty_disallow_allows_everything():
    robots = parsed("User-agent: *\nDisallow:\n")
    assert robots.can_fetch(BASE + "/admin/") is True


def test_disallow_root_blocks_everything():
    robots = parsed("User-agent: *\nDisallow: /\n")
    assert robots.can_fetch(BASE + "/") is False
    assert robots.can_fetch(BASE + "/any/page") is False


def test_empty_robots_allows_everything():
    robots = parsed("")
    assert robots.can_fetch(BASE + "/admin/") is True
    assert robots.get_crawl_delay(BASE) == 0.0


# ---------- Allow и порядок правил ----------


ALLOW_AFTER_DISALLOW = "User-agent: *\nDisallow: /search\nAllow: /search/help\n"


@pytest.mark.skipif(not STDLIB_LONGEST_MATCH, reason="старый urllib.robotparser: первое совпадение")
def test_longest_rule_wins():
    """RFC 9309 (и Google): побеждает самое длинное совпавшее правило, порядок строк не важен."""
    robots = parsed(ALLOW_AFTER_DISALLOW)
    assert robots.can_fetch(BASE + "/search/help") is True
    assert robots.can_fetch(BASE + "/search/other") is False


@pytest.mark.skipif(STDLIB_LONGEST_MATCH, reason="новый urllib.robotparser: самое длинное правило")
def test_first_rule_wins_in_old_stdlib():
    """Старый urllib.robotparser: первое совпавшее правило побеждает, Allow после Disallow не работает."""
    robots = parsed(ALLOW_AFTER_DISALLOW)
    assert robots.can_fetch(BASE + "/search/help") is False


def test_allow_before_disallow_works():
    robots = parsed("User-agent: *\nAllow: /search/help\nDisallow: /search\n")
    assert robots.can_fetch(BASE + "/search/help") is True
    assert robots.can_fetch(BASE + "/search") is False
    assert robots.can_fetch(BASE + "/search/other") is False


# ---------- группы user-agent ----------


@pytest.mark.parametrize("path", ["/", "/about", "/admin/"])
def test_bad_bot_blocked_everywhere(robots, path):
    assert robots.can_fetch(BASE + path, "BadBot") is False


def test_user_agent_version_and_case_ignored(robots):
    """Из "BadBot/2.0" берётся имя до "/", сравнение без учёта регистра."""
    assert robots.can_fetch(BASE + "/", "badbot/2.0") is False


def test_bot_with_own_group_ignores_star_rules(robots):
    """Bot1 видит только свою группу: /admin/ ему разрешён, /private/ — нет."""
    assert robots.can_fetch(BASE + "/admin/", "Bot1") is True
    assert robots.can_fetch(BASE + "/private/x", "Bot1") is False


def test_several_user_agents_share_group(robots):
    assert robots.can_fetch(BASE + "/private/x", "Bot2") is False


def test_unknown_bot_uses_star_group(robots):
    assert robots.can_fetch(BASE + "/admin/", "MyBot/1.0") is False
    assert robots.can_fetch(BASE + "/about", "MyBot/1.0") is True


# ---------- Crawl-delay ----------


@pytest.mark.parametrize(
    ("user_agent", "expected"),
    [
        pytest.param("*", 2.0, id="star"),
        pytest.param("MyBot/1.0", 2.0, id="unknown-bot-uses-star"),
        pytest.param("Bot1", 5.0, id="own-group"),
        pytest.param("BadBot", 0.0, id="own-group-without-delay-no-fallback"),
    ],
)
def test_crawl_delay(robots, user_agent, expected):
    assert robots.get_crawl_delay(BASE + "/page", user_agent) == expected


def test_crawl_delay_is_float(robots):
    assert isinstance(robots.get_crawl_delay(BASE), float)


def test_no_crawl_delay_returns_zero():
    robots = parsed("User-agent: *\nDisallow: /admin/\n")
    assert robots.get_crawl_delay(BASE) == 0.0


def test_fractional_crawl_delay_ignored_by_stdlib():
    """Особенность urllib.robotparser: принимает только целые числа, "0.5" молча пропускается."""
    robots = parsed("User-agent: *\nCrawl-delay: 0.5\n")
    assert robots.get_crawl_delay(BASE) == 0.0


# ---------- неизвестный хост ----------


def test_unknown_host_allowed():
    robots = RobotsParser()
    assert robots.can_fetch("https://other.ru/admin/") is True
    assert robots.get_crawl_delay("https://other.ru/") == 0.0


def test_rules_of_one_host_do_not_affect_another(robots):
    assert robots.can_fetch("https://other.ru/admin/") is True


# ---------- ключ хоста ----------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        pytest.param("https://site.ru/admin/", False, id="same-host"),
        pytest.param("https://SITE.RU/admin/", False, id="host-case-insensitive"),
        pytest.param("https://user@site.ru/admin/", False, id="userinfo-ignored"),
        pytest.param("http://site.ru/admin/", True, id="other-scheme-is-other-host"),
        pytest.param("https://site.ru:8443/admin/", True, id="other-port-is-other-host"),
        pytest.param("https://www.site.ru/admin/", True, id="www-is-other-host"),
    ],
)
def test_host_key(robots, url, expected):
    assert robots.can_fetch(url) is expected


def test_base_url_with_path_and_case():
    """В parse можно передать любой URL сайта: важны только схема, хост и порт."""
    robots = parsed("User-agent: *\nDisallow: /admin/\n", base="https://Site.RU/some/page?x=1")
    assert robots.can_fetch("https://site.ru/admin/") is False


def test_port_kept_in_key():
    robots = parsed("User-agent: *\nDisallow: /\n", base="http://127.0.0.1:8080")
    assert robots.can_fetch("http://127.0.0.1:8080/page") is False
    assert robots.can_fetch("http://127.0.0.1:9090/page") is True


def test_parse_again_replaces_rules(robots):
    robots.parse(BASE, "User-agent: *\nDisallow:\n")
    assert robots.can_fetch(BASE + "/admin/") is True
    assert robots.get_crawl_delay(BASE) == 0.0


@pytest.mark.parametrize("url", ["mailto:a@site.ru", "/relative/path", "not a url"])
def test_url_without_host_raises(url):
    with pytest.raises(ValueError):
        RobotsParser().can_fetch(url)
