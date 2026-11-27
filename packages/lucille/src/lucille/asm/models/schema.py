"""The versioned JSON shape of an asm AST's root (#63).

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
    "$id": f"https://github.com/Landparty/lucille/schema/asm-ast-{AST_SCHEMA_VERSION}.json",
    "title": "lucille asm program (HlasmProgram.to_dict)",
    "type": "object",
    "required": ["schema_version", "node_type", "location", "dependencies"],
    "properties": {
        "schema_version": {"const": AST_SCHEMA_VERSION},
        "node_type": {"const": "HLASM_PROGRAM"},
        "location": {"$ref": "#/$defs/location"},
        "program_name": {"type": ["string", "null"]},
        "csects": {"type": "array", "items": {"type": "string"}},
        "dsects": {"type": "array", "items": {"type": "string"}},
        "dependencies": {"type": "array", "items": {"$ref": "#/$defs/node"}},
        "macro_invocations": {"type": "array", "items": {"type": "object"}},
        "children_count": {"type": "integer"},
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
