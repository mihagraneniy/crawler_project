from datetime import date, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from mosgorsud.url_builder import MosGorsudUrlBuilder, UrlBuilder


def query(url):
    """URL -> {параметр: значение} (с раскодированием)"""
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}


@pytest.fixture
def builder():
    return MosGorsudUrlBuilder()


def test_is_url_builder(builder):
    assert isinstance(builder, UrlBuilder)


def test_default_url_contains_all_defaults_in_order(builder):
    url = builder.build()
    assert url.startswith("https://mos-gorsud.ru/search?formType=fullForm&courtAlias=all&uid=&")
    assert list(query(url)) == list(MosGorsudUrlBuilder.DEFAULT_PARAMS)
    assert "page" not in query(url)


def test_build_url_with_dict_overrides_defaults(builder):
    q = query(builder.build_url({"courtAlias": "tverskoj", "caseNumber": "02-1234/2024"}))
    assert q["courtAlias"] == "tverskoj"
    assert q["caseNumber"] == "02-1234/2024"
    assert q["formType"] == "fullForm"


def test_slash_is_not_encoded(builder):
    assert "caseNumber=02-1234/2024" in builder.case_number("02-1234/2024").build()


def test_none_keeps_default(builder):
    q = query(builder.build_url({"courtAlias": None, "judge": None}))
    assert q["courtAlias"] == "all"
    assert q["judge"] == ""


def test_unknown_param_raises(builder):
    with pytest.raises(ValueError, match="courtAlais"):
        builder.build_url({"courtAlais": "x"})


def test_cyrillic_participant_is_percent_encoded(builder):
    url = builder.participant("Иванов И.И.").build()
    assert "participant=%D0%98%D0%B2%D0%B0%D0%BD%D0%BE%D0%B2%20%D0%98.%D0%98." in url
    assert query(url)["participant"] == "Иванов И.И."


def test_pre_encoded_participant_is_not_double_encoded(builder):
    raw = builder.participant("Иванов").build()
    pre = builder.participant("%D0%98%D0%B2%D0%B0%D0%BD%D0%BE%D0%B2").build()
    assert raw == pre
    assert "%25" not in pre


def test_dates_are_formatted(builder):
    q = query(builder.case_date(date(2024, 1, 5), "2024-12-31").final_date(datetime(2024, 2, 1, 10, 30)).build())
    assert q["caseDateFrom"] == "05.01.2024"
    assert q["caseDateTo"] == "31.12.2024"
    assert q["caseFinalDateFrom"] == "01.02.2024"
    assert q["caseFinalDateTo"] == ""


def test_date_string_in_site_format_kept(builder):
    assert query(builder.docs_date("01.03.2024").build())["docsDateFrom"] == "01.03.2024"


def test_date_objects_in_dict_are_formatted(builder):
    assert query(builder.build_url({"caseDateFrom": date(2023, 7, 9)}))["caseDateFrom"] == "09.07.2023"


def test_legal_force_date(builder):
    q = query(builder.legal_force_date("2024-01-01", "2024-01-31").build())
    assert (q["caseLegalForceDateFrom"], q["caseLegalForceDateTo"]) == ("01.01.2024", "31.01.2024")


@pytest.mark.parametrize(
    "method, key",
    [
        ("court", "courtAlias"),
        ("instance", "instance"),
        ("process_type", "processType"),
        ("category", "category"),
        ("case_number", "caseNumber"),
        ("uid", "uid"),
        ("participant", "participant"),
        ("judge", "judge"),
    ],
)
def test_simple_setters(builder, method, key):
    assert query(getattr(builder, method)("value").build())[key] == "value"


def test_page_is_last_param(builder):
    url = builder.judge("Петров").page(3).build()
    assert url.endswith("&page=3")
    assert query(url)["page"] == "3"


@pytest.mark.parametrize("bad", [0, -1, "abc", None, 1.5, True, "02"])
def test_invalid_page_raises(builder, bad):
    with pytest.raises(ValueError):
        builder.page(bad)


def test_page_as_string_digit_ok(builder):
    assert builder.page("4").build().endswith("page=4")


def test_builder_is_immutable(builder):
    b1 = builder.court("tverskoj")
    b2 = b1.page(2)
    assert "page" not in query(b1.build())
    assert query(builder.build())["courtAlias"] == "all"
    assert query(b2.build())["courtAlias"] == "tverskoj"


def test_build_url_does_not_mutate_builder():
    b = MosGorsudUrlBuilder({"judge": "Петров"})
    b.build_url({"judge": "Сидоров"})
    assert query(b.build())["judge"] == "Петров"


def test_with_params_kwargs_win_over_dict(builder):
    assert query(builder.with_params({"judge": "A"}, judge="B").build())["judge"] == "B"


def test_without_resets_to_default(builder):
    b = builder.court("tverskoj").judge("X").page(2).without("courtAlias", "page")
    q = query(b.build())
    assert q["courtAlias"] == "all"
    assert q["judge"] == "X"
    assert "page" not in q


def test_iter_page_urls_limited(builder):
    urls = list(builder.participant("ООО Ромашка").iter_page_urls(max_pages=3))
    assert [query(u)["page"] for u in urls] == ["1", "2", "3"]
    assert all(query(u)["participant"] == "ООО Ромашка" for u in urls)


def test_iter_page_urls_start_and_unlimited(builder):
    gen = builder.iter_page_urls(start=5)
    assert [query(next(gen))["page"] for _ in range(3)] == ["5", "6", "7"]


def test_iter_page_urls_zero_pages(builder):
    assert list(builder.iter_page_urls(max_pages=0)) == []


def test_from_url_roundtrip(builder):
    original = builder.court("tverskoj").participant("Иванов И.И.").case_date("2024-01-01").page(2)
    restored = MosGorsudUrlBuilder.from_url(original.build())
    assert restored == original
    assert restored.build() == original.build()


def test_from_url_ignores_unknown_params():
    b = MosGorsudUrlBuilder.from_url("https://mos-gorsud.ru/search?judge=X&utm_source=tg")
    assert query(b.build())["judge"] == "X"
    assert "utm_source" not in b.build()


def test_custom_base_url():
    assert MosGorsudUrlBuilder(base_url="http://localhost/search").build().startswith("http://localhost/search?")


def test_params_property_returns_merged_copy(builder):
    params = builder.judge("X").params
    params["judge"] = "changed"
    assert builder.params["judge"] == ""


def test_format_date_none():
    assert MosGorsudUrlBuilder.format_date(None) is None


def test_eq_with_other_type(builder):
    assert builder.__eq__("not a builder") is NotImplemented
    assert builder != "not a builder"


def test_repr(builder):
    text = repr(builder.with_params(page=2))

    assert text.startswith("MosGorsudUrlBuilder(")
    assert "'page': '2'" in text  # параметры хранятся строками
