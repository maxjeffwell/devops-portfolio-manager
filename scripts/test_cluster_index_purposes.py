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


def test_check_refuses_password_with_empty_user_or_slash():
    assert cp.check(doc(Namespace__a="Cache at redis://:" + "s3cretpw" + "@cache.example.org."))
    assert cp.check(doc(Namespace__a="Db at postgres://app:" + "ab/cd/ef" + "@db.example.org/x."))


def test_check_scans_every_string_that_is_published():
    hexy = "ab12" * 8
    assert cp.check({"written": hexy, "entries": {"Namespace/a": {"text": "Fine.", "written_for": ""}}})
    assert cp.check({"written": "2026-12-26", "entries": {"Namespace/" + hexy: {"text": "Fine.", "written_for": ""}}})
    assert cp.check({"written": "2026-12-26", "entries": {"Namespace/a": {"text": "Fine.", "written_for": "not-a-hash"}}})
    assert cp.check({"written": "2026-12-26", "entries": {"Namespace/a": {"text": "Fine.", "written_for": "", "extra": "x"}}})
    assert cp.check({"written": "2026-12-26", "extra": "x", "entries": {"Namespace/a": {"text": "Fine.", "written_for": ""}}})
    assert cp.check({"written": "2026-12-26", "entries": {"Namespace/a": {"text": "Fine.", "written_for": "0123456789abcdef"}}}) == []


def test_check_names_the_secret_key_not_its_value():
    problems = cp.check(doc(Namespace__a="The password is correct-horse here."), secret_values={"SHOP_DB_PASSWORD": "correct-horse"})
    assert problems == ["Namespace/a: contains the value of stored secret SHOP_DB_PASSWORD"]


def test_comparable_secrets_skips_public_and_short_values():
    kept, skipped = cp.comparable({"DOPPLER_PROJECT": "portfolio", "VITE_INDEX_NAME": "site-index", "DB_PASSWORD": "correct-horse", "PORT": "8080", "N": 5})
    assert kept == {"DB_PASSWORD": "correct-horse"}
    assert skipped == {"public by name": 2, "shorter than 8 characters": 1}


def test_apply_publishes_only_validated_fields(tmp_path):
    p = tmp_path / "purposes.json"
    p.write_text(json.dumps(doc(Namespace__a="Helpers.")))
    sent = []
    assert cp.apply(str(p), run=lambda *a, **k: sent.append(k["stdin"]) or "ok", secret_values={}) == 0
    cm = json.loads(sent[0])
    assert json.loads(cm["data"]["purposes.json"]) == {"written": "2026-12-26", "entries": {"Namespace/a": {"text": "Helpers.", "written_for": ""}}}


def test_long_lower_case_token_is_refused_but_kubernetes_names_pass():
    assert cp.check(doc(Namespace__a="Key " + "k3x9" * 8 + " here."))                      # lower case + digits, no hyphens
    assert cp.check(doc(Namespace__a="Key sk-" + "a1b2c3d4e5f6g7h8i9j0k1l2m3" + " here."))  # one long mixed segment
    assert cp.check(doc(Namespace__a="Prometheus is prometheus-prometheus-kube-prometheus-prometheus, replica web-5d9f7c6b8-abcde.")) == []


def test_ref_parts_are_scanned_for_every_shape():
    long_name = "StatefulSet/monitoring/prometheus-prometheus-kube-prometheus-prometheus"
    assert cp.check({"written": "2026-12-26", "entries": {long_name: {"text": "Fine.", "written_for": ""}}}) == []
    bad = "Secret/shop/" + "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z"
    assert cp.check({"written": "2026-12-26", "entries": {bad: {"text": "Fine.", "written_for": ""}}})
    named = cp.check({"written": "2026-12-26", "entries": {"Secret/shop/correct-horse": {"text": "Fine.", "written_for": ""}}}, secret_values={"DB_PASSWORD": "correct-horse"})
    assert named == ["entry 1: its key contains the value of stored secret DB_PASSWORD"]


def test_secret_spanning_ref_parts_is_found():
    got = cp.check({"written": "2026-12-26", "entries": {"Secret/correct/horse-battery": {"text": "Fine.", "written_for": ""}}}, secret_values={"DB_PASSWORD": "correct/horse-battery"})
    assert got == ["entry 1: its key contains the value of stored secret DB_PASSWORD"]


# --- final review fixes ---------------------------------------------------------
def test_stamp_leaves_already_stamped_statements_alone():
    d = doc(Application__argocd__shop="The web shop.", Application__argocd__blog="The blog.")
    d["entries"]["Application/argocd/shop"]["written_for"] = "0123456789abcdef"
    out = cp.stamp(d, {"shop": "aaaaaaaaaaaaaaaa", "blog": "bbbbbbbbbbbbbbbb"}, today="2026-12-27")
    assert out["entries"]["Application/argocd/shop"]["written_for"] == "0123456789abcdef"     # not re-blessed
    assert out["entries"]["Application/argocd/blog"]["written_for"] == "bbbbbbbbbbbbbbbb"
    again = cp.stamp(d, {"shop": "aaaaaaaaaaaaaaaa", "blog": "bbbbbbbbbbbbbbbb"}, refs=["Application/argocd/shop"])
    assert again["entries"]["Application/argocd/shop"]["written_for"] == "aaaaaaaaaaaaaaaa"
    everything = cp.stamp(d, {"shop": "aaaaaaaaaaaaaaaa", "blog": "bbbbbbbbbbbbbbbb"}, all_=True)
    assert everything["entries"]["Application/argocd/shop"]["written_for"] == "aaaaaaaaaaaaaaaa"


def test_stale_lists_statements_whose_application_changed():
    d = doc(Application__argocd__shop="The web shop.", Application__argocd__blog="The blog.")
    d["entries"]["Application/argocd/shop"]["written_for"] = "0123456789abcdef"
    d["entries"]["Application/argocd/blog"]["written_for"] = "bbbbbbbbbbbbbbbb"
    assert cp.stale(d, {"shop": "aaaaaaaaaaaaaaaa", "blog": "bbbbbbbbbbbbbbbb"}) == ["Application/argocd/shop"]


def test_statement_for_a_resource_with_slashes_in_its_name():
    d = {"written": "2026-12-26", "entries": {"Endpoint/192.168.1.5:/volume1/media": {"text": "The media share on the NAS.", "written_for": ""}}}
    assert cp.check(d) == []


def test_ref_with_a_url_password_spread_over_slashes_is_refused():
    bad = "Endpoint/db/postgres://app:" + "hunter22" + "@db.example.org/shop"
    got = cp.check({"written": "2026-12-26", "entries": {bad: {"text": "Fine.", "written_for": ""}}})
    assert got and all("hunter22" not in g for g in got)
    assert cp.check({"written": "2026-12-26", "entries": {"Endpoint/192.168.1.5:/volume1/media": {"text": "The media share.", "written_for": ""}}}) == []
