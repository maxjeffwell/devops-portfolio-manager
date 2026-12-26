import importlib.util
import os

spec = importlib.util.spec_from_file_location("cmp", os.path.join(os.path.dirname(__file__), "phoenix-lunary-compare.py"))
cmp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cmp)


def row(id_, kind="turn", day="2026-12-27", sender="claude-code", end="2026-12-27T10:00:05+00:00"):
    return {"id": id_, "kind": kind, "day": day, "sender": sender, "end": end}


def test_matching_sets_are_clean():
    rows = [row("a" * 32), row("b" * 16, "tool"), row("c" * 32, "gateway", sender="gateway")]
    out = cmp.compare(rows, [dict(r) for r in rows])
    assert out["only_lunary"] == out["only_phoenix"] == out["changed_after_send"] == []
    assert out["by_day"]["2026-12-27"]["claude-code"] == {"turn": [1, 1], "tool": [1, 1]}


def test_missing_in_phoenix_is_listed():
    out = cmp.compare([row("a" * 32), row("b" * 16, "llm")], [row("a" * 32)])
    assert out["only_lunary"] == [{"id": "b" * 16, "kind": "llm", "day": "2026-12-27", "sender": "claude-code"}]
    assert out["only_phoenix"] == []
    assert out["by_day"]["2026-12-27"]["claude-code"]["llm"] == [1, 0]


def test_extra_in_phoenix_is_listed():
    out = cmp.compare([], [row("d" * 16, "tool")])
    assert [r["id"] for r in out["only_phoenix"]] == ["d" * 16]


def test_end_time_difference_is_not_a_miss():
    out = cmp.compare([row("a" * 32, end="2026-12-27T10:00:09+00:00")], [row("a" * 32, end="2026-12-27T10:00:05+00:00")])
    assert out["only_lunary"] == out["only_phoenix"] == []
    assert [r["id"] for r in out["changed_after_send"]] == ["a" * 32]


def test_sub_second_end_difference_is_ignored():
    out = cmp.compare([row("a" * 32, end="2026-12-27T10:00:05.400+00:00")], [row("a" * 32, end="2026-12-27T10:00:05+00:00")])
    assert out["changed_after_send"] == []


def test_counts_group_by_day_sender_kind():
    lun = [row("a" * 32), row("b" * 32, day="2026-12-28"), row("c" * 32, "gateway", sender="gateway")]
    out = cmp.compare(lun, lun[:1])
    assert out["by_day"] == {
        "2026-12-27": {"claude-code": {"turn": [1, 1]}, "gateway": {"gateway": [1, 0]}},
        "2026-12-28": {"claude-code": {"turn": [1, 0]}},
    }


def test_count_only_kinds_are_counted_but_never_listed():
    lun = [row("x1", "litellm", sender="gateway"), row("x2", "litellm", sender="gateway")]
    out = cmp.compare(lun, [row("y1", "litellm", sender="gateway")])
    assert out["by_day"]["2026-12-27"]["gateway"]["litellm"] == [2, 1]
    assert out["only_lunary"] == out["only_phoenix"] == []


def test_lunary_id_mapping():
    u = "3f2b8c1e-9a4d-4e6f-8b7a-1c2d3e4f5a6b"
    assert cmp.lunary_id(u, "turn") == "3f2b8c1e9a4d4e6f8b7a1c2d3e4f5a6b"
    assert cmp.lunary_id(u, "gateway") == "3f2b8c1e9a4d4e6f8b7a1c2d3e4f5a6b"
    assert cmp.lunary_id(u, "tool") == cmp.lunary_id(u, "llm") == cmp.lunary_id(u, "subagent") == "3f2b8c1e9a4d4e6f"
