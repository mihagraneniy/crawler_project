"""Тесты SemaphoreManager: лимиты по домену и общий, порядок захвата, счётчики."""

import asyncio

import pytest

from semaphore_manager import SemaphoreManager

TIMEOUT = 1.0  # защита от зависания


async def run_requests(manager: SemaphoreManager, urls: list[str], hold: float = 0.02) -> dict[str, int]:
    """Параллельно «выполнить запросы» и вернуть пиковые значения счётчиков менеджера."""
    peak = {"total": 0, "domain": 0}

    async def request(url: str) -> None:
        async with manager.acquire(url):
            peak["total"] = max(peak["total"], manager.active_total)
            peak["domain"] = max(peak["domain"], max(manager.active_by_domain.values()))
            await asyncio.sleep(hold)

    await asyncio.wait_for(asyncio.gather(*(request(u) for u in urls)), TIMEOUT)
    return peak


async def fail_inside(manager: SemaphoreManager, url: str, exc: Exception) -> None:
    """Бросить исключение внутри acquire (вынесено, чтобы в pytest.raises была одна строка)."""
    async with manager.acquire(url):
        raise exc


# ---------- лимиты ----------


async def test_per_domain_limit():
    manager = SemaphoreManager(max_concurrent=10, per_domain=2)
    peak = await run_requests(manager, ["https://example.com/page"] * 6)
    assert peak["domain"] == 2


async def test_global_limit():
    manager = SemaphoreManager(max_concurrent=3, per_domain=10)
    peak = await run_requests(manager, [f"https://site{i}.com/" for i in range(9)])
    assert peak["total"] == 3


async def test_both_limits():
    """3 домена по 4 запроса, per_domain=2, max_concurrent=5: всего не больше 5, на домен не больше 2."""
    manager = SemaphoreManager(max_concurrent=5, per_domain=2)
    urls = [f"https://site{i}.com/{n}" for i in range(3) for n in range(4)]
    peak = await run_requests(manager, urls)
    assert peak["total"] == 5
    assert peak["domain"] == 2


async def test_www_and_bare_domain_share_limit():
    manager = SemaphoreManager(max_concurrent=10, per_domain=1)
    peak = await run_requests(manager, ["https://example.com/", "https://www.example.com/"] * 2)
    assert peak["domain"] == 1


# ---------- порядок захвата ----------


async def test_busy_domain_does_not_block_other_domains():
    """Ловушка порядка захвата.

    per_domain=1, max_concurrent=3: один запрос к slow.com выполняется, ещё два ждут слот домена.
    Если ждущие уже держат общий слот, все 3 общих слота заняты и fast.com встаёт.
    Правильно: сначала слот домена, потом общий — тогда fast.com проходит сразу.
    """
    manager = SemaphoreManager(max_concurrent=3, per_domain=1)
    release = asyncio.Event()

    async def slow() -> None:
        async with manager.acquire("https://slow.com/"):
            await release.wait()

    slow_tasks = [asyncio.create_task(slow()) for _ in range(3)]
    await asyncio.sleep(0.01)
    assert manager.active_by_domain["slow.com"] == 1

    async def fast() -> str:
        async with manager.acquire("https://fast.com/"):
            return "done"

    try:
        assert await asyncio.wait_for(fast(), TIMEOUT) == "done"
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(*slow_tasks), TIMEOUT)


# ---------- счётчики ----------


async def test_counters_inside_and_after():
    manager = SemaphoreManager(max_concurrent=5, per_domain=5)
    async with manager.acquire("https://example.com/a"):
        assert manager.active_total == 1
        assert manager.active_by_domain["example.com"] == 1
    assert manager.active_total == 0
    assert manager.active_by_domain["example.com"] == 0


async def test_counters_reset_after_exception():
    manager = SemaphoreManager(max_concurrent=5, per_domain=5)
    with pytest.raises(ValueError, match="boom"):
        await fail_inside(manager, "https://example.com/", ValueError("boom"))

    assert manager.active_total == 0
    assert manager.active_by_domain["example.com"] == 0


async def test_slots_released_after_exception():
    """После исключения слоты освобождены: следующий запрос к тому же домену не ждёт."""
    manager = SemaphoreManager(max_concurrent=1, per_domain=1)
    with pytest.raises(RuntimeError):
        await fail_inside(manager, "https://example.com/", RuntimeError())

    async def again() -> None:
        async with manager.acquire("https://example.com/"):
            pass

    await asyncio.wait_for(again(), TIMEOUT)


async def test_cancel_while_waiting_does_not_leak():
    """Задача, отменённая в ожидании слота, не должна ни занимать слот, ни портить счётчики."""
    manager = SemaphoreManager(max_concurrent=1, per_domain=1)
    release = asyncio.Event()

    async def holder() -> None:
        async with manager.acquire("https://example.com/"):
            await release.wait()

    async def waiter() -> None:
        async with manager.acquire("https://example.com/"):
            pass

    holding = asyncio.create_task(holder())
    await asyncio.sleep(0.01)
    waiting = asyncio.create_task(waiter())
    await asyncio.sleep(0.01)

    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting

    release.set()
    await asyncio.wait_for(holding, TIMEOUT)

    assert manager.active_total == 0
    assert manager.active_by_domain["example.com"] == 0

    async def again() -> None:
        async with manager.acquire("https://example.com/"):
            pass

    await asyncio.wait_for(again(), TIMEOUT)


# ---------- ленивое создание семафоров ----------


async def test_domain_semaphores_created_lazily():
    manager = SemaphoreManager(max_concurrent=5, per_domain=2)
    assert manager.domain_semaphores == {}

    for url in ["https://example.com/a", "https://example.com/b", "https://www.example.com/c", "https://other.org/"]:
        async with manager.acquire(url):
            pass

    assert set(manager.domain_semaphores) == {"example.com", "other.org"}


@pytest.mark.parametrize(("max_concurrent", "per_domain"), [(0, 1), (1, 0)])
def test_invalid_limits(max_concurrent, per_domain):
    with pytest.raises(ValueError, match="больше 0"):
        SemaphoreManager(max_concurrent=max_concurrent, per_domain=per_domain)
