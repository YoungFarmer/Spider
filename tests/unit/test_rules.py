import time

import pytest

from spider.daemon.rules import RuleEngine, RuleError, match_request, parse_match_spec
from spider.daemon.store import Store


def test_parse_match_spec():
    assert parse_match_spec("GET */v1/user/*") == {"method": "GET", "url": "*/v1/user/*"}
    assert parse_match_spec("*/login") == {"method": "*", "url": "*/login"}


def test_match_request_url_query_header():
    m = {"method": "POST", "url": "*://api.x.com/v1/*", "query": {"env": "test"}, "header": {"X-Role": "admin*"}}
    assert match_request(
        m,
        method="POST",
        scheme="https",
        host="api.x.com",
        port=443,
        path="/v1/order",
        query="env=test",
        query_items={"env": "test"},
        headers={"x-role": "admin-1"},
    )
    assert not match_request(
        m,
        method="GET",
        scheme="https",
        host="api.x.com",
        port=443,
        path="/v1/order",
        query="env=test",
        query_items={"env": "test"},
        headers={"x-role": "admin-1"},
    )


def test_rule_engine_priority_times_and_ttl(tmp_path):
    store = Store(tmp_path / "test.db", tmp_path / "bodies")
    engine = RuleEngine(store)

    r1 = engine.create({"match": "GET */item", "action": {"type": "replace", "status": 200, "body": "low"}, "priority": 1})
    r2 = engine.create(
        {"match": "GET */item", "action": {"type": "replace", "status": 201, "body": "high"}, "priority": 10, "times": 1}
    )

    req = dict(method="GET", scheme="http", host="a.test", port=80, path="/item", query="", query_items={}, headers={})
    hit1 = engine.find_match(**req)
    assert hit1["id"] == r2["id"]
    assert engine.get(r2["id"])["status"] == "exhausted"

    # Second hit should fall through to r1
    hit2 = engine.find_match(**req)
    assert hit2["id"] == r1["id"]

    # Expired TTL rule is skipped
    r3 = engine.create(
        {
            "match": "GET */ttl",
            "action": {"type": "replace", "status": 200, "body": "x"},
            "expires_at": time.time() - 1,
        }
    )
    assert engine.get(r3["id"])["status"] == "expired"
    assert engine.find_match(**{**req, "path": "/ttl"}) is None

    with pytest.raises(RuleError):
        engine.create({"match": "GET */bad", "action": {"type": "patch", "ops": ["bad op"]}})
    store.close()


def test_group_disabled_solo_and_bulk(tmp_path):
    store = Store(tmp_path / "g.db", tmp_path / "bodies")
    engine = RuleEngine(store)

    r1 = engine.create(
        {"match": "GET */rec", "action": {"type": "replace", "body": "1"}, "group": "rec", "enabled": False}
    )
    r2 = engine.create(
        {"match": "GET */rec", "action": {"type": "replace", "body": "2"}, "group": "rec", "enabled": True}
    )
    r3 = engine.create(
        {"match": "GET */other", "action": {"type": "replace", "body": "3"}, "group": "other", "enabled": True}
    )
    assert engine.get(r1["id"])["status"] == "disabled"
    assert len(engine.list(group="rec", compact=True)) == 2

    res = engine.solo(r1["id"])
    assert res["rule"]["enabled"] is True
    assert res["disabled"] == [r2["id"]]
    # Unrelated group stays enabled
    assert engine.get(r3["id"])["enabled"] is True

    # Solo with all_rules=True disables other groups too
    res2 = engine.solo(r2["id"], all_rules=True)
    assert set(res2["disabled"]) == {r1["id"], r3["id"]}

    # Delete by group
    deleted = engine.delete_all(group="rec")
    assert set(deleted) == {r1["id"], r2["id"]}
    assert [r["id"] for r in engine.list()] == [r3["id"]]
    store.close()
