import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from sitewatch.site_agent.central_client import (
    CentralAuthRejected,
    CentralClient,
    CentralRejected,
    CentralUnavailable,
    Forwarder,
)
from sitewatch.site_agent.frigate_api import FrigateMedia
from sitewatch.site_agent.outbox import Outbox, OutboxItem
from tests.conftest import FakeClock

NOW = datetime(2026, 12, 22, 6, 0, tzinfo=UTC)
SITE = "construction-b"
JSON = "application/json"


def body(i: int) -> bytes:
    return f'{{"i": {i}}}'.encode()


def enq(ob: Outbox, kind, key, b=b"x", ct=JSON, seq=0):  # type: ignore[no-untyped-def]
    ob.enqueue(kind, key, b, ct, seq, site_id=SITE)


class FakeCentral:
    def __init__(self, down: bool = False, status: int = 200) -> None:
        self.down = down
        self.status = status
        self.requests: list[httpx.Request] = []
        self.received_keys: list[str] = []

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down")
        self.requests.append(request)
        parts = request.url.path.split("/")
        self.received_keys.append(parts[5] if len(parts) > 5 else "")
        return httpx.Response(self.status)

    def client(self, site_id: str = SITE) -> CentralClient:
        http = httpx.Client(transport=httpx.MockTransport(self._handle))
        return CentralClient("http://central", site_id, "k3y", http)


def item(kind: str, key: str = "inc1") -> OutboxItem:
    return OutboxItem(1, kind, key, b"data", "x/y", 1, 0, SITE)  # type: ignore[arg-type]


def test_outage_then_replay_preserves_order(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    central = FakeCentral(down=True)
    fw = Forwarder(ob, {SITE: central.client()}, clock)
    for i in range(1, 4):
        ob.enqueue("incident", f"inc{i}", body(i), JSON, seq=1, site_id=SITE)
    assert fw.run_once() == 0 and ob.pending_count() == 3
    central.down = False
    clock.advance(600)
    assert fw.run_once() == 3 and central.received_keys == ["inc1", "inc2", "inc3"]
    assert ob.pending_count() == 0


def test_newer_seq_replaces_pending_older(tmp_path) -> None:
    ob = Outbox(tmp_path / "o.db")
    enq(ob, "incident", "inc1", b"v1", seq=1)
    enq(ob, "incident", "inc1", b"v2", seq=2)
    enq(ob, "incident", "inc1", b"stale", seq=1)
    assert [i.body for i in ob.due(NOW)] == [b"v2"]


def test_replacement_is_per_site(tmp_path) -> None:
    ob = Outbox(tmp_path / "o.db")
    ob.enqueue("incident", "inc1", b"a", JSON, 1, site_id="a")
    ob.enqueue("incident", "inc1", b"b", JSON, 1, site_id="b")
    assert ob.pending_count() == 2


def test_heartbeat_replaced(tmp_path) -> None:
    ob = Outbox(tmp_path / "o.db")
    enq(ob, "heartbeat", SITE, b"h1")
    enq(ob, "heartbeat", SITE, b"h2")
    assert [i.body for i in ob.due(NOW)] == [b"h2"]


def test_priority_order(tmp_path) -> None:
    ob = Outbox(tmp_path / "o.db")
    enq(ob, "heartbeat", SITE)
    enq(ob, "snapshot", "inc1", ct="image/jpeg")
    enq(ob, "incident", "inc1")
    assert [i.kind for i in ob.due(NOW)] == ["incident", "snapshot", "heartbeat"]


def test_backoff_caps_at_60s(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    enq(ob, "incident", "inc1", seq=1)
    for _ in range(10):
        d = ob.due(clock.now() + timedelta(days=1))[0]
        ob.mark_failed(d.id, d.version, clock.now())
    assert ob.due(clock.now()) == []
    clock.advance(60)
    assert len(ob.due(clock.now())) == 1


def test_first_failure_backs_off_2s(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    enq(ob, "incident", "inc1", seq=1)
    d = ob.due(clock.now())[0]
    ob.mark_failed(d.id, d.version, clock.now())
    clock.advance(1)
    assert ob.due(clock.now()) == []
    clock.advance(1)
    assert ob.due(clock.now())[0].attempts == 1


def test_outbox_survives_restart(tmp_path) -> None:
    enq(Outbox(tmp_path / "sub" / "o.db"), "incident", "x", b"1", seq=1)
    assert Outbox(tmp_path / "sub" / "o.db").pending_count() == 1


def test_concurrent_enqueue(tmp_path) -> None:
    ob = Outbox(tmp_path / "o.db")
    errors: list[Exception] = []

    def work(n: int) -> None:
        try:
            for i in range(50):
                ob.enqueue("motion", f"{n}:{i}", b"m", JSON, site_id=SITE)
                ob.due(NOW)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and ob.pending_count() == 100


@pytest.mark.parametrize(
    ("kind", "method", "path", "ctype"),
    [
        ("incident", "PUT", "/api/v1/ingest/incidents/inc1", "x/y"),
        ("snapshot", "PUT", "/api/v1/ingest/incidents/inc1/snapshot", "x/y"),
        ("clip", "PUT", "/api/v1/ingest/incidents/inc1/clip", "x/y"),
        ("heartbeat", "POST", "/api/v1/ingest/heartbeats", "x/y"),
        ("motion", "POST", "/api/v1/ingest/motion", "x/y"),
    ],
)
def test_client_routes(kind: str, method: str, path: str, ctype: str) -> None:
    central = FakeCentral()
    central.client().send(item(kind))
    req = central.requests[0]
    assert (req.method, req.url.path) == (method, path)
    assert req.headers["x-site-key"] == "k3y"
    assert req.headers["content-type"] == ctype
    assert req.content == b"data"


def test_client_status_mapping() -> None:
    with pytest.raises(CentralUnavailable):
        FakeCentral(status=500).client().send(item("incident"))
    with pytest.raises(CentralUnavailable):
        FakeCentral(down=True).client().send(item("incident"))
    FakeCentral(status=409).client().send(item("incident"))
    with pytest.raises(CentralRejected, match="400"):
        FakeCentral(status=400).client().send(item("incident"))


def test_forwarder_drops_rejected_and_continues(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    enq(ob, "incident", "bad", seq=1)
    enq(ob, "incident", "good", seq=1)

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400 if request.url.path.endswith("/bad") else 200)

    http = httpx.Client(transport=httpx.MockTransport(handle))
    fw = Forwarder(ob, {SITE: CentralClient("http://c", SITE, "k", http)}, clock)
    assert fw.run_once() == 1
    assert ob.pending_count() == 0


def test_forwarder_unknown_site_stays_pending(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    ob.enqueue("incident", "i", b"x", JSON, 1, site_id="other")
    assert Forwarder(ob, {SITE: FakeCentral().client()}, clock).run_once() == 0
    assert ob.pending_count() == 1


JPEG = b"\xff\xd8\xff\xe0" + b"0" * 10
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 10


def frigate(status: int = 200, content: bytes = b"", raises: bool = False):  # type: ignore[no-untyped-def]
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if raises:
            raise httpx.ConnectTimeout("t")
        return httpx.Response(status, content=content)

    return FrigateMedia(
        "http://frigate:5000", httpx.Client(transport=httpx.MockTransport(handle))
    ), seen


def test_snapshot_magic_check() -> None:
    fm, seen = frigate(content=JPEG)
    assert fm.snapshot("e1") == JPEG
    assert str(seen[0].url) == "http://frigate:5000/api/events/e1/snapshot.jpg?bbox=1"
    assert frigate(content=b"<html>")[0].snapshot("e1") is None
    assert frigate(status=404, content=JPEG)[0].snapshot("e1") is None
    assert frigate(raises=True)[0].snapshot("e1") is None


def test_clip_window_and_validation() -> None:
    fm, seen = frigate(content=MP4)
    s = datetime(2026, 12, 22, 6, 0, tzinfo=UTC)
    e = datetime(2026, 12, 22, 6, 0, 5, tzinfo=UTC)
    assert fm.clip("con_yard", s, e) == MP4
    t = int(s.timestamp())
    assert seen[0].url.path == f"/api/con_yard/start/{t - 10}/end/{t + 15}/clip.mp4"
    long_end = datetime(2026, 12, 22, 6, 10, tzinfo=UTC)
    fm.clip("con_yard", s, long_end)
    assert seen[1].url.path == f"/api/con_yard/start/{t - 10}/end/{t + 20}/clip.mp4"
    assert frigate(content=JPEG)[0].clip("c", s, e) is None
    assert frigate(raises=True)[0].clip("c", s, e) is None


def test_inflight_incident_replacement_not_lost(tmp_path) -> None:
    ob = Outbox(tmp_path / "o.db")
    enq(ob, "incident", "inc1", b"v2", seq=2)
    it = ob.due(NOW)[0]
    enq(ob, "incident", "inc1", b"v3", seq=3)
    ob.mark_sent(it.id, it.version)
    assert ob.pending_count() == 1
    assert ob.due(NOW)[0].body == b"v3"


def test_inflight_heartbeat_replacement_not_lost(tmp_path) -> None:
    ob = Outbox(tmp_path / "o.db")
    enq(ob, "heartbeat", SITE, b"h1")
    it = ob.due(NOW)[0]
    enq(ob, "heartbeat", SITE, b"h2")
    ob.mark_sent(it.id, it.version)
    assert [i.body for i in ob.due(NOW)] == [b"h2"]


def test_mark_failed_stale_version_leaves_new_due(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    enq(ob, "incident", "inc1", b"v2", seq=2)
    it = ob.due(clock.now())[0]
    enq(ob, "incident", "inc1", b"v3", seq=3)
    ob.mark_failed(it.id, it.version, clock.now())
    due = ob.due(clock.now())
    assert [i.body for i in due] == [b"v3"] and due[0].attempts == 0


def test_forwarder_replacement_during_send(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    enq(ob, "incident", "inc1", b"v2", seq=2)
    bodies: list[bytes] = []

    def handle(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        if len(bodies) == 1:
            enq(ob, "incident", "inc1", b"v3", seq=3)
        return httpx.Response(200)

    http = httpx.Client(transport=httpx.MockTransport(handle))
    fw = Forwarder(ob, {SITE: CentralClient("http://c", SITE, "k", http)}, clock)
    assert fw.run_once() == 1
    assert ob.pending_count() == 1
    assert fw.run_once() == 1
    assert bodies == [b"v2", b"v3"] and ob.pending_count() == 0


@pytest.mark.parametrize("status", [401, 403, 408, 429])
def test_retryable_4xx_is_unavailable(status: int) -> None:
    with pytest.raises(CentralUnavailable):
        FakeCentral(status=status).client().send(item("incident"))


def test_auth_failure_logs_without_key(caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(CentralUnavailable):
        FakeCentral(status=401).client().send(item("incident"))
    assert "check SITE_API_KEYS" in caplog.text and "k3y" not in caplog.text


def test_other_4xx_rejected() -> None:
    with pytest.raises(CentralRejected):
        FakeCentral(status=422).client().send(item("incident"))


def test_forwarder_unexpected_exception_backs_off(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    enq(ob, "incident", "inc1", seq=1)

    def handle(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("boom")

    http = httpx.Client(transport=httpx.MockTransport(handle))
    fw = Forwarder(ob, {SITE: CentralClient("http://c", SITE, "k", http)}, clock)
    assert fw.run_once() == 0
    assert ob.pending_count() == 1 and ob.due(clock.now()) == []


def test_rejected_goes_to_dead_letter(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    enq(ob, "incident", "inc1", seq=1)
    fw = Forwarder(ob, {SITE: FakeCentral(status=400).client()}, clock)
    assert fw.run_once() == 0
    assert ob.pending_count() == 0 and ob.dead_letter_count() == 1


def test_invalid_key_rejected_without_request() -> None:
    central = FakeCentral()
    with pytest.raises(CentralRejected):
        central.client().send(item("snapshot", key="../../admin"))
    assert central.requests == []


def test_frigate_rejects_path_injection() -> None:
    fm, seen = frigate(content=JPEG)
    s = datetime(2026, 12, 22, 6, 0, tzinfo=UTC)
    assert fm.snapshot("../../api/config") is None
    assert fm.snapshot("..") is None
    fm2, seen2 = frigate(content=MP4)
    assert fm2.clip("a/b", s, s) is None
    assert seen == [] and seen2 == []


@pytest.mark.parametrize("bad", ["C:", "D:..", "a:b", "con", "NUL.txt", ".hidden"])
def test_unsafe_incident_ids_rejected_by_agent(bad: str) -> None:
    central = FakeCentral()
    for kind in ("incident", "snapshot", "clip"):
        with pytest.raises(CentralRejected):
            central.client().send(item(kind, key=bad))
    assert central.requests == []


# --- R46: per-site isolation in the forwarder -------------------------------------


class RecordingClient:
    """Stands in for CentralClient: records keys, or raises a fixed exception."""

    def __init__(self, site_id: str, exc: Exception | None = None) -> None:
        self.site_id = site_id
        self.exc = exc
        self.sent: list[str] = []
        self.calls = 0

    def send(self, item: OutboxItem) -> None:
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        self.sent.append(item.key)


def test_no_client_backlog_cannot_starve_healthy_site_alert(
    tmp_path, clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    ob = Outbox(tmp_path / "o.db")
    for i in range(50):
        ob.enqueue("incident", f"orphan{i}", b"{}", JSON, 1, site_id="removed-site")
    ob.enqueue("incident", "alert1", b"{}", JSON, 1, site_id="good")
    good = RecordingClient("good")
    fw = Forwarder(ob, {"good": good}, clock)  # type: ignore[dict-item]
    assert fw.run_once() == 1
    assert good.sent == ["alert1"]
    # orphaned items are kept (not deleted, not dead-lettered) and the problem is visible
    assert ob.pending_count() == 50 and ob.dead_letter_count() == 0
    warnings = [r for r in caplog.records if "removed-site" in r.getMessage()]
    assert len(warnings) == 1 and warnings[0].levelname == "WARNING"
    fw.run_once()
    assert len([r for r in caplog.records if "removed-site" in r.getMessage()]) == 1


def test_no_client_items_delivered_once_key_added(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    ob.enqueue("incident", "late", b"{}", JSON, 1, site_id="later")
    Forwarder(ob, {}, clock).run_once()
    later = RecordingClient("later")
    assert Forwarder(ob, {"later": later}, clock).run_once() == 1  # type: ignore[dict-item]
    assert later.sent == ["late"] and ob.pending_count() == 0


def test_bad_key_site_cannot_starve_healthy_site_alert(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    for i in range(80):
        ob.enqueue("incident", f"bad{i}", b"{}", JSON, 1, site_id="bad")
    ob.enqueue("incident", "alert1", b"{}", JSON, 1, site_id="good")
    good = RecordingClient("good")
    bad = RecordingClient("bad", CentralAuthRejected("central refused credentials (401)"))
    fw = Forwarder(ob, {"good": good, "bad": bad}, clock)  # type: ignore[dict-item]
    assert fw.run_once() == 1
    assert good.sent == ["alert1"]
    # the bad site was tried once this pass, then skipped; its items stay queued
    assert bad.calls == 1 and ob.pending_count() == 80 and ob.dead_letter_count() == 0


def test_bad_key_via_http_401_is_per_site(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    for i in range(3):
        ob.enqueue("incident", f"bad{i}", b"{}", JSON, 1, site_id="bad")
    ob.enqueue("incident", "alert1", b"{}", JSON, 1, site_id="good")
    bad_central = FakeCentral(status=401)
    good_central = FakeCentral()
    fw = Forwarder(
        ob, {"bad": bad_central.client("bad"), "good": good_central.client("good")}, clock
    )
    assert fw.run_once() == 1
    assert good_central.received_keys == ["alert1"] and len(bad_central.requests) == 1


def test_central_down_still_stops_whole_pass(tmp_path, clock: FakeClock) -> None:
    ob = Outbox(tmp_path / "o.db")
    ob.enqueue("incident", "a1", b"{}", JSON, 1, site_id="a")
    ob.enqueue("incident", "b1", b"{}", JSON, 1, site_id="b")
    a = RecordingClient("a", CentralUnavailable("central returned 503"))
    b = RecordingClient("b", CentralUnavailable("central returned 503"))
    fw = Forwarder(ob, {"a": a, "b": b}, clock)  # type: ignore[dict-item]
    assert fw.run_once() == 0
    assert a.calls + b.calls == 1


def test_due_is_fair_across_sites_incidents_first(tmp_path) -> None:
    ob = Outbox(tmp_path / "o.db")
    for i in range(5):
        ob.enqueue("incident", f"a{i}", b"{}", JSON, 1, site_id="a")
    ob.enqueue("heartbeat", "b", b"{}", JSON, site_id="b")
    ob.enqueue("incident", "b0", b"{}", JSON, 1, site_id="b")
    due = ob.due(NOW, limit=3)
    assert [(i.site_id, i.key) for i in due] == [("a", "a0"), ("b", "b0"), ("a", "a1")]
    assert [i.key for i in ob.due(NOW, site_ids={"b"})] == ["b0", "b"]
    assert ob.due(NOW, site_ids=set()) == []


def test_401_403_raise_auth_rejected() -> None:
    for status in (401, 403):
        with pytest.raises(CentralAuthRejected):
            FakeCentral(status=status).client().send(item("incident"))
