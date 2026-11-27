"""Integration tests — COPY members reported as copybook dependencies."""

from lucille.asm import parse_hlasm
from lucille.asm.models.dependencies import DependencyType


def _deps(src: str) -> list[tuple[str, str]]:
    result = parse_hlasm(src)
    assert result.success
    assert result.ast is not None
    return [(d.dep_type.value, d.target) for d in result.ast.get_dependencies()]


class TestCopyMembers:
    def test_copy_is_a_copybook_dependency(self):
        src = "MAIN     CSECT\n         COPY  CUSTREC\n         CALL  SUBA\n"
        assert _deps(src) == [("copybook", "CUSTREC"), ("subprogram_call", "SUBA")]

    def test_copy_dependency_fields(self):
        src = "MAIN     CSECT\n         COPY  CUSTREC\n"
        result = parse_hlasm(src)
        assert result.ast is not None
        (dep,) = result.ast.get_dependencies()
        assert dep.dep_type == DependencyType.COPYBOOK
        assert dep.command == "COPY"
        assert dep.raw_operands == "CUSTREC"
        assert dep.resolved_from is None
        assert dep.location.line == 2
        assert dep.to_dict()["dep_type"] == "copybook"

    def test_lowercase_source_is_uppercased(self):
        src = "main     csect\n         copy  custrec\n"
        assert _deps(src) == [("copybook", "CUSTREC")]

    def test_inline_comment_is_not_part_of_member(self):
        src = "MAIN     CSECT\n         COPY  CUSTREC   CUSTOMER RECORD LAYOUT\n"
        assert _deps(src) == [("copybook", "CUSTREC")]

    def test_variable_member_in_macro_definition_is_skipped(self):
        src = (
            "         MACRO\n"
            "         GETREC &MEMBER\n"
            "         COPY  &MEMBER\n"
            "         MEND\n"
            "MAIN     CSECT\n"
            "         COPY  ACCTREC\n"
        )
        assert _deps(src) == [("copybook", "ACCTREC")]

    def test_copy_without_operand_is_ignored(self):
        src = "MAIN     CSECT\n         COPY\n"
        assert _deps(src) == []

    def test_other_directives_are_not_dependencies(self):
        src = "MAIN     CSECT\n         USING *,R12\nFIELD    DC    CL8'COPY'\n"
        assert _deps(src) == []
