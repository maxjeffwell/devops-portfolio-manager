import importlib.util
import json
import os

import pytest

spec = importlib.util.spec_from_file_location("cp", os.path.join(os.path.dirname(__file__), "cluster-index-purposes.py"))
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)


def doc(**texts):
    return {"written": "2026-12-26", "entries": {r.replace("__", "/"): {"text": t, "written_for": ""} for r, t in texts.items()}}


def test_check_refuses_url_with_password():
    problems = cp.check(doc(Namespace__shop="Talks to postgres://shop:" + "hunter2" + "@db.example.org/shop."))
    assert len(problems) == 1 and "Namespace/shop" in problems[0] and "hunter2" not in problems[0]


def test_check_refuses_long_hex_and_garage_key_id():
    assert cp.check(doc(Namespace__a="Key " + "GK" + "0123456789abcdef01234567" + " is used."))
    assert cp.check(doc(Namespace__a="Token " + "ab12" * 8 + "."))
    assert cp.check(doc(Namespace__a="Blob " + "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo" + "x1" + "."))


def test_check_refuses_a_known_secret_value():
    problems = cp.check(doc(Namespace__a="The password is correct-horse here."), secret_values=["correct-horse", "short"])
    assert len(problems) == 1 and "correct-horse" not in problems[0]


def test_check_accepts_plain_sentences():
    d = doc(Application__argocd__shop="The web shop people buy from; also called the store. Its database is the main PostgreSQL at pg-ha.home.arpa:5000.",
            **{"Endpoint__10.0.0.5:5432": "The main PostgreSQL database, outside the cluster."})
    assert cp.check(d, secret_values=["something-else-entirely"]) == []


def test_check_refuses_bad_shape():
    assert cp.check({"entries": []})
    assert cp.check({"written": "2026-12-26", "entries": {"not a ref": {"text": "x", "written_for": ""}}})
    assert cp.check({"written": "2026-12-26", "entries": {"Namespace/a": {"text": "", "written_for": ""}}})


def test_stamp_fills_written_for_and_keeps_text():
    d = doc(Application__argocd__shop="The web shop.", Namespace__tools="Helpers.", Application__argocd__gone="Old.")
    out = cp.stamp(d, {"shop": "abc123"}, today="2026-12-27")
    assert out["entries"]["Application/argocd/shop"] == {"text": "The web shop.", "written_for": "abc123"}
    assert out["entries"]["Namespace/tools"]["written_for"] == ""
    assert out["entries"]["Application/argocd/gone"]["written_for"] == ""
    assert out["written"] == "2026-12-27"
    assert d["entries"]["Application/argocd/shop"]["written_for"] == ""        # input untouched


def test_apply_refuses_when_check_fails(tmp_path):
    p = tmp_path / "purposes.json"
    p.write_text(json.dumps(doc(Namespace__a="Token " + "ab12" * 8 + ".")))
    ran = []
    assert cp.apply(str(p), run=lambda *a, **k: ran.append(a), secret_values=[]) != 0
    assert ran == []
    p.write_text(json.dumps(doc(Namespace__a="Helpers.")))
    assert cp.apply(str(p), run=lambda *a, **k: ran.append(a) or "ok", secret_values=[]) == 0
    assert len(ran) == 1
