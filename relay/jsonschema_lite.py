"""A dependency-free JSON Schema subset validator.

Supported: type, enum, const, properties, required, additionalProperties,
items, minItems/maxItems, minLength/maxLength, pattern, minimum/maximum,
anyOf/oneOf/allOf. Unsupported keywords ($ref, if/then...) are rejected by
check_schema so a workflow can never silently skip validation.
"""
from __future__ import annotations

import re

_TYPES = {"string", "number", "integer", "boolean", "object", "array", "null"}
_KNOWN = {"type", "enum", "const", "properties", "required", "additionalProperties", "items",
          "minItems", "maxItems", "minLength", "maxLength", "pattern", "minimum", "maximum",
          "anyOf", "oneOf", "allOf", "description", "title", "default", "examples", "$schema"}


def _is(value, t: str) -> bool:
    if t == "string": return isinstance(value, str)
    if t == "boolean": return isinstance(value, bool)
    if t == "integer": return isinstance(value, int) and not isinstance(value, bool)
    if t == "number": return isinstance(value, (int, float)) and not isinstance(value, bool)
    if t == "object": return isinstance(value, dict)
    if t == "array": return isinstance(value, list)
    if t == "null": return value is None
    return False


def check_schema(schema, path: str = "schema") -> list[str]:
    """Validate the supported schema subset without raising on malformed input."""
    if isinstance(schema, bool):
        return []
    if not isinstance(schema, dict):
        return [f"{path}: must be an object or boolean"]

    errs: list[str] = []
    for k in schema:
        if k not in _KNOWN:
            errs.append(f"{path}: unsupported keyword '{k}'")

    t = schema.get("type")
    if t is not None:
        types = [t] if isinstance(t, str) else t
        if not isinstance(types, list) or not types:
            errs.append(f"{path}.type: must be a type name or non-empty list of type names")
        else:
            for x in types:
                if not isinstance(x, str) or x not in _TYPES:
                    errs.append(f"{path}.type: unknown type {x!r}")

    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        errs.append(f"{path}.enum: must be a non-empty list")
    if "required" in schema:
        req = schema["required"]
        if not isinstance(req, list) or any(not isinstance(x, str) for x in req):
            errs.append(f"{path}.required: must be a list of strings")

    props = schema.get("properties", {})
    if not isinstance(props, dict):
        errs.append(f"{path}.properties: must be an object")
    else:
        for k, sub in props.items():
            errs += check_schema(sub, f"{path}.properties.{k}")

    for key in ("items", "additionalProperties"):
        if key in schema:
            sub = schema[key]
            if key == "additionalProperties" and isinstance(sub, bool):
                continue
            if not isinstance(sub, (dict, bool)):
                errs.append(f"{path}.{key}: must be an object or boolean schema")
            else:
                errs += check_schema(sub, f"{path}.{key}")

    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            subs = schema[key]
            if not isinstance(subs, list) or not subs:
                errs.append(f"{path}.{key}: must be a non-empty list of schemas")
            else:
                for i, sub in enumerate(subs):
                    errs += check_schema(sub, f"{path}.{key}[{i}]")

    for key in ("minItems", "maxItems", "minLength", "maxLength"):
        if key in schema and (not isinstance(schema[key], int) or isinstance(schema[key], bool) or schema[key] < 0):
            errs.append(f"{path}.{key}: must be a non-negative integer")
    for key in ("minimum", "maximum"):
        if key in schema and (not isinstance(schema[key], (int, float)) or isinstance(schema[key], bool)):
            errs.append(f"{path}.{key}: must be a number")
    if "pattern" in schema:
        if not isinstance(schema["pattern"], str):
            errs.append(f"{path}.pattern: must be a string")
        else:
            try:
                re.compile(schema["pattern"])
            except re.error:
                errs.append(f"{path}.pattern: invalid regex")
    return errs


def validate(instance, schema, path: str = "$") -> list[str]:
    """Return a list of human-readable violations (empty list = valid)."""
    if schema is True:
        return []
    if schema is False:
        return [f"{path}: no value is allowed here"]
    errs: list[str] = []
    t = schema.get("type")
    if t is not None:
        types = [t] if isinstance(t, str) else t
        if not any(_is(instance, x) for x in types):
            return [f"{path}: expected {'/'.join(types)}, got {type(instance).__name__}"]
    if "enum" in schema and instance not in schema["enum"]:
        errs.append(f"{path}: {instance!r} is not one of {schema['enum']}")
    if "const" in schema and instance != schema["const"]:
        errs.append(f"{path}: must equal {schema['const']!r}")
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errs.append(f"{path}: shorter than minLength {schema['minLength']}")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errs.append(f"{path}: longer than maxLength {schema['maxLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errs.append(f"{path}: does not match pattern {schema['pattern']!r}")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errs.append(f"{path}: below minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errs.append(f"{path}: above maximum {schema['maximum']}")
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errs.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errs.append(f"{path}: more than {schema['maxItems']} items")
        if schema.get("items") is False:
            if instance:
                errs.append(f"{path}: array items are not allowed")
        elif isinstance(schema.get("items"), dict):
            for i, item in enumerate(instance):
                errs += validate(item, schema["items"], f"{path}[{i}]")
    if isinstance(instance, dict):
        props = schema.get("properties") or {}
        for r in schema.get("required") or []:
            if r not in instance:
                errs.append(f"{path}: missing required property '{r}'")
        for k, v in instance.items():
            if k in props:
                errs += validate(v, props[k], f"{path}.{k}")
            else:
                ap = schema.get("additionalProperties", True)
                if ap is False:
                    errs.append(f"{path}: unexpected property '{k}'")
                elif isinstance(ap, dict):
                    errs += validate(v, ap, f"{path}.{k}")
    if "allOf" in schema:
        for sub in schema["allOf"]:
            errs += validate(instance, sub, path)
    if "anyOf" in schema and not any(not validate(instance, s, path) for s in schema["anyOf"]):
        errs.append(f"{path}: does not match any allowed shape (anyOf)")
    if "oneOf" in schema and sum(1 for s in schema["oneOf"] if not validate(instance, s, path)) != 1:
        errs.append(f"{path}: must match exactly one shape (oneOf)")
    return errs
