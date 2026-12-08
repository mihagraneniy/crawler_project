"""День 5: обработка ошибок, автоматические повторы, circuit breaker, отчёт об ошибках.

Настоящие сайты редко ломаются по заказу, поэтому демо поднимает локальный «капризный» сайт:
    /                 главная со ссылками на все страницы ниже
    /ok               всегда 200
    /flaky            503, 503, потом 200        → TransientError, успех с 3-й попытки
    /rate-limited     429 (Retry-After: 1), 200  → повтор с паузой, которую попросил сервер
    /server-error     всегда 500                 → TransientError, повторяется ограниченно
    /slow             отвечает через 0.6 с       → таймаут, повтор с увеличенным таймаутом
    /missing          404                        → PermanentError, без повторов
    /forbidden        403                        → PermanentError, без повторов
Плюс внешние ссылки: закрытый порт (NetworkError) и несуществующий домен (NetworkError, DNS).

Отчёт сохраняется в demo/output/day5_errors.json.
Запуск: python demo/demo_day5.py
"""

import asyncio
import json
import logging
import socket
from pathlib import Path

from aiohttp import web

from async_crawler import AsyncCrawler
from circuit_breaker import CircuitBreaker
from errors import NetworkError, TransientError
from retry_strategy import RetryPolicy, RetryStrategy

OUTPUT_FILE = Path(__file__).parent / "output" / "day5_errors.json"

PAGES = ["/ok", "/flaky", "/rate-limited", "/server-error", "/slow", "/missing", "/forbidden"]


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def start_site() -> tuple[web.AppRunner, str]:
    """Поднять капризный сайт на свободном порту; вернуть runner и базовый URL."""
    counters: dict[str, int] = {}

    def nth(path: str) -> int:
        counters[path] = counters.get(path, 0) + 1
        return counters[path]

    async def index(request):
        links = "".join(f'<li><a href="{p}">{p}</a></li>' for p in PAGES)
        external = (
            f'<li><a href="http://127.0.0.1:{closed_port()}/">закрытый порт</a></li>'
            '<li><a href="http://no-such-host.invalid/">несуществующий домен</a></li>'
        )
        return web.Response(text=f"<html><body><ul>{links}{external}</ul></body></html>", content_type="text/html")

    async def ok(request):
        return web.Response(text="<html><title>OK</title></html>", content_type="text/html")

    async def flaky(request):
        if nth("flaky") <= 2:
            return web.Response(status=503, text="Service Unavailable")
        return await ok(request)

    async def rate_limited(request):
        if nth("rate") == 1:
            return web.Response(status=429, text="Too Many Requests", headers={"Retry-After": "1"})
        return await ok(request)

    async def server_error(request):
        return web.Response(status=500, text="Internal Server Error")

    async def slow(request):
        await asyncio.sleep(0.6)
        return await ok(request)

    async def missing(request):
        return web.Response(status=404, text="Not Found")

    async def forbidden(request):
        return web.Response(status=403, text="Forbidden")

    app = web.Application()
    app.router.add_get("/", index)
    for path, handler in zip(PAGES, [ok, flaky, rate_limited, server_error, slow, missing, forbidden]):
        app.router.add_get(path, handler)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    return runner, f"http://127.0.0.1:{port}"


async def main() -> None:
    runner, base = await start_site()

    retry_strategy = RetryStrategy(
        max_retries=3,
        backoff_factor=2.0,
        retry_on=[TransientError, NetworkError],
        base_delay=0.2,  # для демо паузы короткие: 0.2, 0.4, 0.8 с
        max_delay=5.0,
        policies={NetworkError: RetryPolicy(max_retries=1, base_delay=0.2)},  # сеть: один повтор
        status_policies={
            429: RetryPolicy(max_retries=3, base_delay=0.5),  # 429 — пауза больше (и Retry-After)
            500: RetryPolicy(max_retries=1, base_delay=0.2),  # 500 — ограниченно
        },
    )
    crawler = AsyncCrawler(
        max_concurrent=5,
        max_depth=1,
        retry_strategy=retry_strategy,
        circuit_breaker=CircuitBreaker(failure_threshold=5, recovery_timeout=30),
        total_timeout=0.4,  # /slow отвечает за 0.6 с: первая попытка — таймаут,
        timeout_factor=2.0,  # повтор получает 0.8 с и успевает
    )
    try:
        pages = await crawler.crawl([base + "/"], max_pages=20)
    finally:
        await crawler.close()
        await runner.cleanup()

    stats = crawler.crawl_stats
    errors = stats["errors"]
    print("\n=== Итог ===")
    print(f"Страниц загружено:      {stats['processed']} из {stats['visited']}")
    print(f"HTTP-запросов:          {stats['requests']} (повторов {errors['retries']})")
    print(f"Успешных повторов:      {errors['successful_retries']}")
    print(f"Среднее время на повтор: {errors['avg_retry_time']:.2f} с")
    print(f"Время:                  {stats['elapsed']:.2f} с")

    print("\nОшибки по типам (каждая неудачная попытка):")
    for error_type, count in sorted(errors["errors_by_type"].items()):
        print(f"   {error_type:16} {count}")

    print("\nЗагружены:")
    for url in sorted(pages):
        print("  ", url)

    print("\nНе загружены:")
    for url, info in sorted(crawler.error_details.items()):
        print(f"   {url}\n      {info['type']}: {info['error']} (попыток {info['attempts']})")

    print("\nПостоянные ошибки (повторять бесполезно):")
    for url, message in sorted(errors["permanent_errors"].items()):
        print(f"   {url}: {message}")

    report = {"stats": stats, "errors": crawler.error_details, "loaded": sorted(pages)}
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_FILE.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nОтчёт об ошибках сохранён в {OUTPUT_FILE}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logging.getLogger("retry_strategy").setLevel(logging.INFO)  # все попытки: повтор, успех, итоговая неудача
    asyncio.run(main())
