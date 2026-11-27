"""The CI helpers: ``--shard`` (tests/conftest.py) and tools/ci_test_count.py."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests import conftest

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE_ROOT / "tools"))

import ci_test_count  # noqa: E402


class TestShard:
    def test_parse(self) -> None:
        assert conftest._parse_shard("2/3") == (2, 3)
        for bad in ("0/3", "4/3", "x/3", "3"):
            with pytest.raises(pytest.UsageError):
                conftest._parse_shard(bad)

    def test_shards_partition_the_items(self) -> None:
        class Item:
            def __init__(self, nodeid: str) -> None:
                self.nodeid = nodeid

        class Hook:
            def pytest_deselected(self, items: list[Item]) -> None:
                pass

        class Config:
            hook = Hook()

            def __init__(self, shard: str | None) -> None:
                self.shard = shard

            def getoption(self, name: str) -> str | None:
                return self.shard

        ids = [f"tests/x.py::test_{i}" for i in range(200)]
        kept: list[str] = []
        for k in (1, 2, 3):
            items = [Item(i) for i in ids]
            conftest.pytest_collection_modifyitems(Config(f"{k}/3"), items)
            assert items
            kept += [item.nodeid for item in items]
        assert sorted(kept) == sorted(ids)
        everything = [Item(i) for i in ids]
        conftest.pytest_collection_modifyitems(Config(None), everything)
        assert len(everything) == 200


class TestCiTestCount:
    @pytest.mark.parametrize(
        ("nodeid", "key"),
        [
            ("tests/a/test_b.py::test_c", "tests.a.test_b::test_c"),
            ("tests/a/test_b.py::TestK::test_c", "tests.a.test_b.TestK::test_c"),
            (
                "tests/a/test_b.py::test_host[[::1]:80-False]",
                "tests.a.test_b::test_host[[::1]:80-False]",
            ),
        ],
    )
    def test_junit_key(self, nodeid: str, key: str) -> None:
        assert ci_test_count.junit_key(nodeid) == key

    def test_reported_skips_module_level_cases(self, tmp_path: Path) -> None:
        report = tmp_path / "junit.xml"
        report.write_text(
            "<testsuites><testsuite>"
            '<testcase classname="tests.a" name="test_x"/>'
            '<testcase classname="tests.a" name="test_x"/>'
            '<testcase classname="" name="tests.skipped_module"/>'
            "</testsuite></testsuites>"
        )
        assert ci_test_count.reported([report]) == {"tests.a::test_x": 2}
