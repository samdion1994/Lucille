"""Integration tests for resolving call targets supplied via a variable.

Covers the case where the called program name is not written as a literal but
held in a storage field (``DC`` constant) reached via the ``EPLOC=`` operand
of a dynamic-load macro. A bare symbol on ``CALL`` is an entry name
(``V(symbol)``), so it is reported as written even when a ``DC`` field of the
same name exists.
"""

import pytest

from lucille.asm import parse_hlasm
from lucille.asm.models.dependencies import DependencyType

# CALL whose entry name happens to match a DC character constant's label.
VARIABLE_CALL_HLASM = """\
DYNCALL  CSECT
         USING *,R12
         CALL  PGMNAME,(PARMLIST),VL
         BR    R14
PGMNAME  DC    CL8'TARGETPG'
PARMLIST DS    0F
         END   DYNCALL
"""

# LINK/LOAD via EPLOC= (field) and EP= (literal entry name).
DYNAMIC_LOAD_HLASM = """\
LNKTEST  CSECT
         LINK  EPLOC=MODNAME
         LOAD  EP=STATMOD
         BR    R14
MODNAME  DC    CL8'DYNMOD01'
         END   LNKTEST
"""

# Register-supplied target — cannot be resolved to a program name.
REGISTER_CALL_HLASM = """\
REGCALL  CSECT
         L     R15,=V(WHATEVER)
         CALL  (15)
         BR    R14
         END   REGCALL
"""


@pytest.mark.integration
class TestVariableResolution:
    def test_call_symbol_is_the_entry_name_not_the_dc_value(self):
        # CALL PGMNAME assembles L 15,=V(PGMNAME): control goes to the external
        # symbol PGMNAME, whatever a same-named DC field holds.
        result = parse_hlasm(VARIABLE_CALL_HLASM, filename="DYNCALL.ASM")
        assert result.success
        deps = result.ast.get_dependencies()
        sub_deps = [d for d in deps if d.dep_type == DependencyType.SUBPROGRAM_CALL]
        assert len(sub_deps) == 1
        assert sub_deps[0].target == "PGMNAME"
        assert sub_deps[0].resolved_from is None

    def test_resolution_surfaces_in_to_dict(self):
        result = parse_hlasm(DYNAMIC_LOAD_HLASM)
        dep = result.ast.get_dependencies()[0]
        d = dep.to_dict()
        assert d["target"] == "DYNMOD01"
        assert d["resolved_from"] == "MODNAME"

    def test_eploc_field_resolves_and_ep_literal_kept(self):
        result = parse_hlasm(DYNAMIC_LOAD_HLASM, filename="LNKTEST.ASM")
        assert result.success
        deps = result.ast.get_dependencies()
        targets = {d.target: d for d in deps}

        # EPLOC=MODNAME -> field -> resolved program name
        assert "DYNMOD01" in targets
        assert targets["DYNMOD01"].resolved_from == "MODNAME"
        assert targets["DYNMOD01"].command == "LINK"

        # EP=STATMOD -> literal entry name, kept as-is (no resolution)
        assert "STATMOD" in targets
        assert targets["STATMOD"].resolved_from is None
        assert targets["STATMOD"].command == "LOAD"

    def test_register_call_is_not_emitted(self):
        result = parse_hlasm(REGISTER_CALL_HLASM, filename="REGCALL.ASM")
        assert result.success
        deps = result.ast.get_dependencies()
        # A register-based CALL (15) has no extractable module name.
        assert all(d.command != "CALL" for d in deps)

    def test_ep_literal_not_resolved_through_like_named_field(self):
        # EP= is a literal entry point: even if a DC field shares its name it
        # must stay as the literal, not resolve to the field's value.
        source = """\
EPCLASH  CSECT
         LOAD  EP=STATMOD
         BR    R14
STATMOD  DC    CL8'WRONGPGM'
         END   EPCLASH
"""
        result = parse_hlasm(source)
        deps = {d.target: d for d in result.ast.get_dependencies()}
        assert "STATMOD" in deps
        assert "WRONGPGM" not in deps
        assert deps["STATMOD"].resolved_from is None

    def test_resolved_from_is_uppercased(self):
        # Lowercase operand casing must not leak into resolved_from, which
        # should match the always-uppercased target convention.
        source = """\
LCASE    CSECT
         LINK  EPLOC=pgmname
         BR    R14
pgmname  DC    CL8'targetpg'
         END   LCASE
"""
        result = parse_hlasm(source)
        dep = result.ast.get_dependencies()[0]
        assert dep.target == "TARGETPG"
        assert dep.resolved_from == "PGMNAME"

    def test_literal_call_still_has_no_resolved_from(self):
        source = """\
LITCALL  CSECT
         CALL  SUBPGM1
         CALL  'OTHERPG'
         END   LITCALL
"""
        result = parse_hlasm(source)
        deps = {d.target: d for d in result.ast.get_dependencies()}
        assert deps["SUBPGM1"].resolved_from is None
        assert deps["OTHERPG"].resolved_from is None

    def test_unlabelled_dc_is_not_a_symbol(self):
        source = """\
NOLABEL  CSECT
         CALL  PGMNAME
         DC    CL8'TARGETPG'
         END   NOLABEL
"""
        result = parse_hlasm(source)
        dep = result.ast.get_dependencies()[0]
        assert dep.target == "PGMNAME"
        assert dep.resolved_from is None
