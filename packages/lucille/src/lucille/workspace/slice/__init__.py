"""Strangler-Fig Extraction Planner (``lu slice``).

Identifies candidate vertical slices (by business domain, CICS/IMS transaction,
or JCL batch flow), scores their extraction readiness on a 0-100 scale,
synthesizes an OpenAPI 3.1 interface contract from COBOL data layouts, and
generates a characterization test plan backed by ``lu mock``.
"""

from __future__ import annotations

from lucille.workspace.slice.cli import main
from lucille.workspace.slice.planner import (
    GROUP_BY_MODES,
    SliceError,
    build_mock_plan,
    build_openapi_spec,
    pic_to_json_schema,
    plan_slices,
    scaffold_mocks,
)

__all__ = [
    "GROUP_BY_MODES",
    "SliceError",
    "build_mock_plan",
    "build_openapi_spec",
    "main",
    "pic_to_json_schema",
    "plan_slices",
    "scaffold_mocks",
]
