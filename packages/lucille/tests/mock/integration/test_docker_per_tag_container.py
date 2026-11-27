"""Two lucille versions on one machine keep their own toolchain containers
(issue #523): with one shared name, each version's `ensure_toolchain`
removed the other's container as stale, killing its in-flight `docker
exec` calls (exit 137, nothing on stderr)."""

from __future__ import annotations

import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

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

#: The tag another version's Dockerfile or hardening flags would give.
_OTHER_TAG = "0badc0de"
#: A tag this version's next Dockerfile change could give.
_NEW_TAG = "0c0ffee0"


def _docker(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *argv], capture_output=True, text=True, timeout=120, check=False
    )


def test_another_versions_setup_leaves_this_versions_run_alone(monkeypatch):
    docker_toolchain.ensure_toolchain()
    mine = docker_toolchain.CONTAINER
    other_image = f"lucille-gnucobol:{_OTHER_TAG}"
    other = f"lucille-cobc-{_OTHER_TAG}"
    assert other != mine
    _docker("tag", docker_toolchain.IMAGE, other_image)
    victim = subprocess.Popen(
        ["docker", "exec", mine, "sh", "-c", "sleep 6; echo finished"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        time.sleep(2)
        # What the other version's `lucille mock run` does on this machine.
        monkeypatch.setattr(docker_toolchain, "IMAGE", other_image)
        monkeypatch.setattr(docker_toolchain, "CONTAINER", other)
        docker_toolchain.ensure_toolchain()
        assert mine in docker_toolchain.other_containers()
        stdout, stderr = victim.communicate(timeout=60)
    finally:
        _docker("rm", "-f", other)
        _docker("rmi", other_image)
    assert (victim.returncode, stdout.strip(), stderr) == (0, "finished", "")


def test_workers_starting_after_a_tag_change_all_get_the_new_container(
    monkeypatch,
):
    """Issue #523's second form: after a tag change every xdist worker found
    the shared container stale and removed it, and the losers failed with
    "removal of container lucille-cobc is already in progress". Under its own
    name the new container is created by one worker and adopted by the rest."""
    docker_toolchain.ensure_toolchain()
    new_image = f"lucille-gnucobol:{_NEW_TAG}"
    new = f"lucille-cobc-{_NEW_TAG}"
    _docker("tag", docker_toolchain.IMAGE, new_image)
    monkeypatch.setattr(docker_toolchain, "IMAGE", new_image)
    monkeypatch.setattr(docker_toolchain, "CONTAINER", new)
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(docker_toolchain.ensure_toolchain) for _ in range(8)]
            errors = [f.exception(timeout=300) for f in futures]
        assert errors == [None] * 8
        assert docker_toolchain.toolchain_failure() is None
    finally:
        _docker("rm", "-f", new)
        _docker("rmi", new_image)
