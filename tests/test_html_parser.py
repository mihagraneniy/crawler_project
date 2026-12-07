import pytest
from bs4 import BeautifulSoup

from html_parser import HTMLParser

BASE = "https://example.com/dir/page.html"

VALID_HTML = """
<html>
<head>
  <title>  Пример
     страницы </title>
  <meta name="description" content=" Описание страницы ">
  <meta name="keywords" content="python, asyncio, , crawler">
  <style>.x { color: red }</style>
</head>
<body>
  <h1>Заголовок</h1>
  <h2>Раздел</h2>
  <h3>Подраздел</h3>
  <h4>Не попадёт</h4>
  <p>Первый   абзац</p>
  <script>var secret = 1;</script>
  <a href="/about">О нас</a>
  <a href="contacts.html">Контакты</a>
  <a href="https://other.org/x">Внешняя</a>
  <a href="/about#team">Дубль с якорем</a>
  <a href="#top">Якорь</a>
  <a href="javascript:void(0)">JS</a>
  <a href="mailto:a@b.c">Почта</a>
  <a href="tel:+7000">Телефон</a>
  <a href="">Пустая</a>
  <a>Без href</a>
  <img src="/logo.png" alt="Лого">
  <img data-src="lazy.jpg">
  <img src="  ">
  <table>
    <tr><th>Имя</th><th>Возраст</th></tr>
    <tr><td>Анна</td><td>30</td></tr>
    <tr><td><table><tr><td>вложенная</td></tr></table></td><td>x</td></tr>
  </table>
  <ul><li>Раз</li><li>Два <b>жирно</b></li><li> </li></ul>
  <ol><li>Первый</li></ol>
  <ul></ul>
</body>
</html>
"""

BROKEN_HTML = """
<html>
<head>
    <title>Broken HTML</title>
<body>
    <h1>Test heading
    <p>First paragraph
    <p>Second paragraph
    <a href="/about">About
    <img src="/image.png">
</body>
</html>
"""


@pytest.fixture
def parser():
    return HTMLParser()


@pytest.fixture
def soup(parser):
    return parser._build_soup(VALID_HTML)


# ---------- ссылки ----------

def test_extract_links_absolute_unique_valid(parser, soup):
    assert parser.extract_links(soup, BASE) == [
        "https://example.com/about",
        "https://example.com/dir/contacts.html",
        "https://other.org/x",
    ]


def test_extract_links_same_domain_only(parser, soup):
    links = parser.extract_links(soup, BASE, same_domain_only=True)
    assert "https://other.org/x" not in links
    assert len(links) == 2


@pytest.mark.parametrize(
    "href, expected",
    [
        ("/a", "https://example.com/a"),
        ("b", "https://example.com/dir/b"),
        ("../c", "https://example.com/c"),
        ("//cdn.example.com/x", "https://cdn.example.com/x"),
        ("/a?x=1#frag", "https://example.com/a?x=1"),
        ("  /spaces  ", "https://example.com/spaces"),
        ("HTTP://EXAMPLE.COM/up", "http://EXAMPLE.COM/up"),
        ("#top", None),
        ("", None),
        (None, None),
        ("javascript:alert(1)", None),
        ("mailto:a@b.c", None),
        ("tel:+7000", None),
        ("data:text/plain,hi", None),
        ("ftp://example.com/file", None),
    ],
)
def test_normalize_url(href, expected):
    assert HTMLParser.normalize_url(href, BASE) == expected


# ---------- текст и метаданные ----------

def test_extract_text_without_script_and_style(parser, soup):
    text = parser.extract_text(soup)
    assert "Первый абзац" in text
    assert "secret" not in text and "color" not in text
    assert "  " not in text


def test_extract_text_does_not_mutate_soup(parser, soup):
    parser.extract_text(soup)
    assert soup.find("script") is not None


def test_extract_text_selector(parser, soup):
    assert parser.extract_text(soup, "h2") == "Раздел"
    assert parser.extract_text(soup, ".missing") == ""


def test_extract_metadata(parser, soup):
    assert parser.extract_metadata(soup) == {
        "title": "Пример страницы",
        "description": "Описание страницы",
        "keywords": ["python", "asyncio", "crawler"],
    }


def test_extract_metadata_empty(parser):
    assert parser.extract_metadata(parser._build_soup("<p>x</p>")) == {"title": "", "description": "", "keywords": []}


# ---------- изображения, заголовки, таблицы, списки ----------

def test_extract_images(parser, soup):
    assert parser.extract_images(soup, BASE) == [
        {"src": "https://example.com/logo.png", "alt": "Лого"},
        {"src": "https://example.com/dir/lazy.jpg", "alt": ""},
    ]


def test_extract_headings(parser, soup):
    assert parser.extract_headings(soup) == [
        {"tag": "h1", "text": "Заголовок"},
        {"tag": "h2", "text": "Раздел"},
        {"tag": "h3", "text": "Подраздел"},
    ]


def test_extract_tables_with_nested(parser, soup):
    outer, nested = parser.extract_tables(soup)
    assert outer[:2] == [["Имя", "Возраст"], ["Анна", "30"]]
    assert len(outer) == 3  # строка вложенной таблицы не попала во внешнюю
    assert nested == [["вложенная"]]


def test_extract_lists(parser, soup):
    assert parser.extract_lists(soup) == [
        {"type": "ul", "items": ["Раз", "Два жирно"]},
        {"type": "ol", "items": ["Первый"]},
    ]


# ---------- parse_html ----------

async def test_parse_html_valid(parser):
    result = await parser.parse_html(VALID_HTML, BASE)
    assert result["url"] == BASE
    assert result["title"] == "Пример страницы"
    assert result["metadata"]["description"] == "Описание страницы"
    assert len(result["links"]) == 3
    assert len(result["images"]) == 2
    assert result["errors"] == []


async def test_parse_html_broken(parser):
    result = await parser.parse_html(BROKEN_HTML, "https://example.com")
    assert result["title"] == "Broken HTML"
    assert result["links"] == ["https://example.com/about"]
    assert result["images"] == [{"src": "https://example.com/image.png", "alt": ""}]
    assert result["headings"][0]["tag"] == "h1"
    assert "First paragraph" in result["text"]
    assert result["errors"] == []


@pytest.mark.parametrize("html", ["", "просто текст", "<<<>>>", "<html><body><div><span>"])
async def test_parse_html_garbage_does_not_crash(parser, html):
    result = await parser.parse_html(html, BASE)
    assert result["url"] == BASE
    assert isinstance(result["links"], list)


async def test_parse_html_not_a_string(parser):
    result = await parser.parse_html(None, BASE)
    assert result["url"] == BASE
    assert result["links"] == []
    assert result["errors"] and result["errors"][0].startswith("soup: TypeError")


async def test_parse_html_partial_result_on_extractor_error(parser, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("сломалось")

    monkeypatch.setattr(parser, "extract_images", boom)
    result = await parser.parse_html(VALID_HTML, BASE)

    assert result["images"] == []  # упавший блок — значение по умолчанию
    assert result["title"] == "Пример страницы"  # остальные блоки на месте
    assert len(result["links"]) == 3
    assert result["errors"] == ["images: RuntimeError: сломалось"]


async def test_parse_html_same_domain_only():
    result = await HTMLParser(same_domain_only=True).parse_html(VALID_HTML, BASE)
    assert all(link.startswith("https://example.com/") for link in result["links"])


def test_parser_backend_lxml():
    soup = HTMLParser(parser="lxml")._build_soup("<p>x")
    assert isinstance(soup, BeautifulSoup)
    assert soup.p.text == "x"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param("<table><tr></tr><tr><td>a</td></tr></table>", [[["a"]]], id="empty-row-skipped"),
        pytest.param("<table></table>", [], id="empty-table-skipped"),
        pytest.param("<table><tr></tr></table>", [], id="table-of-empty-rows-skipped"),
    ],
)
def test_extract_tables_skips_empty(parser, html, expected):
    assert parser.extract_tables(parser._build_soup(html)) == expected
