"""Тесты командной строки (день 7): разбор аргументов, наложение на конфиг, коды выхода, запуск обхода."""

import asyncio
import logging

import pytest
import pytest_asyncio
from aiohttp import web

from crawler import build_parser, config_from_args, main
from crawler_config import StorageConfig
from logging_setup import reset_logging


def parse(*argv: str):
    return build_parser().parse_args(list(argv))


# ------------------------------ разбор ------------------------------ #


def test_all_options():
    args = parse(
        "--urls", "https://a.ru/", "https://b.ru/",
        "--sitemap", "https://a.ru/sitemap.xml",
        "--max-pages", "100", "--max-depth", "3", "--max-concurrent", "4",
        "--rate-limit", "2.5", "--respect-robots",
        "--output", "results.json", "--config", "config.yaml",
        "--report", "report.html", "--stats-json", "stats.json",
        "--log-level", "debug", "--log-file", "crawler.log", "--no-progress",
    )  # fmt: skip

    assert args.urls == ["https://a.ru/", "https://b.ru/"]
    assert args.sitemaps == ["https://a.ru/sitemap.xml"]
    assert (args.max_pages, args.max_depth, args.max_concurrent) == (100, 3, 4)
    assert args.rate_limit == 2.5
    assert args.respect_robots is True
    assert (args.output, args.config, args.report, args.stats_json) == (
        "results.json", "config.yaml", "report.html", "stats.json",
    )  # fmt: skip
    assert args.log_level == "DEBUG"  # type=str.upper
    assert args.log_file == "crawler.log"
    assert args.no_progress is True


def test_defaults_are_none():
    """Не указанный параметр — None: тогда значение берётся из конфига, а не перетирается."""
    args = parse()
    for name in ("urls", "sitemaps", "max_pages", "max_depth", "rate_limit", "respect_robots", "output", "config"):
        assert getattr(args, name) is None, name


def test_no_respect_robots():
    assert parse("--no-respect-robots").respect_robots is False


def test_bad_number_exits():
    with pytest.raises(SystemExit) as info:
        parse("--max-pages", "много")
    assert info.value.code == 2


def test_help_mentions_options(capsys):
    with pytest.raises(SystemExit):
        parse("--help")
    out = capsys.readouterr().out
    for option in ("--urls", "--max-pages", "--max-depth", "--output", "--config", "--respect-robots", "--rate-limit"):
        assert option in out


# ------------------------------ конфиг из аргументов ------------------------------ #


def test_config_from_args_only():
    config = config_from_args(parse("--urls", "https://a.ru/", "--max-pages", "7", "--output", "out.csv"))

    assert config.start_urls == ["https://a.ru/"]
    assert config.max_pages == 7
    assert config.storage.path == "out.csv"


def test_args_override_config_file(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "start_urls: [https://file.ru/]\nmax_pages: 50\nmax_depth: 1\n"
        "storage: {type: sqlite, path: file.db, batch_size: 9}\n",
        encoding="utf-8",
    )
    config = config_from_args(parse("--config", str(path), "--max-pages", "5", "--output", "cli.jsonl"))

    assert config.start_urls == ["https://file.ru/"]  # из файла
    assert config.max_depth == 1  # из файла
    assert config.max_pages == 5  # CLI важнее файла
    assert config.storage == StorageConfig(type=None, path="cli.jsonl", batch_size=9)  # тип — по расширению


def test_log_and_progress_options():
    config = config_from_args(parse("--urls", "https://a.ru/", "--log-level", "ERROR", "--no-progress"))
    assert config.logging.level == "ERROR"
    assert config.progress is False


def test_no_urls_error():
    with pytest.raises(ValueError, match="--urls"):
        config_from_args(parse())


def test_main_bad_args_exit_code(capsys):
    with pytest.raises(SystemExit) as info:
        main(["--max-pages", "0", "--urls", "https://a.ru/"])
    assert info.value.code == 2
    assert "max_pages" in capsys.readouterr().err


def test_main_missing_config(tmp_path):
    with pytest.raises(SystemExit) as info:
        main(["--config", str(tmp_path / "nope.yaml")])
    assert info.value.code == 2


# ------------------------------ запуск ------------------------------ #


@pytest_asyncio.fixture
async def site_url(unused_tcp_port):
    async def handler(request):
        links = '<a href="/a">a</a><a href="/b">b</a>' if request.path == "/" else ""
        return web.Response(text=f"<html><title>{request.path}</title>{links}</html>", content_type="text/html")

    app = web.Application()
    app.router.add_get("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    yield f"http://127.0.0.1:{unused_tcp_port}/"
    await runner.cleanup()


async def test_main_runs_crawl(site_url, tmp_path):
    """Полный запуск CLI. main() вызывает asyncio.run — поэтому в отдельном потоке (здесь уже идёт loop)."""
    output = tmp_path / "results.jsonl"
    report = tmp_path / "report.html"
    argv = ["--urls", site_url, "--max-pages", "5", "--max-depth", "1", "--output", str(output),
            "--report", str(report), "--no-progress", "--log-level", "ERROR"]  # fmt: skip

    root_level = logging.getLogger().level
    try:
        code = await asyncio.to_thread(main, argv)
    finally:
        reset_logging()  # main() настроил логирование — вернуть как было для остальных тестов
        logging.getLogger().setLevel(root_level)

    assert code == 0
    assert len(output.read_text(encoding="utf-8").splitlines()) == 3
    assert report.exists()
