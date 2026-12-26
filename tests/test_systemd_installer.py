from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_docker_systemd_installer_covers_every_timer(tmp_path: Path) -> None:
    staged_systemd = tmp_path / "systemd"
    calls_file = tmp_path / "systemctl-calls"
    fake_systemctl = tmp_path / "systemctl"
    fake_systemctl.write_text(
        '#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >> "$SYSTEMCTL_CALLS_FILE"\n',
        encoding="utf-8",
    )
    fake_systemctl.chmod(0o755)
    env = {
        **os.environ,
        "INSTALL_DIR": "/custom/hs-api",
        "SYSTEMD_DIR": str(staged_systemd),
        "SYSTEMCTL_BIN": str(fake_systemctl),
        "SYSTEMCTL_CALLS_FILE": str(calls_file),
    }

    subprocess.run(
        ["bash", str(ROOT / "scripts/install-docker-systemd.sh")],
        check=True,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    expected_timers = sorted(
        path.name for path in (ROOT / "systemd").glob("hs-data-api-docker-*.timer")
    )
    assert "hs-data-api-docker-rebuild-hsreplay-index.timer" in expected_timers
    assert "hs-data-api-docker-refresh-vicious-syndicate.timer" in expected_timers
    installed_timers = sorted(
        path.name for path in staged_systemd.glob("hs-data-api-docker-*.timer")
    )
    calls = calls_file.read_text(encoding="utf-8").splitlines()
    enabled_timers = sorted(
        line.removeprefix("enable --now ")
        for line in calls
        if line.startswith("enable --now ")
    )
    assert installed_timers == expected_timers
    opt_in_timers = {
        "hs-data-api-docker-refresh-hsguru-streamers-decks.timer",
        "hs-data-api-docker-refresh-hsguru-streamers-helix.timer",
    }
    assert opt_in_timers <= set(installed_timers)
    assert enabled_timers == sorted(set(expected_timers) - opt_in_timers)
    assert calls[0] == "daemon-reload"
    assert (staged_systemd / "hs-data-api-docker.service").is_file()
    rebuild_service = (
        staged_systemd / "hs-data-api-docker-rebuild-hsreplay-index.service"
    )
    assert rebuild_service.is_file()
    assert "rebuild-hsreplay-index" in rebuild_service.read_text(encoding="utf-8")
    assert "/custom/hs-api/docker-compose.yml" in (
        staged_systemd / "hs-data-api-docker-refresh-bg-hero-details.service"
    ).read_text(encoding="utf-8")
    exporter_service = staged_systemd / "hs-data-api-docker-export-timer-state.service"
    assert exporter_service.is_file()
    exporter_text = exporter_service.read_text(encoding="utf-8")
    assert "WorkingDirectory=/custom/hs-api" in exporter_text
    assert "ReadWritePaths=/custom/hs-api/data" in exporter_text
    assert "python3 -m app.systemd_timer_export" in exporter_text
    vicious_service = (
        staged_systemd / "hs-data-api-docker-refresh-vicious-syndicate.service"
    )
    assert vicious_service.is_file()
    assert "vicious_syndicate_live_beta" in vicious_service.read_text(encoding="utf-8")
    assert "vicious_syndicate_radars" in vicious_service.read_text(encoding="utf-8")

    freshness_service = staged_systemd / "hs-data-api-docker-freshness-check.service"
    freshness_text = freshness_service.read_text(encoding="utf-8")
    assert (
        "freshness-check --since-hours 48 --alert --exit-mode execution"
        in freshness_text
    )
    assert "SuccessExitStatus=10" in freshness_text

    scheduled_refresh_services = [
        path
        for path in staged_systemd.glob("hs-data-api-docker-*.service")
        if "python -m app.cli refresh " in path.read_text(encoding="utf-8")
        and "--scheduled" in path.read_text(encoding="utf-8")
    ]
    assert scheduled_refresh_services
    for service in scheduled_refresh_services:
        assert "SuccessExitStatus=10" in service.read_text(encoding="utf-8")

    streamer_service = staged_systemd / "hs-data-api-docker-firecrawl-streamer.service"
    assert "SuccessExitStatus=10" in streamer_service.read_text(encoding="utf-8")

    for service_name in (
        "hs-data-api-docker-refresh-hsguru-meta-matrix.service",
        "hs-data-api-docker-refresh-hsguru-archetype-analysis.service",
        "hs-data-api-docker-refresh-hsguru-deck-catalog.service",
    ):
        service_text = (staged_systemd / service_name).read_text(encoding="utf-8")
        assert "SuccessExitStatus=10" in service_text

    archetype_service = (
        staged_systemd / "hs-data-api-docker-refresh-hsguru-archetype-analysis.service"
    )
    assert (
        "refresh-hsguru-archetype-analysis --scheduled"
        in archetype_service.read_text(encoding="utf-8")
    )
    assert "TimeoutStartSec=2h" in archetype_service.read_text(encoding="utf-8")

    recovery_service = (
        staged_systemd / "hs-data-api-docker-recover-hsguru-archetype-analysis.service"
    )
    recovery_text = recovery_service.read_text(encoding="utf-8")
    assert "--scheduled --recover-checkpoint --concurrency 2" in recovery_text
    assert "SuccessExitStatus=10" in recovery_text
    assert "Restart=" not in recovery_text

    recovery_timer = (
        staged_systemd / "hs-data-api-docker-recover-hsguru-archetype-analysis.timer"
    )
    recovery_timer_text = recovery_timer.read_text(encoding="utf-8")
    assert "RandomizedDelaySec=5min" in recovery_timer_text
    assert "Persistent=false" in recovery_timer_text


def test_legacy_refresh_units_rely_on_route_aware_internal_preflight() -> None:
    for service_name in (
        "hs-data-api-refresh.service",
        "hs-data-api-refresh-protected.service",
        "hs-data-api-refresh-api.service",
    ):
        service_text = (ROOT / "systemd" / service_name).read_text(encoding="utf-8")
        assert "app.cli preflight --strict" not in service_text
        assert "ensure-flaresolverr.sh" not in service_text


def test_api_refresh_units_use_one_aggregating_command() -> None:
    for service_name in (
        "hs-data-api-refresh-api.service",
        "hs-data-api-docker-refresh-api.service",
    ):
        service_text = (ROOT / "systemd" / service_name).read_text(encoding="utf-8")
        exec_start_lines = [
            line for line in service_text.splitlines() if line.startswith("ExecStart=")
        ]

        assert len(exec_start_lines) == 1
        assert "python -m app.cli refresh-api-tiers" in exec_start_lines[0]
        assert "--tier light_api" not in service_text
        assert "--tier medium_api" not in service_text
        assert "SuccessExitStatus=10" in service_text


def test_primary_docker_refreshes_use_durable_schedule_occurrences() -> None:
    from app.schedule_ledger import tracked_schedule_specs

    for spec in tracked_schedule_specs():
        service_name = spec.systemd_unit.removesuffix(".timer") + ".service"
        service = (ROOT / "systemd" / service_name).read_text(encoding="utf-8")
        assert f"--schedule-id {spec.id}" in service


def test_schedule_ledger_reconciler_materializes_48_hours_every_five_minutes() -> None:
    service = (
        ROOT / "systemd" / "hs-data-api-docker-reconcile-schedule-ledger.service"
    ).read_text(encoding="utf-8")
    timer = (
        ROOT / "systemd" / "hs-data-api-docker-reconcile-schedule-ledger.timer"
    ).read_text(encoding="utf-8")

    assert "reconcile-schedule-ledger --horizon-hours 48" in service
    assert "OnCalendar=*-*-* *:00/5:00 UTC" in timer
    assert "AccuracySec=30s" in timer
    assert "Persistent=true" in timer


def test_convergence_planner_is_shadow_only_and_runs_after_ledger() -> None:
    service = (
        ROOT / "systemd" / "hs-data-api-docker-plan-convergence.service"
    ).read_text(encoding="utf-8")
    timer = (
        ROOT / "systemd" / "hs-data-api-docker-plan-convergence.timer"
    ).read_text(encoding="utf-8")

    assert "python -m app.convergence_planner --mode shadow" in service
    assert "--mode active" not in service
    assert "hs-data-api-docker-reconcile-schedule-ledger.service" in service
    assert "OnCalendar=*-*-* *:02/5:00 UTC" in timer
    assert "Persistent=true" in timer


def test_convergence_worker_is_installed_but_remains_off_by_default() -> None:
    service = (
        ROOT / "systemd" / "hs-data-api-docker-run-convergence.service"
    ).read_text(encoding="utf-8")
    timer = (
        ROOT / "systemd" / "hs-data-api-docker-run-convergence.timer"
    ).read_text(encoding="utf-8")

    assert "python -m app.convergence_worker" in service
    assert "--mode active" not in service
    assert "hs-data-api-docker-plan-convergence.service" in service
    assert "TimeoutStartSec=25min" in service
    assert "OnCalendar=*-*-* *:*:20 UTC" in timer
    assert "Persistent=true" in timer


def test_server_readiness_requires_safe_active_convergence_configuration() -> None:
    readiness = (ROOT / "scripts" / "server-readiness.sh").read_text(
        encoding="utf-8"
    )

    assert '"${HS_CONVERGENCE_WORKER_MODE:-off}" == "active"' in readiness
    assert '"${#orchestrator_key}" -ge 32' in readiness
    assert '"${orchestrator_key}" != "${HS_API_KEY}"' in readiness
    assert "HS_CONVERGENCE_API_BASE_URL" in readiness


def test_convergence_configuration_script_never_prints_or_removes_secret() -> None:
    script = (ROOT / "scripts" / "configure-convergence-worker.sh").read_text(
        encoding="utf-8"
    )

    assert "openssl rand -hex 32" in script
    assert "chmod 0600" in script
    assert "HS_CONVERGENCE_WORKER_MODE" in script
    assert "upsert HS_ORCHESTRATOR_API_KEY" in script
    assert "echo \"${orchestrator_key_value}" not in script
    assert "HS_ORCHESTRATOR_API_KEY=" not in script


def test_docker_bg_hero_details_accepts_degraded_exit_code() -> None:
    service_text = (
        ROOT / "systemd" / "hs-data-api-docker-refresh-bg-hero-details.service"
    ).read_text(encoding="utf-8")

    assert "refresh-bg-hero-details --scheduled" in service_text
    assert "SuccessExitStatus=10" in service_text


def test_docker_partial_safe_pipelines_accept_degraded_exit_code() -> None:
    for service_name, command in (
        (
            "hs-data-api-docker-refresh-hsreplay-archetypes.service",
            "refresh-hsreplay-archetypes --scheduled",
        ),
        (
            "hs-data-api-docker-refresh-fun-decks-standard.service",
            "refresh-fun-decks --scheduled --format standard",
        ),
    ):
        service_text = (ROOT / "systemd" / service_name).read_text(encoding="utf-8")

        assert command in service_text
        assert "SuccessExitStatus=10" in service_text


def test_scrape_do_map_and_daily_audit_schedules_are_canonical() -> None:
    systemd_dir = ROOT / "systemd"
    map_service = (
        systemd_dir / "hs-data-api-docker-firecrawl-hsreplay-map.service"
    ).read_text(encoding="utf-8")
    assert "python -m app.cli scrape-do-map-hsreplay" in map_service
    assert "TimeoutStartSec=35min" in map_service

    archetype_service = (
        systemd_dir / "hs-data-api-docker-refresh-hsreplay-archetypes.service"
    ).read_text(encoding="utf-8")
    assert "After=" in archetype_service
    assert "hs-data-api-docker-firecrawl-hsreplay-map.service" in archetype_service

    streamer_timer = (
        systemd_dir / "hs-data-api-docker-firecrawl-streamer.timer"
    ).read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* 00/3:15:00 Europe/Warsaw" in streamer_timer

    analysis_timer = (
        systemd_dir / "hs-data-api-docker-refresh-hsguru-archetype-analysis.timer"
    ).read_text(encoding="utf-8")
    assert "OnCalendar=*-*-1/2 03:20:00 Europe/Warsaw" in analysis_timer

    patch_service = (
        systemd_dir / "hs-data-api-docker-refresh-patches.service"
    ).read_text(encoding="utf-8")
    assert "SuccessExitStatus=10" in patch_service
    assert "TimeoutStartSec=35min" in patch_service

    deck_catalog_timer = (
        systemd_dir / "hs-data-api-docker-refresh-hsguru-deck-catalog.timer"
    ).read_text(encoding="utf-8")
    assert deck_catalog_timer.count("OnCalendar=") == 1
    assert "OnCalendar=*-*-* 00:40:00 Europe/Warsaw" in deck_catalog_timer

    deck_catalog_service = (
        systemd_dir / "hs-data-api-docker-refresh-hsguru-deck-catalog.service"
    ).read_text(encoding="utf-8")
    assert (
        "hs-data-api-docker-refresh-hsguru-meta-matrix.service" in deck_catalog_service
    )
    # Current and Bans windows, each re-read daily, through the local solver.
    assert "TimeoutStartSec=4h" in deck_catalog_service

    patch_timer = (systemd_dir / "hs-data-api-docker-refresh-patches.timer").read_text(
        encoding="utf-8"
    )
    audit_timer = (
        systemd_dir / "hs-data-api-docker-game-change-audit.timer"
    ).read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* 10:20:00 Europe/Warsaw" in patch_timer
    assert "OnCalendar=*-*-* 11:15:00 Europe/Warsaw" in audit_timer


def test_docker_systemd_installer_keeps_deliberately_disabled_timers(
    tmp_path: Path,
) -> None:
    staged_systemd = tmp_path / "systemd"
    staged_systemd.mkdir()
    disabled = "hs-data-api-docker-refresh-patches.timer"
    (staged_systemd / disabled).write_text("[Timer]\n", encoding="utf-8")
    (staged_systemd / disabled).chmod(0o600)
    calls_file = tmp_path / "systemctl-calls"
    fake_systemctl = tmp_path / "systemctl"
    fake_systemctl.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' "$*" >> "$SYSTEMCTL_CALLS_FILE"\n'
        f'if [[ "$1" == is-enabled && "$2" == {disabled} ]]; then\n'
        "  echo disabled; exit 1\n"
        "fi\n",
        encoding="utf-8",
    )
    fake_systemctl.chmod(0o755)
    env = {
        **os.environ,
        "SYSTEMD_DIR": str(staged_systemd),
        "SYSTEMCTL_BIN": str(fake_systemctl),
        "SYSTEMCTL_CALLS_FILE": str(calls_file),
    }

    result = subprocess.run(
        ["bash", str(ROOT / "scripts/install-docker-systemd.sh")],
        check=True,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    calls = calls_file.read_text(encoding="utf-8").splitlines()
    assert f"enable --now {disabled}" not in calls
    assert f"Keeping {disabled} disabled" in result.stdout
    # The unit file itself is still refreshed, and new timers are enabled.
    assert (staged_systemd / disabled).read_text(encoding="utf-8") == (
        ROOT / "systemd" / disabled
    ).read_text(encoding="utf-8")
    assert "enable --now hs-data-api-docker-freshness-check.timer" in calls
    assert oct((staged_systemd / disabled).stat().st_mode & 0o777) == "0o644"


def test_job_units_remove_their_container_on_stop_and_timeout(tmp_path: Path) -> None:
    """`systemctl stop` killed only the compose CLI; the job container ran on.

    Regression (2026-10-25): orphaned deck-catalog and mulligan containers of
    old revisions kept running for over an hour, overwrote a new dataset and
    held a resource lock.
    """

    staged_systemd = tmp_path / "systemd"
    fake_systemctl = tmp_path / "systemctl"
    fake_systemctl.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    fake_systemctl.chmod(0o755)
    subprocess.run(
        ["bash", str(ROOT / "scripts/install-docker-systemd.sh")],
        check=True,
        cwd=ROOT,
        env={
            **os.environ,
            "INSTALL_DIR": "/custom/hs-api",
            "SYSTEMD_DIR": str(staged_systemd),
            "SYSTEMCTL_BIN": str(fake_systemctl),
        },
        capture_output=True,
        text=True,
    )

    job_units = [
        path
        for path in sorted(staged_systemd.glob("hs-data-api-docker-*.service"))
        if " compose " in path.read_text(encoding="utf-8")
        and " run " in path.read_text(encoding="utf-8")
    ]
    assert len(job_units) >= 30
    for unit in job_units:
        lines = unit.read_text(encoding="utf-8").splitlines()
        exec_start = [line for line in lines if line.startswith("ExecStart=")]
        assert len(exec_start) == 1, unit.name
        assert " run --rm " in exec_start[0], unit.name
        assert " --name %N api " in exec_start[0], unit.name
        assert "ExecStartPre=-/usr/bin/docker rm -f %N" in lines, unit.name
        stop_post = [line for line in lines if line.startswith("ExecStopPost=")]
        # Graceful stop first, then removal; both before any cache-bust hook.
        assert stop_post[:2] == [
            "ExecStopPost=-/usr/bin/docker stop --time 20 %N",
            "ExecStopPost=-/usr/bin/docker rm -f %N",
        ], unit.name
        timeout_stop = [line for line in lines if line.startswith("TimeoutStopSec=")]
        assert timeout_stop in ([], ["TimeoutStopSec=30s"], ["TimeoutStopSec=1min"]), (
            unit.name
        )


FREQUENT_JOB_UNITS = {
    "hs-data-api-docker-run-convergence": ("24m", "25min"),
    "hs-data-api-docker-plan-convergence": ("4m", "5min"),
    "hs-data-api-docker-reconcile-schedule-ledger": ("4m", "5min"),
    "hs-data-api-docker-refresh-hsguru-streamers": ("34m", "35min"),
    "hs-data-api-docker-refresh-hsguru-streamers-helix": ("100s", "3min"),
}


def test_frequent_jobs_run_inside_the_api_container_without_new_networks() -> None:
    """A `docker run` per job created and removed veth interfaces in three
    networks every minute; headless Chrome on the host reported each change as
    net::ERR_NETWORK_CHANGED and dropped page loads (#163). Jobs that run every
    five minutes or more often execute in the running API container instead,
    bounded there and terminated there when the unit stops."""

    frequent_timers = sorted(
        path.name.removesuffix(".timer")
        for path in (ROOT / "systemd").glob("hs-data-api-docker-*.timer")
        if re.search(r"OnCalendar=\S+ \*:(\*|\d\d/[1-5]):", path.read_text(encoding="utf-8"))
    )
    assert frequent_timers == sorted(FREQUENT_JOB_UNITS)

    for name, (limit, unit_limit) in FREQUENT_JOB_UNITS.items():
        lines = (ROOT / "systemd" / f"{name}.service").read_text(encoding="utf-8").splitlines()
        exec_start = [line for line in lines if line.startswith("ExecStart=")]
        assert len(exec_start) == 1, name
        assert exec_start[0].startswith(
            f"ExecStart=/usr/bin/docker exec hs-data-api timeout --kill-after=30s {limit} python -m app."
        ), name
        job = exec_start[0].removeprefix("ExecStart=/usr/bin/docker exec hs-data-api ")
        # The same job, found by the start of its command line (the schedule
        # id stays out of it: ledger parity reads the first --schedule-id).
        for directive in ("ExecStartPre", "ExecStopPost"):
            terminate = [line for line in lines if line.startswith(
                f'{directive}=-/usr/bin/docker exec hs-data-api pkill -TERM -f "^timeout --kill-after=30s {limit} python -m app.')]
            assert len(terminate) == 1, (name, directive)
            assert job.startswith(terminate[0].split('"^', 1)[1].removesuffix('"')), (name, directive)
        commands = [line for line in lines if line.startswith("Exec")]
        assert not any(" compose " in line or "docker run" in line for line in commands), name
        timeouts = [line for line in lines if line.startswith("TimeoutStartSec=")]
        assert timeouts == [f"TimeoutStartSec={unit_limit}"], name
