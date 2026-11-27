from pathlib import Path

from lucille.mock.runtime.sandbox import sandbox_dir
from lucille.mock.runtime.toolchain import active
from tests.mock.integration._docker import requires_docker

FIXTURE = Path(__file__).parent / "fixtures" / "walking_skeleton.cbl"


@requires_docker
def test_walking_skeleton_compiles_and_runs():
    toolchain = active()
    toolchain.ensure_toolchain()
    with sandbox_dir(root=toolchain.WORK_ROOT) as tmp:
        source_copy = tmp / "walking_skeleton.cbl"
        source_copy.write_text(FIXTURE.read_text(), newline="\n")

        compiled = toolchain.compile_source(source_copy)
        assert compiled.success, compiled.stderr

        executed = toolchain.run_binary(compiled.binary_path)

    assert executed.exit_code == 0
    assert "__LUCILLE__ TESTSUITE: walking skeleton" in executed.stdout
    assert "__LUCILLE__ CASE 001 START:" in executed.stdout
    assert "__LUCILLE__ CASE 001 END" in executed.stdout
    assert "__LUCILLE__ SUMMARY: RUN=1 FAILURES=0" in executed.stdout
