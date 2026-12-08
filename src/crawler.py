"""AdvancedCrawler — всё вместе: конфиг, sitemap, обход, хранилище, статистика, прогресс, отчёты (день 7).
И командная строка: python src/crawler.py --urls https://example.com --max-pages 100 --output results.json

    from crawler import AdvancedCrawler

    crawler = AdvancedCrawler.from_config("config.yaml")
    await crawler.crawl()
    stats = crawler.get_stats()
    crawler.export_to_html_report("report.html")
    await crawler.close()
"""

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from async_crawler import AsyncCrawler
from crawler_config import CrawlerConfig, load_config, storage_from_config
from crawler_stats import CrawlerStats
from logging_setup import setup_logging
from progress_monitor import ProgressMonitor, ProgressState
from sitemap_parser import SitemapParser
from storage import DataStorage

logger = logging.getLogger(__name__)


class AdvancedCrawler:
    """Обёртка над AsyncCrawler, собранная из CrawlerConfig.

    Порядок работы crawl(): стартовые URL + URL из sitemap → AsyncCrawler.crawl (каждый результат
    загрузки уходит в CrawlerStats через on_result, страницы — в хранилище) → итоговая статистика
    → отчёты, если report_html / report_json заданы в конфиге.
    """

    def __init__(
        self,
        config: CrawlerConfig,
        *,
        storage: DataStorage | None = None,
        progress_stream: Any = None,
    ) -> None:
        """
        :param config:          настройки (уже проверенные: CrawlerConfig.from_dict/with_overrides вызывают validate)
        :param storage:         своё хранилище вместо config.storage (удобно в тестах)
        :param progress_stream: куда рисовать прогресс (по умолчанию sys.stderr)
        """
        self.config = config
        self.stats = CrawlerStats()
        self.storage = storage if storage is not None else storage_from_config(config.storage)
        self.progress_stream = progress_stream
        self.sitemap_urls: list[str] = []  # URL, найденные в sitemap последнего обхода
        self.pages: dict[str, dict] = {}  # результат последнего crawl()
        self.crawler = self._build_crawler()

    @classmethod
    def from_config(
        cls, path: str | Path, *, configure_logging: bool = True, **overrides: Any
    ) -> "AdvancedCrawler":
        """Создать краулер из YAML/JSON; overrides — поля конфига поверх файла (None — не менять).

        configure_logging=True — настроить логирование по секции logging (тесты передают False,
        чтобы не трогать логирование pytest).
        """
        config = load_config(path).with_overrides(**overrides)
        if configure_logging:
            configure_logging_from(config)
        return cls(config)

    def _build_crawler(self) -> AsyncCrawler:
        """Перевести CrawlerConfig в параметры AsyncCrawler."""
        c = self.config
        return AsyncCrawler(
            max_concurrent=c.max_concurrent,
            per_domain=c.per_domain,
            max_depth=c.max_depth,
            requests_per_second=c.rate_limit,
            min_delay=c.min_delay,
            jitter=c.jitter,
            respect_robots=c.respect_robots,
            user_agent=c.user_agent,
            max_retries=c.max_retries,
            total_timeout=c.timeout,
            storage=self.storage,
            on_result=self.stats.record_result,  # статистика по каждой загрузке
        )

    async def collect_start_urls(self) -> list[str]:
        """Стартовые URL из конфига + URL из sitemap (явных и найденных при use_sitemap), без дублей, по порядку."""
        sitemaps = list(self.config.sitemaps)
        found: list[str] = []
        if sitemaps or self.config.use_sitemap:
            # парсер на сессии краулера: тот же User-Agent и пул соединений; сессию закроет краулер
            parser = SitemapParser(await self.crawler._get_session())
            if self.config.use_sitemap:
                for url in self.config.start_urls:
                    sitemaps.extend(await parser.discover(url))
            for sitemap in dict.fromkeys(sitemaps):  # без дублей: явный и найденный могут совпасть
                found.extend(await parser.fetch_sitemap(sitemap))
                for failed_url, error in parser.errors.items():
                    logger.warning("Sitemap %s: %s", failed_url, error)
        self.sitemap_urls = list(dict.fromkeys(found))

        start_urls = list(dict.fromkeys([*self.config.start_urls, *self.sitemap_urls]))
        if not start_urls:
            raise ValueError("Нет стартовых URL: задайте start_urls или sitemaps")
        logger.info("Стартовых URL: %s (из sitemap: %s)", len(start_urls), len(self.sitemap_urls))
        return start_urls

    def _progress_state(self) -> ProgressState:
        return ProgressState(
            done=self.stats.total_pages,
            total=self.config.max_pages,
            active=self.crawler.active_tasks,
            failed=self.stats.failed,
        )

    async def crawl(self) -> dict[str, dict]:
        """Полный обход по конфигу. Возвращает {url: страница} (как AsyncCrawler.crawl)."""
        start_urls = await self.collect_start_urls()

        self.stats.start()
        monitor = None
        if self.config.progress:
            monitor = ProgressMonitor(self._progress_state, stream=self.progress_stream)
            monitor.start()
        # с прогресс-баром периодические строки «Прогресс: ...» в логе не нужны и ломали бы полоску
        progress_every = self.config.max_pages + 1 if monitor else 10
        try:
            self.pages = await self.crawler.crawl(
                start_urls,
                max_pages=self.config.max_pages,
                same_domain_only=self.config.same_domain_only,
                include_patterns=self.config.include_patterns,
                exclude_patterns=self.config.exclude_patterns,
                progress_every=progress_every,
            )
        finally:
            # finally — чтобы прогресс-бар остановился и при ошибке или Ctrl+C (иначе задача монитора повиснет)
            self.stats.stop()
            if monitor is not None:
                await monitor.stop()

        if self.config.report_html:
            logger.info("HTML-отчёт: %s", self.export_to_html_report(self.config.report_html))
        if self.config.report_json:
            logger.info("Статистика JSON: %s", self.export_to_json(self.config.report_json))

        logger.info(
            "Готово: %s страниц, успешно %s, ошибок %s, %.1f с",
            self.stats.total_pages, self.stats.successful, self.stats.failed, self.stats.elapsed,
        )
        return self.pages

    def get_stats(self) -> dict:
        """Статистика последнего обхода: CrawlerStats.to_dict() + sitemap_urls + сохранение."""
        data = self.stats.to_dict()
        data["sitemap_urls"] = len(self.sitemap_urls)
        data["storage"] = self.crawler.crawl_stats.get("storage", {"saved": 0, "errors": 0})
        return data

    def export_to_json(self, filename: str | Path) -> Path:
        """Статистика в JSON (вместе с crawl_stats краулера в ключе "crawl")."""
        return self.stats.export_to_json(
            filename, extra={"crawl": self.crawler.crawl_stats, "sitemap_urls": len(self.sitemap_urls)}
        )

    def export_to_html_report(self, filename: str | Path) -> Path:
        return self.stats.export_to_html_report(filename)

    async def close(self) -> None:
        """Закрыть сессию и хранилище (AsyncCrawler.close закрывает и storage — день 6)."""
        await self.crawler.close()

    async def __aenter__(self) -> "AdvancedCrawler":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()


def configure_logging_from(config: CrawlerConfig) -> None:
    """Настроить логирование по секции logging конфига."""
    log = config.logging
    setup_logging(
        log.level,
        log.file,
        file_level=log.file_level,
        max_bytes=log.max_bytes,
        backup_count=log.backup_count,
        console=log.console,
    )


# ====================================================================== #
# Командная строка
# ====================================================================== #


def build_parser() -> argparse.ArgumentParser:
    """Парсер аргументов. У всех параметров default=None: «не указан» → значение берётся из конфига."""
    parser = argparse.ArgumentParser(
        prog="crawler",
        description="Асинхронный веб-краулер: обход сайта, сохранение, статистика и отчёты.",
        epilog="Пример: python src/crawler.py --urls https://quotes.toscrape.com/ --max-pages 50 --output out.jsonl",
    )

    source = parser.add_argument_group("откуда начинать")
    source.add_argument("--urls", nargs="+", metavar="URL", dest="urls", help="стартовые URL (глубина 0)")
    source.add_argument(
        "--sitemap", nargs="+", metavar="URL", dest="sitemaps",
        help="адреса sitemap.xml: все URL из них тоже станут стартовыми",
    )
    source.add_argument(
        "--use-sitemap", action="store_true", default=None,
        help="найти sitemap стартовых сайтов самому (Sitemap: в robots.txt или /sitemap.xml)",
    )

    limits = parser.add_argument_group("объём и вежливость")
    limits.add_argument("--max-pages", type=int, metavar="N", help="сколько страниц обойти всего")
    limits.add_argument("--max-depth", type=int, metavar="N", help="глубина: 0 — только стартовые страницы")
    limits.add_argument("--max-concurrent", type=int, metavar="N", help="одновременных запросов всего")
    limits.add_argument("--rate-limit", type=float, metavar="RPS", help="не больше RPS запросов в секунду к домену")
    limits.add_argument(
        "--respect-robots", action=argparse.BooleanOptionalAction, default=None,
        help="соблюдать robots.txt (--no-respect-robots — не соблюдать)",
    )

    output = parser.add_argument_group("результаты")
    output.add_argument(
        "--output", metavar="FILE",
        help="куда сохранять страницы; формат по расширению: .json/.jsonl, .csv, .db/.sqlite",
    )
    output.add_argument("--config", metavar="FILE", help="конфигурация YAML/JSON (параметры CLI важнее файла)")
    output.add_argument("--report", metavar="FILE", help="HTML-отчёт со статистикой")
    output.add_argument("--stats-json", metavar="FILE", help="статистика в JSON")

    logs = parser.add_argument_group("логирование и вывод")
    logs.add_argument(
        "--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], type=str.upper,
        help="уровень логов в консоли",
    )
    logs.add_argument("--log-file", metavar="FILE", help="файл лога (с ротацией по размеру)")
    logs.add_argument("--no-progress", action="store_true", help="не показывать прогресс-бар")
    return parser


def config_from_args(args: argparse.Namespace) -> CrawlerConfig:
    """Конфиг из файла (--config) или по умолчанию + параметры командной строки поверх.

    :raises ValueError: нет ни одного стартового URL / sitemap; неверные значения
    """
    base = load_config(args.config) if args.config else CrawlerConfig()

    overrides: dict[str, Any] = {
        "start_urls": args.urls,
        "sitemaps": args.sitemaps,
        "use_sitemap": args.use_sitemap,
        "max_pages": args.max_pages,
        "max_depth": args.max_depth,
        "max_concurrent": args.max_concurrent,
        "rate_limit": args.rate_limit,
        "respect_robots": args.respect_robots,
        "report_html": args.report,
        "report_json": args.stats_json,
    }
    if args.output:
        # type=None — определить по расширению, даже если в файле конфига стоял другой тип
        overrides["storage"] = {"path": args.output, "type": None}
    log_overrides = {key: value for key, value in (("level", args.log_level), ("file", args.log_file)) if value}
    if log_overrides:
        overrides["logging"] = log_overrides
    if args.no_progress:
        overrides["progress"] = False

    config = base.with_overrides(**overrides)
    if not config.start_urls and not config.sitemaps:
        raise ValueError("Укажите --urls, --sitemap или start_urls в --config")
    return config


async def run(config: CrawlerConfig) -> dict:
    """Выполнить обход по конфигу и вернуть get_stats()."""
    async with AdvancedCrawler(config) as crawler:
        await crawler.crawl()
        return crawler.get_stats()


def main(argv: Sequence[str] | None = None) -> int:
    """Точка входа CLI. Возвращает код выхода: 0 — успех, 2 — ошибка параметров, 130 — прервано (Ctrl+C)."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = config_from_args(args)
    except (ValueError, FileNotFoundError) as error:
        parser.error(str(error))  # usage + сообщение в stderr и SystemExit(2) — стандартное поведение CLI

    configure_logging_from(config)
    try:
        stats = asyncio.run(run(config))
    except KeyboardInterrupt:
        print("\nПрервано", file=sys.stderr)
        return 130

    print(
        f"Обработано страниц: {stats['total_pages']} (успешно {stats['successful']}, "
        f"ошибок {stats['failed']}, запрещено robots.txt {stats['blocked']}) "
        f"за {stats['elapsed']:.1f} с, {stats['pages_per_second']:.1f} стр/с"
    )
    if config.storage.path:
        print(f"Страницы: {config.storage.path} (сохранено {stats['storage']['saved']})")
    if config.report_html:
        print(f"HTML-отчёт: {config.report_html}")
    if config.report_json:
        print(f"Статистика: {config.report_json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
