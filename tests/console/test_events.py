import asyncio

from sitewatch.console.events import EventBus


async def _t_publish_subscribe_order_and_unsubscribe() -> None:
    bus = EventBus()
    sub = bus.subscribe()
    for i in range(3):
        bus.publish("k", {"i": i})
    got = [await asyncio.wait_for(sub.__anext__(), 1) for _ in range(3)]
    assert [e.data["i"] for e in got] == [0, 1, 2]
    await sub.aclose()
    bus.publish("k", {"i": 9})
    await asyncio.sleep(0)
    assert bus._subs == []  # type: ignore[reportPrivateUsage]


async def _t_slow_subscriber_drops_oldest() -> None:
    bus = EventBus(queue_size=3)
    sub = bus.subscribe()
    for i in range(10):
        bus.publish("k", {"i": i})
    await asyncio.sleep(0.01)
    got = [(await sub.__anext__()).data["i"] for _ in range(3)]
    assert got == [7, 8, 9]


async def _t_publish_from_thread() -> None:
    bus = EventBus()
    bus.bind_loop(asyncio.get_running_loop())
    sub = bus.subscribe()
    await asyncio.to_thread(bus.publish, "site", {"x": 1})
    ev = await asyncio.wait_for(sub.__anext__(), 1)
    assert ev.kind == "site"


def test_publish_subscribe_order_and_unsubscribe() -> None:
    asyncio.run(_t_publish_subscribe_order_and_unsubscribe())


def test_slow_subscriber_drops_oldest() -> None:
    asyncio.run(_t_slow_subscriber_drops_oldest())


def test_publish_from_thread() -> None:
    asyncio.run(_t_publish_from_thread())
