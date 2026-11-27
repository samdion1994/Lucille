"""The toolchain container reaps what it kills (issue #519): with `sleep
infinity` as PID 1, every process `timeout -k` killed, and anything a
binary left behind, stayed a zombie holding one of the --pids-limit slots
for the container's life. Docker's init (`docker run --init`) reaps them."""

from __future__ import annotations

import subprocess
import time

import pytest

from lucille.mock.runtime import docker_toolchain
from lucille.mock.runtime.toolchain import selected
from tests.mock.integration._docker import requires_docker

pytestmark = [
    requires_docker,
    pytest.mark.skipif(
        selected() != "docker", reason="the Docker toolchain is not selected"
    ),
]

#: PIDs of the container's zombies, one per line.
_ZOMBIES = (
    "for f in /proc/[0-9]*/status; do "
    "grep -q '^State:.Z' \"$f\" && sed -n 's/^Pid:.//p' \"$f\"; "
    "done; true"
)

#: Ignores SIGTERM, so `timeout -k` has to SIGKILL it, and leaves an orphan.
_IGNORES_TERM = 'sleep 300 & trap "" TERM; while :; do :; done'


def _exec(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "exec", docker_toolchain.CONTAINER, *argv],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _zombies() -> list[str]:
    return _exec("sh", "-c", _ZOMBIES).stdout.split()


def test_the_container_runs_under_an_init():
    docker_toolchain.ensure_toolchain()
    init = subprocess.run(
        ["docker", "inspect", "-f", "{{.HostConfig.Init}}", docker_toolchain.CONTAINER],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert init.stdout.strip() == "true"


def test_what_timeout_kills_and_what_a_run_leaves_behind_is_reaped():
    """A process that ignores SIGTERM is killed by `timeout -k` (as
    run_binary wraps every binary), and one leaves an orphan behind."""
    docker_toolchain.ensure_toolchain()
    before = set(_zombies())
    killed = _exec("timeout", "-k", "1", "1", "sh", "-c", _IGNORES_TERM)
    assert killed.returncode == 137
    deadline = time.monotonic() + 10
    while (new := set(_zombies()) - before) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert new == set()
