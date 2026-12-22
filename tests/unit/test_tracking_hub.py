import json

from app.tracking.hub import QUEUE_MAXSIZE, TrackingHub


async def test_routes_only_to_subscribers_of_that_order():
    hub = TrackingHub()
    q1 = hub.subscribe("o1")
    q2 = hub.subscribe("o2")
    assert hub.dispatch("track:o1", json.dumps({"type": "status", "status": "READY"})) == 1
    assert q1.qsize() == 1 and q2.qsize() == 0
    assert (await q1.get())["status"] == "READY"
    assert hub.dispatch("track:nobody", "{}") == 0


async def test_unsubscribe_cleans_up():
    hub = TrackingHub()
    q = hub.subscribe("o1")
    hub.unsubscribe("o1", q)
    assert hub.subscriber_count() == 0
    assert hub.dispatch("track:o1", "{}") == 0


async def test_full_queue_drops_oldest():
    hub = TrackingHub()
    q = hub.subscribe("o1")
    for i in range(QUEUE_MAXSIZE + 5):
        hub.dispatch("track:o1", json.dumps({"n": i}))
    assert q.qsize() == QUEUE_MAXSIZE
    assert (await q.get())["n"] == 5  # the 5 oldest were dropped


async def test_malformed_message_is_ignored():
    hub = TrackingHub()
    q = hub.subscribe("o1")
    assert hub.dispatch("track:o1", "not json") == 0
    assert q.empty()
