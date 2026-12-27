"""Health of the HTTP listener and of the 36 one-off Compose jobs are distinct."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "container-health.sh"
URL = "http://127.0.0.1:8000/health"


def run_check(tmp_path, argv, state="S", http_status=0):
    # The fixture has no bind to Docker, real processes or the network.
    path = tmp_path / "process"
    path.mkdir()
    if argv is not None:
        (path / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))
    if state is not None:
        (path / "status").write_text(f"Name:\tpython\nState:\t{state} (example)\n")
    output = tmp_path / "curl-invocation"
    binary = tmp_path / "curl"
    binary.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" > "$RECORDED"\nexit "$CURL_EXIT"\n'
    )
    binary.chmod(0o700)
    job = subprocess.run(
        [
            "/bin/bash",
            "-c",
            'source "$1" && check_container_health "$2" "$3"',
            "check",
            str(SCRIPT),
            str(path),
            URL,
        ],
        capture_output=True,
        text=True,
        timeout=4,
        check=False,
        env={
            "PATH": str(tmp_path),
            "RECORDED": str(output),
            "CURL_EXIT": str(http_status),
        },
    )
    assert "private-value" not in job.stdout + job.stderr
    return job.returncode, output.read_text().splitlines() if output.exists() else []


def test_production_probe_is_installed():
    container = (ROOT / "Dockerfile").read_text()
    command = container.split("HEALTHCHECK ", 1)[1].split("CMD ", 1)[1].splitlines()[0]
    assert command.startswith("[")
    assert json.loads(command) == ["/bin/bash", "/app/scripts/container-health.sh", URL]
    assert SCRIPT.is_file()


def test_only_the_deployed_job_entrypoints_are_covered(tmp_path):
    modules = set()
    for path in (ROOT / "systemd").glob("*.service"):
        for line in path.read_text().splitlines():
            if (
                line.startswith("ExecStart=")
                and "docker compose " in line
                and " run " in line
            ):
                hit = re.search(r" --name \S+ api python -m (\S+)", line)
                if hit:
                    modules.add(hit.group(1))
    assert modules == {
        "app.cli",
        "app.build_material_index",
        "app.firestone_bg_matches",
    }
    for i, mod in enumerate(sorted(modules)):
        root = tmp_path / str(i)
        root.mkdir()
        result, called = run_check(
            root, ["python", "-m", mod, "private-value"], http_status=7
        )
        assert not result and not called


@pytest.mark.parametrize("state", ["R", "S", "D", "T", "Z", "X", "t", "?", None])
def test_check_observes_process_state_not_just_an_executable_name(tmp_path, state):
    result, called = run_check(
        tmp_path,
        ["/usr/bin/python3.12", "-m", "app.cli", "private-value"],
        state=state,
        http_status=7,
    )
    assert (result == 0) == (state in ("R", "S"))
    assert not called


@pytest.mark.parametrize(
    "argv",
    [
        ["python", "-m", "app.server"],
        ["python", "-m", "app.cli.server"],
        ["python", "-m", "app.clix"],
        ["python", "-c", "app.cli"],
        ["bash", "-m", "app.cli"],
        ["python", "-m", "app.server", "app.cli"],
        ["python", "-m"],
        ["other"],
        [],
        None,
    ],
)
@pytest.mark.parametrize("health", [0, 7, 22])
def test_server_and_unknown_commands_still_require_the_exact_endpoint(
    tmp_path, argv, health
):
    result, called = run_check(tmp_path, argv, http_status=health)
    assert (result == 0) == (health == 0)
    assert called[-1] == URL
    assert "-fsS" in called and "--max-time" in called
    assert called[called.index("--max-time") + 1] == "4"
    assert called[called.index("--output") + 1] == "/dev/null"
