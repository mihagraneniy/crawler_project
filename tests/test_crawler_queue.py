"""Тесты CrawlerQueue: порядок выдачи, дубли, статусы, ожидание воркеров и остановка."""

import asyncio

import pytest
import pytest_asyncio

from crawler_queue import CrawlerQueue

TIMEOUT = 1.0  # защита от зависания: если get_next не проснулся, тест упадёт, а не повиснет


@pytest_asyncio.fixture
async def queue():
    q = CrawlerQueue()
    yield q
    # даём отработать запланированным задачам пробуждения, чтобы loop закрылся без pending-задач
    await asyncio.sleep(0.01)


async def get(q: CrawlerQueue) -> str | None:
    """get_next с таймаутом."""
    return await asyncio.wait_for(q.get_next(), TIMEOUT)


async def start_waiting(q: CrawlerQueue) -> asyncio.Task:
    """Запустить get_next в отдельной задаче и убедиться, что она ждёт."""
    task = asyncio.create_task(q.get_next())
    await asyncio.sleep(0.05)
    assert not task.done(), "get_next должен ждать, пока есть URL в работе"
    return task


# ---------- порядок выдачи ----------


async def test_higher_priority_first(queue):
    queue.add_url("low", priority=0)
    queue.add_url("high", priority=10)
    queue.add_url("mid", priority=5)

    assert [await get(queue) for _ in range(3)] == ["high", "mid", "low"]


async def test_fifo_within_same_priority(queue):
    for url in ["a", "b", "c"]:
        queue.add_url(url, priority=1)

    assert [await get(queue) for _ in range(3)] == ["a", "b", "c"]


async def test_negative_priority_goes_last(queue):
    queue.add_url("negative", priority=-1)
    queue.add_url("default")

    assert await get(queue) == "default"
    assert await get(queue) == "negative"


# ---------- дубли ----------


async def test_add_new_url_returns_true(queue):
    assert queue.add_url("a") is True


async def test_duplicate_in_queue_rejected(queue):
    queue.add_url("a")
    assert queue.add_url("a") is False
    assert queue.get_stats()["queued"] == 1


async def test_duplicate_in_flight_rejected(queue):
    queue.add_url("a")
    await get(queue)
    assert queue.add_url("a") is False


async def test_duplicate_processed_rejected(queue):
    queue.add_url("a")
    await get(queue)
    queue.mark_processed("a")
    assert queue.add_url("a") is False


async def test_duplicate_failed_rejected(queue):
    """Упавший URL не возвращается в очередь сам — только через retry_failed."""
    queue.add_url("a")
    await get(queue)
    queue.mark_failed("a", "HTTP 500")
    assert queue.add_url("a") is False


# ---------- пустая очередь ----------


async def test_empty_queue_returns_none_immediately(queue):
    assert await get(queue) is None


async def test_all_processed_returns_none(queue):
    queue.add_url("a")
    await get(queue)
    queue.mark_processed("a")
    assert await get(queue) is None


# ---------- ожидание воркеров ----------


async def test_get_next_waits_for_new_url(queue):
    """Куча пуста, но URL в работе: get_next ждёт и получает добавленный позже URL."""
    queue.add_url("a")
    await get(queue)

    waiter = await start_waiting(queue)
    queue.add_url("b")

    assert await asyncio.wait_for(waiter, TIMEOUT) == "b"


async def test_get_next_released_when_work_done(queue):
    """Последний URL обработан, новых нет: ждущий получает None."""
    queue.add_url("a")
    await get(queue)

    waiter = await start_waiting(queue)
    queue.mark_processed("a")

    assert await asyncio.wait_for(waiter, TIMEOUT) is None


async def test_get_next_released_when_last_url_failed(queue):
    queue.add_url("a")
    await get(queue)

    waiter = await start_waiting(queue)
    queue.mark_failed("a", "Timeout")

    assert await asyncio.wait_for(waiter, TIMEOUT) is None


async def test_all_waiters_released(queue):
    """notify_all: все ждущие воркеры завершаются, а не только один."""
    queue.add_url("a")
    await get(queue)

    waiters = [asyncio.create_task(queue.get_next()) for _ in range(3)]
    await asyncio.sleep(0.05)
    assert not any(w.done() for w in waiters)

    queue.mark_processed("a")

    assert await asyncio.wait_for(asyncio.gather(*waiters), TIMEOUT) == [None, None, None]


# ---------- остановка ----------


async def test_stop_releases_waiter(queue):
    queue.add_url("a")
    await get(queue)

    waiter = await start_waiting(queue)
    queue.stop()

    assert await asyncio.wait_for(waiter, TIMEOUT) is None


async def test_stop_does_not_hand_out_queued_urls(queue):
    for url in ["a", "b", "c"]:
        queue.add_url(url)

    queue.stop()

    assert await get(queue) is None


# ---------- статусы и повтор ----------


async def test_mark_failed_stores_error(queue):
    queue.add_url("a")
    await get(queue)
    queue.mark_failed("a", "HTTP 404")

    assert queue.failed == {"a": "HTTP 404"}
    assert queue.get_stats()["failed"] == 1
    assert queue.get_stats()["in_flight"] == 0


async def test_processed_and_failed_are_copies(queue):
    for url in ["ok", "bad"]:
        queue.add_url(url)
    queue.mark_processed(await get(queue))
    queue.mark_failed(await get(queue), "err")

    assert queue.processed == frozenset({"ok"})
    queue.failed.clear()  # изменение копии не трогает очередь
    assert queue.failed == {"bad": "err"}


# ---------- глубина ----------


async def test_depth_stored(queue):
    queue.add_url("root")
    queue.add_url("child", depth=3)

    assert queue.get_depth("root") == 0
    assert queue.get_depth("child") == 3
    assert queue.get_depth("unknown") == 0


async def test_duplicate_does_not_change_depth(queue):
    queue.add_url("a", depth=1)
    queue.add_url("a", depth=5)  # дубль отклонён — глубина остаётся первой

    assert queue.get_depth("a") == 1


async def test_retry_failed_keeps_depth(queue):
    queue.add_url("a", depth=2)
    await get(queue)
    queue.mark_failed("a", "Timeout")

    queue.retry_failed()
    assert queue.get_depth("a") == 2


async def test_retry_failed_requeues_urls(queue):
    for url in ["a", "b"]:
        queue.add_url(url)
        await get(queue)
        queue.mark_failed(url, "Timeout")

    assert queue.retry_failed(priority=5) == 2
    assert queue.get_stats()["failed"] == 0
    assert {await get(queue), await get(queue)} == {"a", "b"}


async def test_retry_then_processed(queue):
    queue.add_url("a")
    await get(queue)
    queue.mark_failed("a", "Timeout")

    queue.retry_failed()
    assert await get(queue) == "a"
    queue.mark_processed("a")

    stats = queue.get_stats()
    assert stats["processed"] == 1
    assert stats["failed"] == 0


async def test_stats(queue):
    for url in ["a", "b", "c", "d"]:
        queue.add_url(url)
    await get(queue)  # a в работе
    queue.mark_processed(await get(queue))  # b обработан
    queue.mark_failed(await get(queue), "err")  # c упал

    assert queue.get_stats() == {
        "queued": 1,
        "in_flight": 1,
        "processed": 1,
        "failed": 1,
        "total_added": 4,
    }


# ---------- несколько воркеров ----------


@pytest.mark.parametrize("workers", [1, 3, 10])
async def test_workers_crawl_whole_graph(queue, workers):
    """Мини-краулер: воркеры добавляют «ссылки» по ходу работы и все завершаются.

    Каждый узел обрабатывается ровно один раз, никто не выходит раньше времени.
    """
    graph = {
        "root": ["a", "b", "c"],
        "a": ["a1", "a2", "root"],
        "b": ["b1", "a"],
        "c": [],
        "a1": ["a2"],
        "a2": [],
        "b1": ["root", "c"],
    }
    handled: list[str] = []

    async def worker() -> None:
        while (url := await queue.get_next()) is not None:
            await asyncio.sleep(0.001)  # «загрузка страницы»
            for link in graph[url]:
                queue.add_url(link)
            handled.append(url)
            queue.mark_processed(url)

    queue.add_url("root")
    await asyncio.wait_for(asyncio.gather(*(worker() for _ in range(workers))), TIMEOUT)

    assert sorted(handled) == sorted(graph)
    assert queue.get_stats()["processed"] == len(graph)


async def test_retry_failed_skips_url_already_queued(queue):
    """URL помечен упавшим, пока ещё стоял в очереди: retry_failed не ставит его второй раз."""
    queue.add_url("a")
    queue.mark_failed("a", "Timeout")  # "a" не брали из очереди — она там всё ещё стоит

    assert queue.retry_failed() == 0
    assert queue.failed == {}
    assert await get(queue) == "a"
    queue.mark_processed("a")
    assert await get(queue) is None  # в очереди был ровно один экземпляр


# ---------- работа вне event loop ----------


def test_add_url_outside_event_loop():
    """add_url без запущенного loop не падает: будить некого."""
    q = CrawlerQueue()

    assert q.add_url("a") is True
    assert q._loop is None


def test_add_url_after_loop_closed():
    """Loop, в котором работала очередь, закрыт: add_url не падает и забывает старый loop."""
    q = CrawlerQueue()

    async def use() -> None:
        q.add_url("a")
        await q.get_next()

    asyncio.run(use())
    assert q._loop is not None

    assert q.add_url("b") is True
    assert q._loop is None
