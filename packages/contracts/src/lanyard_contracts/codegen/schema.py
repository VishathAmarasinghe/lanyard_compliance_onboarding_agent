"""Export the contracts as one JSON Schema document (draft 2020-12) with every model in `$defs`.

The export is deterministic: the same models always give the same bytes. Three adjustments are
made to what Pydantic produces, so the schema says exactly what is on the wire:

- A field a union discriminates on (`kind`, `type`, `status`, `document_type`) is required.
  Pydantic marks it optional because the Python class has a default, but inside the union a
  message without it cannot be parsed, and TypeScript needs it to narrow the union.
- Inline copies of a named union are replaced with a reference to the named union.
- Property titles are dropped; they repeat the property name and add only noise.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel
from pydantic.json_schema import models_json_schema

from lanyard_contracts.codegen.registry import NAMED_UNIONS, exported_models

SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
REF_PREFIX = "#/$defs/"

JsonSchema = dict[str, Any]


def ref_name(node: JsonSchema) -> str | None:
    """The definition name a `$ref` node points at, or None."""
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith(REF_PREFIX):
        return ref.removeprefix(REF_PREFIX)
    return None


def _union_key(node: JsonSchema) -> frozenset[str] | None:
    members = node.get("oneOf") or node.get("anyOf")
    if not isinstance(members, list) or not members:
        return None
    names = [ref_name(member) for member in members]
    if any(name is None for name in names):
        return None
    return frozenset(name for name in names if name is not None)


def _walk(node: Any, named: dict[frozenset[str], str], owner: str) -> Any:
    if isinstance(node, list):
        return [_walk(item, named, owner) for item in node]
    if not isinstance(node, dict):
        return node
    key = _union_key(node)
    if key is not None and key in named and named[key] != owner:
        kept = {k: v for k, v in node.items() if k in ("description", "default")}
        return {"$ref": REF_PREFIX + named[key], **kept}
    out: JsonSchema = {}
    for name, value in node.items():
        if name == "properties" and isinstance(value, dict):
            out[name] = {
                prop: _strip_title(_walk(schema, named, owner)) for prop, schema in value.items()
            }
        else:
            out[name] = _walk(value, named, owner)
    return out


def _strip_title(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _strip_title(v) for k, v in node.items() if k != "title"}
    if isinstance(node, list):
        return [_strip_title(item) for item in node]
    return node


def _discriminated_fields(node: Any, found: dict[str, set[str]]) -> None:
    """Collect, per definition name, the properties some union discriminates it on."""
    if isinstance(node, list):
        for item in node:
            _discriminated_fields(item, found)
        return
    if not isinstance(node, dict):
        return
    discriminator = node.get("discriminator")
    if isinstance(discriminator, dict):
        prop = discriminator["propertyName"]
        for member in node.get("oneOf", []):
            name = ref_name(member)
            if name is not None:
                found.setdefault(name, set()).add(prop)
    for value in node.values():
        _discriminated_fields(value, found)


def _require(definition: JsonSchema, fields: set[str]) -> None:
    properties = definition.get("properties", {})
    required = set(definition.get("required", [])) | fields
    for name in fields:
        properties[name].pop("default", None)
    definition["required"] = [name for name in properties if name in required]


def build_schema(models: Sequence[type[BaseModel]] | None = None) -> JsonSchema:
    """The JSON Schema document for `models` (every exported model by default)."""
    models = list(models) if models is not None else exported_models()
    _, generated = models_json_schema(
        [(model, "validation") for model in models], ref_template=REF_PREFIX + "{model}"
    )
    definitions: dict[str, JsonSchema] = generated.get("$defs", {})
    clashes = sorted(name for name in definitions if "__" in name)
    if clashes:
        raise ValueError(f"two contract models share a name: {', '.join(clashes)}")
    clashing_suffix = sorted(name for name in definitions if name.endswith("Schema"))
    if clashing_suffix:
        raise ValueError(f"model names must not end in 'Schema': {', '.join(clashing_suffix)}")

    named = {
        key: union.__name__
        for union in NAMED_UNIONS
        if union.__name__ in definitions
        and (key := _union_key(definitions[union.__name__])) is not None
    }
    discriminated: dict[str, set[str]] = {}
    _discriminated_fields(definitions, discriminated)
    out: dict[str, JsonSchema] = {}
    for name in sorted(definitions):
        definition = _walk(definitions[name], named, name)
        if name in discriminated:
            _require(definition, discriminated[name])
        out[name] = definition
    return {
        "$schema": SCHEMA_DIALECT,
        "title": "Lanyard contracts",
        "description": "Generated from packages/contracts by `make gen`. Do not edit.",
        "$defs": out,
    }


def _canonical(node: Any, *, keep_order: bool = False) -> Any:
    """Sort every object's keys, except property maps, which keep their declaration order."""
    if isinstance(node, list):
        return [_canonical(item) for item in node]
    if not isinstance(node, dict):
        return node
    keys = list(node) if keep_order else sorted(node)
    return {key: _canonical(node[key], keep_order=(key == "properties")) for key in keys}


def dump_schema(schema: JsonSchema) -> str:
    """Serialise the schema to stable, readable JSON with a trailing newline."""
    return json.dumps(_canonical(schema), indent=2, ensure_ascii=False) + "\n"
