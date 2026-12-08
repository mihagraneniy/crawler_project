"""Тесты CrawlerStats (день 7): счётчики, статус-коды, домены, скорость, время, экспорт JSON и HTML."""

import json

import pytest

from async_crawler import FetchResult
from crawler_stats import NO_RESPONSE, CrawlerStats


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def stats(clock) -> CrawlerStats:
    s = CrawlerStats(clock=clock)
    s.start()
    return s


def ok(url: str = "https://a.ru/", status: int = 200, elapsed: float = 0.5) -> FetchResult:
    return FetchResult(url=url, content="<html/>", status=status, elapsed=elapsed, attempts=1)


def fail(url: str = "https://a.ru/x", status: int | None = 404, error_type: str = "PermanentError") -> FetchResult:
    return FetchResult(url=url, status=status, error=f"HTTP {status}", error_type=error_type, attempts=1, elapsed=0.1)


def blocked(url: str = "https://a.ru/admin") -> FetchResult:
    return FetchResult(url=url, error="Blocked by robots.txt", blocked=True)


def test_counters(stats):
    stats.record_result(ok())
    stats.record_result(ok("https://a.ru/2"))
    stats.record_result(fail())
    stats.record_result(blocked())

    assert (stats.total_pages, stats.successful, stats.failed, stats.blocked) == (4, 2, 1, 1)
    assert stats.success_rate == pytest.approx(2 / 3)  # blocked не считается запросом


def test_status_codes(stats):
    stats.record_result(ok())
    stats.record_result(ok(status=200))
    stats.record_result(fail(status=404))
    stats.record_result(fail(status=None, error_type="NetworkError"))

    assert stats.status_codes == {"200": 2, "404": 1, NO_RESPONSE: 1}
    assert stats.errors_by_type == {"PermanentError": 1, "NetworkError": 1}


def test_top_domains(stats):
    for i in range(3):
        stats.record_result(ok(f"https://b.ru/{i}"))
    stats.record_result(ok("https://a.ru/"))
    stats.record_result(fail("https://c.ru/"))
    stats.record_result(fail("https://c.ru/2"))

    assert stats.top_domains() == [("b.ru", 3), ("c.ru", 2), ("a.ru", 1)]
    assert stats.top_domains(1) == [("b.ru", 3)]


def test_elapsed_and_speed(stats, clock):
    for i in range(10):
        stats.record_result(ok(f"https://a.ru/{i}"))
    clock.now += 4
    assert stats.elapsed == pytest.approx(4.0)  # ещё идёт
    assert stats.pages_per_second == pytest.approx(2.5)

    stats.stop()
    clock.now += 100
    assert stats.elapsed == pytest.approx(4.0)  # после stop не растёт


def test_not_started():
    s = CrawlerStats()
    assert s.elapsed == 0.0
    assert s.pages_per_second == 0.0
    assert s.success_rate == 0.0
    assert s.avg_response_time == 0.0


def test_avg_response_time_ignores_blocked(stats):
    stats.record_result(ok(elapsed=1.0))
    stats.record_result(ok(elapsed=3.0))
    stats.record_result(blocked())  # attempts=0 — запроса не было
    assert stats.avg_response_time == pytest.approx(2.0)


def test_start_resets(stats):
    stats.record_result(ok())
    stats.start()
    assert stats.total_pages == 0
    assert stats.status_codes == {}


def test_to_dict_keys(stats, clock):
    stats.record_result(ok())
    clock.now += 2
    stats.stop()
    data = stats.to_dict()

    assert set(data) == {
        "total_pages", "successful", "failed", "blocked", "success_rate", "elapsed", "pages_per_second",
        "avg_response_time", "status_codes", "top_domains", "errors_by_type", "started_at", "finished_at",
    }
    assert data["top_domains"] == [{"domain": "a.ru", "pages": 1}]
    assert data["status_codes"] == {"200": 1}
    assert data["elapsed"] == 2.0
    json.dumps(data)  # сериализуется


def test_export_to_json(stats, tmp_path):
    stats.record_result(ok())
    stats.stop()
    path = stats.export_to_json(tmp_path / "sub" / "stats.json", extra={"crawl": {"requests": 5}})

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["total_pages"] == 1
    assert data["crawl"] == {"requests": 5}


def test_export_to_html_report(stats, tmp_path):
    stats.record_result(ok("https://a.ru/"))
    stats.record_result(fail("https://b.ru/", status=500, error_type="TransientError"))
    stats.stop()
    path = stats.export_to_html_report(tmp_path / "report.html", title="Мой отчёт")

    text = path.read_text(encoding="utf-8")
    assert text.lstrip().lower().startswith("<!doctype html>")
    assert "<title>Мой отчёт</title>" in text
    for label in ("Всего страниц", "Успешно", "Ошибок", "Скорость", "Время работы", "Топ доменов"):
        assert label in text
    assert "a.ru" in text and "b.ru" in text
    assert "500" in text and "TransientError" in text
    assert 'class="bar' in text  # графики-полоски
    assert "<table" in text


def test_html_report_escapes(stats, tmp_path):
    """Всё, что пришло из сети, экранируется: домен или тип ошибки не может внедрить разметку."""
    stats.record_result(fail("https://a.ru/", error_type="<script>alert(1)</script>"))
    stats.stop()
    text = stats.export_to_html_report(tmp_path / "r.html").read_text(encoding="utf-8")

    assert "<script>alert(1)</script>" not in text
    assert "&lt;script&gt;" in text


def test_html_report_empty_stats(tmp_path):
    """Пустая статистика (ничего не загружено) — отчёт всё равно строится (без деления на ноль)."""
    s = CrawlerStats()
    s.start()
    s.stop()
    assert s.export_to_html_report(tmp_path / "r.html").exists()
