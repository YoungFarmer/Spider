import pytest

from spider.daemon.patch import PatchError, apply_op, apply_patch, get_path, merge_patch


def test_get_path_basic_and_wildcard():
    doc = {"code": 0, "data": {"user": {"vip": False}, "items": [{"id": 1}, {"id": 2}]}}
    assert get_path(doc, ".") == (True, doc)
    assert get_path(doc, ".data.user.vip") == (True, False)
    assert get_path(doc, ".data.items[1].id") == (True, 2)
    assert get_path(doc, ".data.items[-1].id") == (True, 2)
    assert get_path(doc, ".data.items[*].id") == (True, [1, 2])
    assert get_path(doc, ".data.missing") == (False, None)


def test_apply_op_assign_delete_and_wildcard():
    doc = {"data": {"vip": False, "ads": [1, 2], "items": [{"name": "a"}, {"name": "b"}]}}
    doc = apply_op(doc, ".data.vip = true")
    doc = apply_op(doc, ".data.items[*].vip = true")
    doc = apply_op(doc, "del(.data.ads)")
    doc = apply_op(doc, ".data.extra.nested = 42")
    assert doc == {
        "data": {
            "vip": True,
            "items": [{"name": "a", "vip": True}, {"name": "b", "vip": True}],
            "extra": {"nested": 42},
        }
    }


def test_merge_patch_rfc7386():
    doc = {"a": 1, "b": {"x": 10, "y": 20}}
    out = merge_patch(doc, {"b": {"y": None, "z": 30}, "c": "ok"})
    assert out == {"a": 1, "b": {"x": 10, "z": 30}, "c": "ok"}


def test_apply_patch_combined():
    doc = {"data": {"items": [1, 2, 3]}}
    out = apply_patch(doc, ops=[".data.items = []"], merge={"code": 0})
    assert out == {"code": 0, "data": {"items": []}}


def test_invalid_expressions():
    with pytest.raises(PatchError):
        get_path({}, "no_dot")
    with pytest.raises(PatchError):
        apply_op({}, "not_an_assignment")
