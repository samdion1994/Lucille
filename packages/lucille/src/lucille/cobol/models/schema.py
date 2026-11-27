"""The versioned JSON shape of a cobol AST's root (#63).

``AST_SCHEMA_VERSION`` is the ``schema_version`` the root's ``to_dict()``
carries; bump it on any change a consumer of the JSON could notice.
``AST_JSON_SCHEMA`` (draft 2020-12) pins the top level, ``node_type`` and
the shape of ``location`` (absent when ``include_source_locations`` is off).
Only the parsed document's root carries the version: a contained unit
serialized inside it does not, nor on its own. Deeper nodes need only a
``node_type`` for now, and the schema grows from there. ``tests/test_ast_schemas.py`` validates the test corpora
against it.
"""

from __future__ import annotations

from typing import Any

from lucille.core.location import LOCATION_JSON_SCHEMA

AST_SCHEMA_VERSION = "1"

AST_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": f"https://github.com/Landparty/lucille/schema/cobol-ast-{AST_SCHEMA_VERSION}.json",
    "title": "lucille cobol program (CobolProgram.to_dict)",
    "type": "object",
    "required": ["schema_version", "node_type", "program_name", "divisions"],
    "properties": {
        "schema_version": {"const": AST_SCHEMA_VERSION},
        "node_type": {"const": "Program"},
        "location": {"$ref": "#/$defs/location"},
        "program_name": {"type": "string"},
        "divisions": {
            "type": "object",
            "additionalProperties": {"$ref": "#/$defs/node"},
        },
        "contained_programs": {"type": "array", "items": {"type": "object"}},
        "unit_kind": {"type": "string"},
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
