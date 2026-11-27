"""lucille.core.output: emit / render, and the SARIF writer."""

import json
from pathlib import Path

import pytest

from lucille import __version__
from lucille.core.output import Format, emit, render
from lucille.core.output.sarif import (
    SARIF_VERSION,
    SarifNotification,
    SarifResult,
    SarifRule,
    sarif_log,
)


class TestRender:
    def test_json_indent_and_one_line(self) -> None:
        assert render({"a": [1]}) == '{\n  "a": [\n    1\n  ]\n}\n'
        assert render({"a": [1]}, "json", indent=0) == '{"a": [1]}\n'
        assert render([], Format.SARIF) == "[]\n"

    def test_text(self) -> None:
        assert render("done", Format.TEXT) == "done\n"
        assert render("done\n", "text") == "done\n"
        with pytest.raises(TypeError, match="needs a str"):
            render({"a": 1}, Format.TEXT)

    def test_unknown_format(self) -> None:
        with pytest.raises(ValueError):
            render({}, "xml")


class TestEmit:
    def test_stdout(self, capsys: pytest.CaptureFixture[str]) -> None:
        emit({"ok": True}, indent=0)
        assert capsys.readouterr().out == '{"ok": true}\n'

    def test_file_with_new_parents(self, tmp_path: Path, capsys) -> None:
        target = tmp_path / "out" / "deep" / "r.json"
        emit({"é": 1}, "json", target)
        assert json.loads(target.read_text(encoding="utf-8")) == {"é": 1}
        assert capsys.readouterr().out == ""


class TestSarif:
    def test_results_rules_and_locations(self, tmp_path: Path) -> None:
        inside = tmp_path / "src" / "A.cbl"
        outside = tmp_path.parent / "elsewhere" / "B.cbl"
        log = sarif_log(
            [
                SarifResult("r1", "error", "bad", str(inside), 3, 7, {"kind": "x"}),
                SarifResult("r2", "info", "fyi", str(outside), 1),
                SarifResult("r1", "warning", "again"),
                SarifResult("r3", "INFO", "odd", str(inside)),
            ],
            [
                SarifNotification("caveat", file=str(inside)),
                SarifNotification("n", level="info"),
            ],
            tool_name="lucille test",
            rule_descriptions={"r1": "Rule one"},
            base=tmp_path,
        )
        assert log["version"] == SARIF_VERSION
        (run,) = log["runs"]
        driver = run["tool"]["driver"]
        assert driver["name"] == "lucille test"
        assert driver["version"] == __version__
        assert driver["rules"] == [
            {"id": "r1", "shortDescription": {"text": "Rule one"}},
            {"id": "r2", "shortDescription": {"text": "r2"}},
            {"id": "r3", "shortDescription": {"text": "r3"}},
        ]
        first, second, third, fourth = run["results"]
        assert first["ruleIndex"] == 0 and first["level"] == "error"
        loc = first["locations"][0]["physicalLocation"]
        assert loc["artifactLocation"] == {
            "uri": "src/A.cbl",
            "uriBaseId": "%SRCROOT%",
        }
        assert loc["region"] == {"startLine": 3, "startColumn": 7}
        assert first["properties"] == {"kind": "x"}
        uri = second["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        assert second["level"] == "note" and uri.startswith("file:")
        assert "locations" not in third and third["ruleIndex"] == 0
        assert fourth["level"] == "note" and "locations" not in fourth
        notes = run["invocations"][0]["toolExecutionNotifications"]
        assert notes[0]["locations"][0]["physicalLocation"]["artifactLocation"][
            "uri"
        ] == ("src/A.cbl")
        assert notes[0]["level"] == "note"
        assert "locations" not in notes[1] and notes[1]["level"] == "note"
        assert run["originalUriBaseIds"]["%SRCROOT%"]["uri"].endswith("/")

    def test_unknown_severity_raises(self) -> None:
        with pytest.raises(ValueError, match="SARIF result severity.*'fatal'"):
            sarif_log([SarifResult("r", "fatal", "odd")], tool_name="t")

    @pytest.mark.parametrize(
        ("level", "expected"),
        [("error", "error"), ("Warning", "warning"), ("none", "none")],
    )
    def test_notification_levels(self, level: str, expected: str) -> None:
        log = sarif_log([], [SarifNotification("n", level=level)], tool_name="t")
        (note,) = log["runs"][0]["invocations"][0]["toolExecutionNotifications"]
        assert note["level"] == expected

    def test_unknown_notification_level_raises(self) -> None:
        with pytest.raises(ValueError, match="SARIF notification level"):
            sarif_log([], [SarifNotification("n", level="loud")], tool_name="t")

    def test_symlinked_base_still_gives_relative_uris(self, tmp_path: Path) -> None:
        real = tmp_path / "real"
        (real / "src").mkdir(parents=True)
        link = tmp_path / "link"
        try:
            link.symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks not permitted here")
        for base, file in ((link, real), (real, link)):
            log = sarif_log(
                [SarifResult("r", "error", "m", str(file / "src" / "A.cbl"), 1)],
                tool_name="t",
                base=base,
            )
            result = log["runs"][0]["results"][0]
            artifact = result["locations"][0]["physicalLocation"]["artifactLocation"]
            assert artifact == {"uri": "src/A.cbl", "uriBaseId": "%SRCROOT%"}

    def test_filesystem_root_base_has_one_slash(self) -> None:
        root = Path(Path.cwd().anchor)
        log = sarif_log([], tool_name="t", base=root)
        uri = log["runs"][0]["originalUriBaseIds"]["%SRCROOT%"]["uri"]
        # "file:///" on POSIX; appending a "/" blindly gave "file:////".
        assert uri == root.as_uri() and uri.endswith("/")

    def test_relative_paths_against_the_working_directory(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        log = sarif_log([SarifResult("r", "warning", "m", "a/B.cbl", 2)], tool_name="t")
        result = log["runs"][0]["results"][0]
        artifact = result["locations"][0]["physicalLocation"]["artifactLocation"]
        assert artifact == {"uri": "a/B.cbl", "uriBaseId": "%SRCROOT%"}

    def test_relative_uri_is_percent_encoded(self, tmp_path: Path, monkeypatch) -> None:
        # #76: "#", "%" and spaces must not reach the URI raw.
        import urllib.parse

        monkeypatch.chdir(tmp_path)
        name = "my dir/A#1 %20.cbl"
        log = sarif_log([SarifResult("r", "error", "m", name, 1)], tool_name="t")
        result = log["runs"][0]["results"][0]
        artifact = result["locations"][0]["physicalLocation"]["artifactLocation"]
        assert artifact == {
            "uri": "my%20dir/A%231%20%2520.cbl",
            "uriBaseId": "%SRCROOT%",
        }
        assert urllib.parse.unquote(artifact["uri"]) == name

    def test_file_locations_point_at_the_whole_file(self, tmp_path: Path) -> None:
        inside = tmp_path / "A.jcl"
        results = [
            SarifResult("r", "error", "no line", str(inside)),
            SarifResult("r", "error", "nowhere"),
        ]
        log = sarif_log(results, tool_name="t", base=tmp_path, file_locations=True)
        whole, nowhere = log["runs"][0]["results"]
        assert whole["locations"] == [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": "A.jcl", "uriBaseId": "%SRCROOT%"}
                }
            }
        ]
        assert "locations" not in nowhere
        default = sarif_log(results, tool_name="t", base=tmp_path)
        assert all("locations" not in r for r in default["runs"][0]["results"])

    def test_rich_rule_descriptions(self) -> None:
        log = sarif_log(
            [SarifResult(rule, "warning", "m") for rule in ("a", "b", "c", "d")],
            tool_name="t",
            rule_descriptions={
                "a": SarifRule("Short", name="A-NAME", full_description="Long"),
                "b": SarifRule("Only short"),
                "c": "Plain",
            },
        )
        assert log["runs"][0]["tool"]["driver"]["rules"] == [
            {
                "id": "a",
                "name": "A-NAME",
                "shortDescription": {"text": "Short"},
                "fullDescription": {"text": "Long"},
            },
            {"id": "b", "shortDescription": {"text": "Only short"}},
            {"id": "c", "shortDescription": {"text": "Plain"}},
            {"id": "d", "shortDescription": {"text": "d"}},
        ]
