"""Логирование в консоль и файл с ротацией (день 7).

Идея: модули проекта пишут в свои логгеры (logging.getLogger(__name__)) и ничего не настраивают.
Настройка — один раз в точке запуска (CLI, демо): setup_logging() вешает обработчики на корневой логгер.
    консоль — уровень level (обычно INFO): коротко, только важное;
    файл    — уровень file_level (обычно DEBUG): всё подробно, с ротацией по размеру.
"""

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TextIO

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# метка на наших обработчиках: повторный setup_logging и reset_logging трогают только их,
# а чужие (например, pytest caplog) оставляют
_MARK = "_crawler_handler"

# библиотеки, которые на DEBUG пишут слишком много
NOISY_LOGGERS = ("aiohttp", "aiosqlite", "asyncio")


def _to_level(level: str | int) -> int:
    """'info' / 'INFO' / logging.INFO → 20; неизвестное имя — ValueError."""
    if isinstance(level, int):
        return level
    value = logging.getLevelNamesMapping().get(str(level).upper())  # Python 3.11+
    if value is None:
        raise ValueError(f"Неизвестный уровень логирования: {level}")
    return value


def reset_logging() -> None:
    """Снять и закрыть обработчики, поставленные setup_logging (закрыть — иначе файл лога останется занят)."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _MARK, False):
            root.removeHandler(handler)
            handler.close()


def _add_handler(root: logging.Logger, handler: logging.Handler, level: int, formatter: logging.Formatter) -> None:
    handler.setLevel(level)
    handler.setFormatter(formatter)
    setattr(handler, _MARK, True)
    root.addHandler(handler)


def setup_logging(
    level: str | int = "INFO",
    log_file: str | Path | None = None,
    *,
    file_level: str | int = "DEBUG",
    max_bytes: int = 1_000_000,
    backup_count: int = 3,
    console: bool = True,
    stream: TextIO | None = None,
) -> logging.Logger:
    """Настроить корневой логгер: консоль и/или файл с ротацией. Повторный вызов заменяет прошлую настройку.

    :param level:        уровень консоли
    :param log_file:     файл лога; None — без файла
    :param file_level:   уровень файла
    :param max_bytes:    размер файла, после которого он переименовывается в .1, а запись начинается заново
    :param backup_count: сколько старых файлов хранить
    :param console:      писать ли в консоль
    :param stream:       куда писать «консоль» (по умолчанию sys.stderr; тесты передают StringIO)
    :return: корневой логгер
    """
    console_level = _to_level(level)
    file_lvl = _to_level(file_level)

    reset_logging()  # без этого второй вызов удвоит каждую строку лога
    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    root = logging.getLogger()

    # логгер отсекает записи ДО обработчиков: если корень на INFO, DEBUG не дойдёт и до файла,
    # поэтому корню — самый подробный из нужных уровней
    levels = [console_level] if console else []
    if log_file:
        levels.append(file_lvl)
    root.setLevel(min(levels) if levels else console_level)

    if console:
        _add_handler(root, logging.StreamHandler(stream or sys.stderr), console_level, formatter)
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        # encoding="utf-8" обязательно: иначе на Windows кириллица в логе превратится в «????»
        file_handler = RotatingFileHandler(log_file, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")
        _add_handler(root, file_handler, file_lvl, formatter)

    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    return root
