# ruff: noqa: F401
# ↑ каркас: часть импортов нужна только в TODO — удалите эти две строки, когда допишете
"""Логирование в консоль и файл с ротацией (день 7).

КАРКАС: всё, что помечено TODO, нужно дописать. Спецификация — tests/test_logging_setup.py.

Идея: модули проекта пишут в свои логгеры (logging.getLogger(__name__)) и ничего не настраивают.
Настройка — один раз в точке запуска (CLI, демо): setup_logging() вешает обработчики на корневой логгер.
    консоль — уровень level (обычно INFO): коротко, только важное;
    файл    — уровень file_level (обычно DEBUG): всё подробно, с ротацией по размеру.
"""

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional, TextIO, Union

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# метка на наших обработчиках: повторный setup_logging и reset_logging трогают только их,
# а чужие (например, pytest caplog) оставляют
_MARK = "_crawler_handler"


def _to_level(level: Union[str, int]) -> int:
    """'info' / 'INFO' / logging.INFO → 20; неизвестное имя — ValueError."""
    # TODO: int — вернуть как есть; str — logging.getLevelNamesMapping().get(level.upper()) (Python 3.11+);
    #       None (не нашли) → ValueError(f"Неизвестный уровень логирования: {level}")
    raise NotImplementedError("TODO: _to_level")


def reset_logging() -> None:
    """Снять и закрыть обработчики, поставленные setup_logging (закрыть — иначе файл лога останется занят)."""
    # TODO: root = logging.getLogger()
    #       for handler in list(root.handlers):
    #           if getattr(handler, _MARK, False): root.removeHandler(handler); handler.close()
    raise NotImplementedError("TODO: reset_logging")


def setup_logging(
    level: Union[str, int] = "INFO",
    log_file: Union[str, Path, None] = None,
    *,
    file_level: Union[str, int] = "DEBUG",
    max_bytes: int = 1_000_000,
    backup_count: int = 3,
    console: bool = True,
    stream: Optional[TextIO] = None,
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
    # TODO 1. console_level = _to_level(level); file_lvl = _to_level(file_level)
    # TODO 2. reset_logging()   — без этого второй вызов удвоит каждую строку лога
    # TODO 3. formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    # TODO 4. root = logging.getLogger()
    #         Уровень корня — самый подробный из нужных: min(console_level, file_lvl если есть файл).
    #         (Логгер отсекает записи ДО обработчиков: если корень на INFO, DEBUG не дойдёт и до файла.)
    # TODO 5. Консоль: if console: handler = logging.StreamHandler(stream or sys.stderr);
    #         setLevel(console_level); setFormatter(formatter); setattr(handler, _MARK, True); root.addHandler(handler)
    # TODO 6. Файл: if log_file: Path(log_file).parent.mkdir(parents=True, exist_ok=True)
    #         handler = RotatingFileHandler(log_file, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")
    #         setLevel(file_lvl); formatter; метка; addHandler.
    #         encoding="utf-8" обязательно: иначе на Windows кириллица в логе превратится в «????».
    # TODO 7. Шумные библиотеки приглушить: logging.getLogger("aiohttp").setLevel(logging.WARNING)
    # TODO 8. return root
    raise NotImplementedError("TODO: setup_logging")
