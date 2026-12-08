"""Расширенная статистика обхода и отчёты: JSON и HTML с таблицами и графиками (день 7).

CrawlerStats собирает данные по одному результату загрузки (FetchResult): AsyncCrawler вызывает
on_result(result) для каждой страницы, а AdvancedCrawler передаёт туда stats.record_result.
Отсюда: успешные/неудачные, статус-коды, домены, время ответа, типы ошибок.
"""

import html
import json
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from url_filter import get_domain

NO_RESPONSE = "no_response"  # ключ в status_codes для ошибок без HTTP-ответа (таймаут, сеть, robots.txt)

REPORT_CSS = """
body { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; margin: 2rem; color: #222; }
h1 { margin-bottom: .25rem; }
.period { color: #666; margin-top: 0; }
.cards { display: flex; flex-wrap: wrap; gap: 1rem; margin: 1.5rem 0; }
.card { border: 1px solid #ddd; border-radius: 8px; padding: .75rem 1.25rem; min-width: 9rem; }
.card .value { font-size: 1.6rem; font-weight: 600; }
.card .label { color: #666; font-size: .9rem; }
table { border-collapse: collapse; margin-bottom: 2rem; min-width: 32rem; }
th, td { border-bottom: 1px solid #eee; padding: .35rem .75rem; text-align: left; }
td.num { text-align: right; font-variant-numeric: tabular-nums; }
td.chart { width: 16rem; }
.bar { height: .8rem; border-radius: 3px; background: #4a7bd0; min-width: 2px; }
.bar.s2xx { background: #3a9d5d; }
.bar.s3xx { background: #4a7bd0; }
.bar.s4xx { background: #e08a2c; }
.bar.s5xx, .bar.sno_response { background: #d04a4a; }
.empty { color: #999; }
"""


def _status_class(code: str) -> str:
    """CSS-класс полоски для статус-кода: "200" → "s2xx", "no_response" → "sno_response"."""
    if code.isdigit() and len(code) == 3:
        return f"s{code[0]}xx"
    return "sno_response"


def _bar_rows(items: list[tuple[str, int]], classes: list[str] | None = None) -> str:
    """Строки таблицы «метка — число — полоска»; ширина полоски — доля от максимума."""
    if not items:
        return '<tr><td colspan="3" class="empty">нет данных</td></tr>'
    max_count = max(count for _, count in items) or 1
    rows = []
    for i, (label, count) in enumerate(items):
        css = f"bar {classes[i]}" if classes else "bar"
        width = count / max_count * 100
        rows.append(
            f'<tr><td>{html.escape(label)}</td><td class="num">{count}</td>'
            f'<td class="chart"><div class="{css}" style="width: {width:.1f}%"></div></td></tr>'
        )
    return "\n".join(rows)


def _card(value: str, label: str) -> str:
    return f'<div class="card"><div class="value">{html.escape(value)}</div><div class="label">{label}</div></div>'


def _table(caption: str, first_column: str, rows: str) -> str:
    return (
        f"<h2>{caption}</h2>\n<table>\n"
        f"<tr><th>{first_column}</th><th>Количество</th><th></th></tr>\n{rows}\n</table>"
    )


class CrawlerStats:
    """Статистика обхода.

    Время меряется подменяемыми часами clock (по умолчанию time.monotonic) — тесты двигают время руками.
    started_at / finished_at — настенное время (UTC, ISO) для отчёта.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._started: float | None = None
        self._finished: float | None = None
        self.started_at: str | None = None
        self.finished_at: str | None = None

        self.successful = 0
        self.failed = 0
        self.blocked = 0  # запрещено robots.txt — не успех и не ошибка сайта
        self.status_codes: Counter[str] = Counter()  # {"200": 10, "404": 2, "no_response": 1}
        self.domains: Counter[str] = Counter()  # страниц по доменам (все результаты, не только успешные)
        self.errors_by_type: Counter[str] = Counter()  # {"PermanentError": 2, ...}
        self.response_time = 0.0  # сумма FetchResult.elapsed по всем результатам с запросом
        self.timed_results = 0  # сколько результатов вошло в response_time

    # ------------------------------ время ------------------------------ #

    def start(self) -> None:
        """Начать отсчёт (повторный start перезапускает всё: счётчики обнуляются)."""
        self.__init__(self._clock)  # type: ignore[misc]  # самый короткий способ обнулить все поля
        self._started = self._clock()
        self.started_at = datetime.now(UTC).isoformat(timespec="seconds")

    def stop(self) -> None:
        """Закончить отсчёт (elapsed больше не растёт)."""
        self._finished = self._clock()
        self.finished_at = datetime.now(UTC).isoformat(timespec="seconds")

    @property
    def elapsed(self) -> float:
        """Время работы, с: от start до stop (или до «сейчас», если ещё не остановлен); 0 до start."""
        if self._started is None:
            return 0.0
        end = self._finished if self._finished is not None else self._clock()
        return end - self._started

    # ------------------------------ сбор ------------------------------ #

    def record_result(self, result: Any) -> None:
        """Учесть один результат загрузки (FetchResult; тип Any — чтобы не импортировать async_crawler).

        Используются поля: url, ok, status, elapsed, attempts, blocked, error_type.
        """
        self.domains[get_domain(result.url)] += 1

        if result.blocked:
            self.blocked += 1
        elif result.ok:
            self.successful += 1
        else:
            self.failed += 1
            self.errors_by_type[result.error_type or "Unknown"] += 1

        # ключи — строки: в JSON ключи словаря всё равно станут строками
        self.status_codes[str(result.status) if result.status is not None else NO_RESPONSE] += 1

        if result.attempts > 0:  # запрос реально отправлялся
            self.response_time += result.elapsed
            self.timed_results += 1

    # ------------------------------ сводка ------------------------------ #

    @property
    def total_pages(self) -> int:
        return self.successful + self.failed + self.blocked

    @property
    def pages_per_second(self) -> float:
        """Средняя скорость: total_pages / elapsed (0, если время ещё не шло)."""
        elapsed = self.elapsed
        return self.total_pages / elapsed if elapsed > 0 else 0.0

    @property
    def avg_response_time(self) -> float:
        return self.response_time / self.timed_results if self.timed_results else 0.0

    @property
    def success_rate(self) -> float:
        """Доля успешных среди запросов, которые реально отправлялись (blocked не считаем), 0…1."""
        requests = self.successful + self.failed
        return self.successful / requests if requests else 0.0

    def top_domains(self, n: int = 10) -> list[tuple[str, int]]:
        """n доменов с наибольшим числом страниц: [(домен, страниц), ...] по убыванию."""
        return self.domains.most_common(n)

    def to_dict(self) -> dict:
        """Всё в одном словаре (сериализуется в JSON)."""
        return {
            "total_pages": self.total_pages,
            "successful": self.successful,
            "failed": self.failed,
            "blocked": self.blocked,
            "success_rate": round(self.success_rate, 4),
            "elapsed": round(self.elapsed, 3),
            "pages_per_second": round(self.pages_per_second, 3),
            "avg_response_time": round(self.avg_response_time, 3),
            "status_codes": dict(sorted(self.status_codes.items())),
            "top_domains": [{"domain": domain, "pages": pages} for domain, pages in self.top_domains()],
            "errors_by_type": dict(self.errors_by_type),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }

    # ------------------------------ экспорт ------------------------------ #

    def export_to_json(self, filename: str | Path, extra: dict | None = None) -> Path:
        """Сохранить to_dict() (плюс extra — например, crawl_stats краулера) в JSON; вернуть путь.

        Запись синхронная: файл маленький и пишется один раз в конце — aiofiles тут не нужен.
        """
        data = self.to_dict()
        if extra:
            data.update(extra)
        path = Path(filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        # default=str — на случай несериализуемых значений (Path, datetime) в extra
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return path

    def export_to_html_report(self, filename: str | Path, title: str = "Отчёт краулера") -> Path:
        """HTML-отчёт в одном файле, без внешних библиотек и интернета: карточки, таблицы, графики на CSS.

        Всё, что пришло из сети (домены, типы ошибок), экранируется html.escape —
        иначе домен вида "<script>…" выполнился бы в браузере того, кто откроет отчёт (XSS).
        """
        data = self.to_dict()
        safe_title = html.escape(title)

        cards = "\n".join([
            _card(str(data["total_pages"]), "Всего страниц"),
            _card(f"{data['successful']} ({data['success_rate']:.0%})", "Успешно"),
            _card(str(data["failed"]), "Ошибок"),
            _card(str(data["blocked"]), "Запрещено robots.txt"),
            _card(f"{data['pages_per_second']:.2f} стр/с", "Скорость"),
            _card(f"{data['elapsed']:.1f} с", "Время работы"),
            _card(f"{data['avg_response_time'] * 1000:.0f} мс", "Среднее время ответа"),
        ])

        codes = list(data["status_codes"].items())
        status_rows = _bar_rows(codes, [_status_class(code) for code, _ in codes])
        domain_rows = _bar_rows([(item["domain"], item["pages"]) for item in data["top_domains"]])
        error_rows = _bar_rows(sorted(data["errors_by_type"].items(), key=lambda item: item[1], reverse=True))

        tables = "\n".join([
            _table("Статус-коды", "Код", status_rows),
            _table("Топ доменов", "Домен", domain_rows),
            _table("Ошибки по типам", "Тип", error_rows),
        ])
        started = html.escape(str(data["started_at"] or "—"))
        finished = html.escape(str(data["finished_at"] or "—"))

        document = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>{safe_title}</title>
<style>{REPORT_CSS}</style>
</head>
<body>
<h1>{safe_title}</h1>
<p class="period">Начало: {started} · конец: {finished} (UTC)</p>
<div class="cards">
{cards}
</div>
{tables}
</body>
</html>
"""
        path = Path(filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(document, encoding="utf-8")
        return path
