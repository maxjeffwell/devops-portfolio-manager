"""Registry of every check this verifier owns.

`slug` must exactly match the key used in the Doppler secret and the check
name in healthchecks.io.
"""

from dataclasses import dataclass

DAILY_WINDOW_HOURS = 26
WEEKLY_WINDOW_HOURS = 192  # 8 days
# Unused: evaluate_cronjob() takes no max_errors parameter, so this value has
# no effect on any "cronjobs"-kind check today. Retained for when an
# error-bearing non-velero check kind is added -- tightening this number
# currently changes nothing.
DEFAULT_MAX_ERRORS = 5
VELERO_MAX_ERRORS = 10


@dataclass(frozen=True)
class Check:
    slug: str
    kind: str  # "velero" | "cronjobs"
    # Each target is "namespace/name" (velero: a schedule name). A cronjobs
    # target may also be ("namespace/name", window_hours) to override the
    # check's window for that one member.
    targets: tuple
    window_hours: int
    max_errors: int


CHECKS = [
    Check("velero-daily", "velero", ("daily-backup",), DAILY_WINDOW_HOURS, VELERO_MAX_ERRORS),
    Check(
        "velero-weekly",
        "velero",
        ("weekly-backup", "weekly-backup-local", "weekly-offsite"),
        WEEKLY_WINDOW_HOURS,
        VELERO_MAX_ERRORS,
    ),
    Check(
        "velero-nas-local",
        "velero",
        ("daily-backup-nas-local",),
        DAILY_WINDOW_HOURS,
        VELERO_MAX_ERRORS,
    ),
    Check(
        "db-backups",
        "cronjobs",
        # 2026-12-27: dropped four members whose CronJobs were retired (10/01:
        # mongodb-backup-microservices, mongodb-backup-vertex-platform,
        # vertex-platform/influxdb-backup; 12/01: postgresql-backup). One missing
        # member fails the whole group with a 404, so this check had pinged /fail
        # every hour since 10/01 and said nothing about the members that remain.
        # When a CronJob listed here is removed, remove it here in the same commit.
        (
            "default/mongodb-backup",
            "default/mongodb-backup-educationelly",
            "default/mongodb-backup-educationelly-graphql",
            "monitoring/influxdb-backup",
            # 2026-12-27: weekly (Sun 05:30 America/New_York) in a daily group,
            # so it carries its own window.
            ("default/neon-pgdump", WEEKLY_WINDOW_HOURS),
        ),
        DAILY_WINDOW_HOURS,
        DEFAULT_MAX_ERRORS,
    ),
    Check(
        "dns-doppler-backups",
        "cronjobs",
        ("default/dns-zone-backup", "default/doppler-secrets-backup"),
        WEEKLY_WINDOW_HOURS,
        DEFAULT_MAX_ERRORS,
    ),
    Check(
        "restore-tests",
        "cronjobs",
        # 2026-12-27: dropped postgresql-restore-test (CronJob removed 12/01).
        (
            "default/mongodb-restore-test",
            "default/dns-zone-restore-test",
            "default/doppler-secrets-restore-test",
            # 2026-12-27: both weekly, like the rest of this group.
            "default/pg-ha-dump-restore-test",
            "velero/velero-backup-verify",
        ),
        WEEKLY_WINDOW_HOURS,
        DEFAULT_MAX_ERRORS,
    ),
    Check(
        "garage-offsite-sync",
        "cronjobs",
        ("default/garage-offsite-sync",),
        WEEKLY_WINDOW_HOURS,
        DEFAULT_MAX_ERRORS,
    ),
]

# Not a member of CHECKS: the verifier's own liveness check, pinged by main()
# after a completed pass. Kept separate so a bug in the registry loop cannot
# make the verifier report itself healthy.
SELF_CHECK_SLUG = "healthchecks-verifier"
