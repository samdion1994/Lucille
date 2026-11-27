"""The versioned JSON shape of a pl1 AST's root (#63).

``AST_SCHEMA_VERSION`` is the ``schema_version`` the root's ``to_dict()``
carries; bump it on any change a consumer of the JSON could notice.
``AST_JSON_SCHEMA`` (draft 2020-12) pins the top level, ``node_type`` and
``location``; deeper nodes need only a ``node_type`` for now, and the schema
grows from there. ``tests/test_ast_schemas.py`` validates the test corpora
against it.
"""

from __future__ import annotations

from typing import Any

from lucille.core.location import LOCATION_JSON_SCHEMA

AST_SCHEMA_VERSION = "1"

AST_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": f"https://github.com/Landparty/lucille/schema/pl1-ast-{AST_SCHEMA_VERSION}.json",
    "title": "lucille pl1 program (PL1Program.to_dict)",
    "type": "object",
    "required": [
        "schema_version",
        "node_type",
        "location",
        "calls",
        "includes",
        "procedures",
    ],
    "properties": {
        "schema_version": {"const": AST_SCHEMA_VERSION},
        "node_type": {"const": "Program"},
        "location": {"$ref": "#/$defs/location"},
        "file_name": {"type": ["string", "null"]},
        "program_name": {"type": ["string", "null"]},
        "calls": {"type": "array", "items": {"$ref": "#/$defs/node"}},
        "includes": {"type": "array", "items": {"$ref": "#/$defs/node"}},
        "fetches": {"type": "array", "items": {"$ref": "#/$defs/node"}},
        "procedures": {"type": "array", "items": {"$ref": "#/$defs/node"}},
        "entry_points": {"type": "array", "items": {"$ref": "#/$defs/node"}},
        "dependencies": {"type": "array"},
        "call_targets": {"type": "array"},
        "statistics": {"type": "object"},
        "metadata": {"type": "object"},
    },
    "$defs": {
        "location": LOCATION_JSON_SCHEMA,
        "node": {
            "type": "object",
            "required": ["node_type"],
            "properties": {
                "node_type": {"type": "string"},
                "location": {"$ref": "#/$defs/location"},
            },
        },
    },
}

__all__ = ["AST_JSON_SCHEMA", "AST_SCHEMA_VERSION"]
