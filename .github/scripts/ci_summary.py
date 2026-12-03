"""Собирает отчёты из reports/ в Markdown для GitHub Step Summary.

Запуск: python .github/scripts/ci_summary.py >> "$GITHUB_STEP_SUMMARY"
Работает только со стандартной библиотекой; отсутствующие отчёты пропускает.
"""

import os
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

REPORTS = Path("reports")
MAX_LINES = 200  # чтобы summary не разрастался

ICONS = {"success": "✅", "failure": "❌", "cancelled": "⏹️", "skipped": "⏭️"}
CHECKS = [
    ("Ruff (линтер)", "OUTCOME_LINT", "ruff.txt"),
    ("Ruff format", "OUTCOME_FORMAT", "ruff-format.diff"),
    ("Mypy", "OUTCOME_TYPES", "mypy.txt"),
    ("Pytest", "OUTCOME_TESTS", "junit.xml"),
]


def read(name: str) -> str:
    path = REPORTS / name
    return path.read_text(encoding="utf-8", errors="replace").strip() if path.exists() else ""


def details(title: str, text: str, lang: str = "") -> str:
    if not text:
        return ""
    lines = text.splitlines()
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES] + [f"... ещё {len(lines) - MAX_LINES} строк — полный текст в артефакте ci-reports"]
    body = "\n".join(lines)
    return f"<details><summary>{title}</summary>\n\n```{lang}\n{body}\n```\n\n</details>\n"


def tests_section() -> str:
    path = REPORTS / "junit.xml"
    if not path.exists():
        return "### Тесты\n\nОтчёт junit.xml не найден — pytest не запустился (см. лог шага).\n"

    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    total = sum(int(s.get("tests", 0)) for s in suites)
    failures = sum(int(s.get("failures", 0)) for s in suites)
    errors = sum(int(s.get("errors", 0)) for s in suites)
    skipped = sum(int(s.get("skipped", 0)) for s in suites)
    duration = sum(float(s.get("time", 0)) for s in suites)
    passed = total - failures - errors - skipped

    out = [
        "### Тесты",
        "",
        "| Всего | ✅ Прошло | ❌ Упало | 💥 Ошибки | ⏭️ Пропущено | Время |",
        "|---|---|---|---|---|---|",
        f"| {total} | {passed} | {failures} | {errors} | {skipped} | {duration:.1f} с |",
        "",
    ]

    broken = []
    for case in root.iter("testcase"):
        problem = case.find("failure")
        if problem is None:
            problem = case.find("error")
        if problem is not None:
            name = f"{case.get('classname', '')}::{case.get('name', '')}"
            raw = problem.get("message") or ""
            message = raw.splitlines()[0][:200].replace("|", "\\|") if raw else ""
            broken.append(f"| `{name}` | {message} |")
    if broken:
        out += ["**Упавшие тесты**", "", "| Тест | Сообщение |", "|---|---|", *broken, ""]
    return "\n".join(out) + "\n"


def coverage_section() -> str:
    try:
        result = subprocess.run(
            ["coverage", "report", "--format=markdown"], capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        return ""
    if result.returncode != 0 or not result.stdout.strip():
        return ""
    return f"### Покрытие\n\n{result.stdout}\n"


def main() -> None:
    print("## Результаты проверок\n")
    print("Проверки не блокируют сборку: ❌ значит «есть замечания», а не «сборка сломана».\n")
    print("| Проверка | Статус |")
    print("|---|---|")
    for title, env, _ in CHECKS:
        outcome = os.environ.get(env, "")
        print(f"| {title} | {ICONS.get(outcome, '❔')} {outcome or 'не запускалась'} |")
    print()

    print(tests_section())
    print(coverage_section())

    print("### Подробности\n")
    print(details("Ruff — замечания линтера", read("ruff.txt")))
    print(details("Ruff format — что изменит форматер (`ruff format .`)", read("ruff-format.diff"), "diff"))
    print(details("Mypy — ошибки типов", read("mypy.txt")))


if __name__ == "__main__":
    main()
