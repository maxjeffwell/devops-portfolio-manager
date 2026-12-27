from datetime import datetime, timedelta, timezone

from scripts.healthchecks.checks import CHECKS, Check
from scripts.healthchecks.verifier import _judge, run_all

NOW = datetime(2026, 8, 10, 12, 0, 0, tzinfo=timezone.utc)


class FakeClient:
    def __init__(self, backups=None, cronjobs=None, suspended=None):
        self.backups = backups or {}
        self.cronjobs = cronjobs or {}
        self.suspended = set(suspended or ())

    def list_velero_backups(self, schedule_name):
        return self.backups.get(schedule_name, [])

    def cronjob_last_success(self, namespace, name):
        return self.cronjobs.get((namespace, name))

    def cronjob_suspended(self, namespace, name):
        return (namespace, name) in self.suspended


class FakePinger:
    def __init__(self):
        self.sent = []

    def send(self, uuid, ok, note):
        self.sent.append((uuid, ok, note))
        return True


def test_check_slugs_are_unique():
    slugs = [c.slug for c in CHECKS]
    assert len(slugs) == len(set(slugs))


def test_plan_stays_within_free_tier():
    # Budget guard. 7 registry checks + cluster heartbeat + verifier self-check
    # = 9 here; 6 follow-on; 3 inline = 18 of 20. Raising this number without
    # raising the plan's budget is how a free-tier account silently overflows.
    assert len(CHECKS) == 7


def test_velero_daily_failure_pings_fail():
    client = FakeClient(
        backups={
            "daily-backup": [
                {"phase": "PartiallyFailed", "errors": 76, "completion": NOW - timedelta(hours=6)}
            ]
        }
    )
    pinger = FakePinger()
    results = run_all(client, pinger, {"velero-daily": "uuid-daily"}, NOW)

    daily = [r for r in results if r[0] == "velero-daily"][0]
    assert daily[1].ok is False
    assert ("uuid-daily", False, daily[1].reason) in pinger.sent


def test_clean_velero_daily_pings_success():
    client = FakeClient(
        backups={
            "daily-backup": [
                {"phase": "Completed", "errors": 0, "completion": NOW - timedelta(hours=6)}
            ]
        }
    )
    pinger = FakePinger()
    run_all(client, pinger, {"velero-daily": "uuid-daily"}, NOW)
    assert pinger.sent[0][1] is True


def test_check_without_uuid_is_skipped_not_crashed():
    client = FakeClient()
    pinger = FakePinger()
    results = run_all(client, pinger, {}, NOW)
    assert pinger.sent == []
    assert all(sent is False for _, _, sent in results)


def test_grouped_cronjob_check_fails_if_one_member_stale():
    client = FakeClient(
        cronjobs={
            ("default", "postgresql-backup"): NOW - timedelta(hours=3),
            ("default", "mongodb-backup"): NOW - timedelta(hours=99),
            ("default", "mongodb-backup-educationelly"): NOW - timedelta(hours=3),
            ("default", "mongodb-backup-educationelly-graphql"): NOW - timedelta(hours=3),
            ("default", "mongodb-backup-microservices"): NOW - timedelta(hours=3),
            ("default", "mongodb-backup-vertex-platform"): NOW - timedelta(hours=3),
            ("monitoring", "influxdb-backup"): NOW - timedelta(hours=3),
            ("vertex-platform", "influxdb-backup"): NOW - timedelta(hours=3),
        }
    )
    pinger = FakePinger()
    results = run_all(client, pinger, {"db-backups": "uuid-db"}, NOW)
    db = [r for r in results if r[0] == "db-backups"][0]
    assert db[1].ok is False
    assert "mongodb-backup" in db[1].reason


def test_suspended_cronjob_passes_even_when_stale():
    from scripts.healthchecks.evaluate import evaluate_cronjob

    verdict = evaluate_cronjob(
        NOW - timedelta(hours=99), now=NOW, window_hours=24, suspended=True
    )
    assert verdict.ok
    assert verdict.reason == "suspended"


def test_suspended_member_does_not_fail_grouped_check():
    client = FakeClient(
        cronjobs={("default", "a"): NOW - timedelta(hours=3)},
        suspended={("default", "b")},
    )
    check = Check("grp", "cronjobs", ("default/a", "default/b"), 24, 0)
    assert _judge(check, client, NOW).ok


def test_a_member_can_carry_its_own_window_inside_a_daily_group():
    # A weekly job in a daily group: stale by the group's 24 h, fine by its own 192 h.
    client = FakeClient(
        cronjobs={
            ("default", "daily"): NOW - timedelta(hours=2),
            ("default", "weekly"): NOW - timedelta(hours=150),
        }
    )
    check = Check("grp", "cronjobs", ("default/daily", ("default/weekly", 192)), 24, 0)
    assert _judge(check, client, NOW).ok is True


def test_a_member_with_its_own_window_still_fails_when_it_exceeds_it():
    client = FakeClient(
        cronjobs={
            ("default", "daily"): NOW - timedelta(hours=2),
            ("default", "weekly"): NOW - timedelta(hours=200),
        }
    )
    check = Check("grp", "cronjobs", ("default/daily", ("default/weekly", 192)), 24, 0)
    verdict = _judge(check, client, NOW)
    assert verdict.ok is False and "weekly" in verdict.reason and "192h" in verdict.reason


def test_every_registered_cronjob_target_is_well_formed():
    for check in CHECKS:
        if check.kind != "cronjobs":
            continue
        for target in check.targets:
            name, window = target if isinstance(target, tuple) else (target, check.window_hours)
            assert name.count("/") == 1 and window > 0
