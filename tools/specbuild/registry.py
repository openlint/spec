"""requirements.json, the machine-readable registry, and its validation against registry.schema.json."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from .config import REGISTRY_SCHEMA, SpecError
from .model import KIND_NAME, Version


def registry(version: Version) -> dict:
    return {
        "$schema": "registry.schema.json",
        "specification": version.title,
        "version": "draft" if version.is_draft else version.name,
        "line": version.major,
        "label": version.label,
        "generated": version.metadata.get("Date") or date.today().isoformat(),
        "classes": [
            {"id": c.id, "name": c.name, "target": c.target, "depends": c.depends,
             "members": c.members, "tests": c.tests, "text": c.text}
            for c in version.classes
        ],
        "requirements": [
            {
                "id": r.id, "kind": KIND_NAME[r.kind], "class": r.klass, "target": r.target,
                "status": r.status or "current", "since": r.since or "draft",
                **({"removed": r.removed} if r.removed else {}),
                "section": r.section_id, "tests": r.tests, "text": r.text,
            }
            for r in version.requirements
        ],
        "tests": [
            {
                "id": t.id, "for": t.covers, "class": t.klass, "target": t.target, "purpose": t.purpose,
                "dir": f"conformance{t.id[len('/conf'):]}", "ruleset": t.ruleset,
                "document": t.document, "files": t.files,
                # A test that leaves `ordered` out means false, so the registry carries only a true one.
                "expect": {k: v for k, v in t.expect.items() if (k, v) != ("ordered", False)},
            }
            for t in version.tests
        ],
    }


TYPES = {"object": dict, "array": list, "string": str, "null": type(None), "boolean": bool, "number": (int, float), "integer": int}
ANNOTATIONS = {"$schema", "$id", "title", "description", "default"}
KEYWORDS = {"const", "enum", "type", "pattern", "required", "properties", "additionalProperties", "minItems", "items", "oneOf", "$ref"}


def unsupported(schema, path: str = "#", refs: bool = False) -> list[str]:
    """What validate() cannot check in schema. It would skip each of these without a word, so the build refuses them.

    Only the registry schema may use $ref, which refs allows."""
    if not isinstance(schema, dict):
        return [f"{path}: the build's validator takes only an object as a schema"]
    found = [f"{path}: the build's validator does not know {key!r}" for key in schema if key not in ANNOTATIONS | KEYWORDS]
    types = schema.get("type", [])
    found.extend(f"{path}: the build's validator does not know the type {t!r}" for t in (types if isinstance(types, list) else [types]) if t not in TYPES)
    if not isinstance(schema.get("additionalProperties", False), bool):
        found.append(f"{path}: the build's validator takes only true or false for 'additionalProperties'")
    if "$ref" in schema and not refs:
        found.append(f"{path}: the build's validator follows a '$ref' only from the registry schema")
    elif "$ref" in schema and not (isinstance(schema["$ref"], str) and re.fullmatch(r"[^#]+(#(/[^/]*)*)?", schema["$ref"])):
        found.append(f"{path}: the build's validator takes only a '$ref' that names another file, with or without a JSON Pointer")
    for key, sub in schema.get("properties", {}).items():
        found.extend(unsupported(sub, f"{path}/properties/{key}", refs))
    if "items" in schema:
        found.extend(unsupported(schema["items"], f"{path}/items", refs))
    for i, sub in enumerate(schema.get("oneOf", [])):
        found.extend(unsupported(sub, f"{path}/oneOf/{i}", refs))
    return found


def referenced(ref: str, base: Path | None) -> dict:
    """The schema a $ref names: a file relative to base, and a JSON Pointer into it."""
    file, _, pointer = ref.partition("#")
    try:
        target = json.loads((base / file).read_text(encoding="utf-8"))
        for key in pointer.split("/")[1:]:
            target = target[key]
    except (TypeError, OSError, json.JSONDecodeError, KeyError) as e:
        raise SpecError(f"the $ref {ref!r} does not resolve: {e!r}") from e
    if unsupported(target):
        raise SpecError(f"the $ref {ref!r} names a schema the build cannot check:\n  " + "\n  ".join(unsupported(target)))
    return target


def inlined(schema, base: Path):
    """schema with every $ref replaced by the schema it names, so that the result stands alone."""
    if isinstance(schema, list):
        return [inlined(s, base) for s in schema]
    if not isinstance(schema, dict):
        return schema
    rest = {key: inlined(value, base) for key, value in schema.items() if key != "$ref"}
    return {**referenced(schema["$ref"], base), **rest} if "$ref" in schema else rest


def validate(schema: dict, data, path: str = "$", base: Path | None = None) -> list[str]:
    """Check data against the subset of JSON Schema that the registry schema and the test schema use.

    A $ref names a file relative to base."""
    errors: list[str] = []
    if "$ref" in schema:
        errors.extend(validate(referenced(schema["$ref"], base), data, path, base))
    if "const" in schema and (data != schema["const"] or type(data) is not type(schema["const"])):
        errors.append(f"{path}: expected {schema['const']!r}")
    if "enum" in schema and data not in schema["enum"]:
        errors.append(f"{path}: {data!r} is not one of {schema['enum']}")
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if isinstance(data, bool) and "boolean" not in types or not any(isinstance(data, TYPES[t]) for t in types):
            errors.append(f"{path}: expected {' or '.join(types)}, got {type(data).__name__}")
            return errors
    if isinstance(data, str) and "pattern" in schema and not re.search(schema["pattern"], data):
        errors.append(f"{path}: {data!r} does not match {schema['pattern']}")
    if isinstance(data, dict):
        for key in schema.get("required", []):
            if key not in data:
                errors.append(f"{path}: missing {key!r}")
        props = schema.get("properties", {})
        for key, value in data.items():
            if key in props:
                errors.extend(validate(props[key], value, f"{path}.{key}", base))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unexpected property {key!r}")
    if isinstance(data, list):
        if len(data) < schema.get("minItems", 0):
            errors.append(f"{path}: expected at least {schema['minItems']} items, got {len(data)}")
        for i, item in enumerate(data if "items" in schema else []):
            errors.extend(validate(schema["items"], item, f"{path}[{i}]", base))
    if "oneOf" in schema:
        found = [validate(alternative, data, path, base) for alternative in schema["oneOf"]]
        matches = sum(not problems for problems in found)
        if matches > 1:
            errors.append(f"{path}: matches {matches} of the alternatives in oneOf; it has to match exactly one")
        elif matches == 0:
            # The data most likely meant the alternatives it fits best at this level, whatever is wrong deeper down.
            here = [sum(p.startswith(f"{path}: ") for p in problems) for problems in found]
            closest = dict.fromkeys(p for problems, n in zip(found, here) if n == min(here) for p in problems)
            errors.append(f"{path}: matches none of the {len(found)} alternatives in oneOf. The closest report:")
            errors.extend(closest)
    return errors


def check_registry(reg: dict, name: str, source_dir: Path) -> None:
    """The registry matches its schema. The schema takes the fields a test shares with test.json from the version's own test schema."""
    schema = json.loads(REGISTRY_SCHEMA.read_text(encoding="utf-8"))
    if unsupported(schema, refs=True):
        raise SpecError("schema/registry.schema.json:\n  " + "\n  ".join(unsupported(schema, refs=True)))
    problems = validate(schema, reg, base=source_dir)
    if problems:
        raise SpecError(f"{name}: requirements.json does not match schema/registry.schema.json:\n  " + "\n  ".join(problems[:20]))
