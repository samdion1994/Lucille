"""Unit tests mock the Docker backend, so every unit test selects it
explicitly (native is the default, `runtime/toolchain.py`) and clears any
GnuCOBOL home from the developer's own environment (the VS Code extension
sets one); the tests of the native backend reset both themselves."""

import pytest


@pytest.fixture(autouse=True)
def _docker_backend_by_default(monkeypatch):
    monkeypatch.delenv("LUCILLE_MOCK_GNUCOBOL_HOME", raising=False)
    monkeypatch.setenv("LUCILLE_MOCK_TOOLCHAIN", "docker")


@pytest.fixture(autouse=True)
def _private_copybook_alias_staging(monkeypatch, tmp_path_factory):
    """Copybook aliases stage into the system temp folder by default
    (project/copybook_aliases.py); keep each test's staging out of it."""
    from lucille.mock.project import copybook_aliases

    monkeypatch.setattr(
        copybook_aliases,
        "STAGING_ROOT",
        tmp_path_factory.mktemp("alias-staging"),
    )
