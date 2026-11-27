"""lucille.pl1 uses the lucille.core symbols, and keeps its old import paths."""

import json

from lucille.core.location import SourceLocation as CoreSourceLocation
from lucille.core.recovery import ErrorRecoveryMode as CoreErrorRecoveryMode
from lucille.pl1 import ErrorRecoveryMode
from lucille.pl1.cli import main
from lucille.pl1.lexer import SourceLocation as LexerSourceLocation
from lucille.pl1.lexer import Token, TokenType
from lucille.pl1.models import SourceLocation as ModelsSourceLocation
from lucille.pl1.models.ast_base import SourceLocation
from lucille.pl1.plugins.options import ErrorRecoveryMode as PluginsErrorRecoveryMode

PROGRAM = "P: PROC OPTIONS(MAIN);\n  CALL {name};\nEND P;\n"


class TestReExports:
    def test_source_location_is_the_core_class(self):
        assert SourceLocation is CoreSourceLocation
        assert ModelsSourceLocation is CoreSourceLocation
        assert LexerSourceLocation is CoreSourceLocation

    def test_token_location_is_a_core_location(self):
        token = Token(TokenType.IDENTIFIER, "ABC", 0, 3, 5)
        assert token.location == CoreSourceLocation(3, 5, 3)
        assert str(token.location) == "Line 3, Column 5 (length 3)"

    def test_error_recovery_mode_is_the_core_enum(self):
        assert ErrorRecoveryMode is CoreErrorRecoveryMode
        assert PluginsErrorRecoveryMode is CoreErrorRecoveryMode


def _tree(root, files):
    for relative, name in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(PROGRAM.format(name=name), encoding="utf-8")


class TestBatchDiscovery:
    def test_hidden_files_and_directories_skipped(self, tmp_path, capsys):
        _tree(
            tmp_path,
            {
                "a.pli": "A",
                ".hidden.pli": "H1",
                ".git/x.pli": "H2",
                "sub/.cache/y.pli": "H3",
                "sub/b.PL1": "B",
            },
        )
        assert main(["batch", str(tmp_path)]) == 0
        data = json.loads(capsys.readouterr().out)
        assert [p["file_name"] for p in data] == ["a.pli", "sub/b.PL1"]

    def test_sorted_by_posix_path(self, tmp_path, capsys):
        _tree(tmp_path, {"b.pli": "B", "A/z.pli": "Z", "a.pli": "A"})
        assert main(["batch", str(tmp_path)]) == 0
        data = json.loads(capsys.readouterr().out)
        assert [p["file_name"] for p in data] == ["A/z.pli", "a.pli", "b.pli"]

    def test_default_extensions_unchanged(self, tmp_path, capsys):
        names = ["a.pl1", "b.pli", "c.plx", "d.pl1x", "e.pls", "f.cbl", "g.txt"]
        _tree(tmp_path, dict.fromkeys(names, "X"))
        assert main(["batch", str(tmp_path)]) == 0
        data = json.loads(capsys.readouterr().out)
        assert [p["file_name"] for p in data] == names[:5]


class TestEmit:
    def test_batch_output_file_is_utf8_with_parents(self, tmp_path, capsys):
        _tree(tmp_path / "src", {"a.pli": "A"})
        out = tmp_path / "new" / "dir" / "out.json"
        assert main(["batch", str(tmp_path / "src"), "-o", str(out)]) == 0
        text = out.read_text(encoding="utf-8")
        assert text.endswith("\n")
        assert json.loads(text)[0]["program_name"] == "P"
        assert capsys.readouterr().out == ""

    def test_batch_unwritable_output(self, tmp_path, capsys):
        _tree(tmp_path / "src", {"a.pli": "A"})
        blocker = tmp_path / "file"
        blocker.write_text("x", encoding="utf-8")
        rc = main(["batch", str(tmp_path / "src"), "-o", str(blocker / "out.json")])
        assert rc == 2
        assert "cannot write" in capsys.readouterr().err

    def test_indent_zero_prints_one_line(self, tmp_path, capsys):
        _tree(tmp_path, {"a.pli": "A"})
        assert main(["--indent", "0", "deps", str(tmp_path / "a.pli")]) == 0
        out = capsys.readouterr().out
        assert out.count("\n") == 1
        assert json.loads(out)["program_name"] == "P"
