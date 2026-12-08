"""Тесты setup_logging (день 7): консоль и файл, уровни, формат с временем, ротация, повторный вызов."""

import io
import logging
import re

import pytest

from logging_setup import reset_logging, setup_logging

TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[")


@pytest.fixture(autouse=True)
def restore_root_logger():
    """Вернуть корневой логгер как был: тесты не должны влиять друг на друга и на caplog."""
    root = logging.getLogger()
    level = root.level
    yield
    reset_logging()  # закрывает файлы — на Windows иначе tmp_path не удалится
    root.setLevel(level)


def test_console_level_and_format():
    stream = io.StringIO()
    setup_logging("INFO", stream=stream)
    log = logging.getLogger("test.console")
    log.debug("скрытое")
    log.info("видимое")
    log.error("ошибка")

    lines = stream.getvalue().splitlines()
    assert len(lines) == 2
    assert TIMESTAMP.match(lines[0])
    assert "[INFO] test.console: видимое" in lines[0]
    assert "[ERROR]" in lines[1]


def test_file_gets_debug_console_does_not(tmp_path):
    stream = io.StringIO()
    log_file = tmp_path / "logs" / "crawler.log"  # папки нет — создаётся
    setup_logging("WARNING", log_file, file_level="DEBUG", stream=stream)
    log = logging.getLogger("test.file")
    log.debug("отладка")
    log.warning("предупреждение")

    text = log_file.read_text(encoding="utf-8")
    assert "отладка" in text and "предупреждение" in text  # кириллица в utf-8
    assert "отладка" not in stream.getvalue()
    assert "предупреждение" in stream.getvalue()


def test_no_console(tmp_path):
    stream = io.StringIO()
    setup_logging("INFO", tmp_path / "a.log", console=False, stream=stream)
    logging.getLogger("test").info("x")
    assert stream.getvalue() == ""


def test_repeat_call_does_not_duplicate():
    stream = io.StringIO()
    setup_logging("INFO", stream=stream)
    setup_logging("INFO", stream=stream)
    logging.getLogger("test").info("один раз")

    assert stream.getvalue().count("один раз") == 1


def test_foreign_handlers_kept():
    foreign = logging.NullHandler()
    root = logging.getLogger()
    root.addHandler(foreign)
    try:
        setup_logging("INFO", stream=io.StringIO())
        reset_logging()
        assert foreign in root.handlers
    finally:
        root.removeHandler(foreign)


def test_rotation(tmp_path):
    log_file = tmp_path / "crawler.log"
    setup_logging("ERROR", log_file, max_bytes=500, backup_count=2, console=False)
    log = logging.getLogger("test.rotation")
    for i in range(100):
        log.info("строка номер %s с текстом для заполнения файла", i)

    assert (tmp_path / "crawler.log.1").exists()
    assert (tmp_path / "crawler.log.2").exists()
    assert not (tmp_path / "crawler.log.3").exists()  # старше backup_count — удаляются


@pytest.mark.parametrize("level", ["debug", "INFO", logging.WARNING])
def test_level_forms(level):
    setup_logging(level, stream=io.StringIO())


def test_unknown_level():
    with pytest.raises(ValueError, match="LOUD"):
        setup_logging("LOUD")
