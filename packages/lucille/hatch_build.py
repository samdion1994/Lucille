"""Copy the repository's ``ai/`` skills and plugin hooks into the build.

``ai/skills/`` and ``ai/plugins/cobol-testing/hooks/`` at the repository root
are the only copies in git. ``lucille mock skills install`` and ``lucille mock
skills plugin`` read them from the package, so a wheel or sdist built from a
checkout carries them at ``lucille/_data/skills`` and
``lucille/_data/plugin_hooks``. An editable install leaves them where they
are: ``lucille.mock.project.skills`` falls back to the repository copy. A wheel
built from an sdist finds them already in place under ``src/``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

#: Repository path (from the repo root) -> path inside the package.
AI_FILES = {
    "ai/skills": "lucille/_data/skills",
    "ai/plugins/cobol-testing/hooks": "lucille/_data/plugin_hooks",
}


class AiFilesBuildHook(BuildHookInterface):  # type: ignore[type-arg]
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if version == "editable":
            return
        repo = Path(self.root).resolve().parent.parent
        prefix = "src/" if self.target_name == "sdist" else ""
        self._bake_fingerprint(build_data, prefix)
        for source, target in AI_FILES.items():
            path = repo / source
            if path.is_dir():
                build_data["force_include"][str(path)] = prefix + target

    def _bake_fingerprint(self, build_data: dict[str, Any], prefix: str) -> None:
        """Write ``lucille/_build_info.py`` with the source tree's content
        fingerprint, which the on-disk caches key on (#61). A wheel built
        from an sdist keeps the sdist's file; in a checkout a leftover file
        (a killed binary build) is ignored and the tree hashed afresh."""
        import importlib.util
        import tempfile

        src = Path(self.root) / "src" / "lucille"
        from_sdist = (Path(self.root) / "PKG-INFO").is_file()
        if from_sdist and (src / "_build_info.py").is_file():
            return
        spec = importlib.util.spec_from_file_location(
            "lucille_build_fingerprint", src / "core" / "build_fingerprint.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        text = module.build_info_source("build-" + module.content_fingerprint(src))
        out = Path(tempfile.mkdtemp(prefix="lucille-build-info-")) / "_build_info.py"
        out.write_text(text, encoding="utf-8")
        build_data["force_include"][str(out)] = prefix + "lucille/_build_info.py"
