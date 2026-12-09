"""Server-side validation. Declarative, strict: unknown fields, wrong types and out-of-range values are rejected.

A schema is {"fields": {name: spec}, "required": [names]}. Spec types:
  string   min_length, max_length, pattern, sensitive (value never stored in the audit log)
  integer  minimum, maximum        (booleans are not integers)
  number   minimum, maximum        (NaN and infinity rejected)
  boolean
  date     ISO YYYY-MM-DD, optional min/max as ISO strings
  enum     values
  array    items (a spec), max_items, min_items
"""

import json
import math
import re
from datetime import date

from .errors import ValidationError

MAX_PAYLOAD_BYTES = 16 * 1024
MAX_PAYLOAD_CEILING = 48 * 1024  # an operation may ask for more (a whole week plan) with schema["max_bytes"], never beyond this
KEY_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{8,64}$")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def validate_key(key):
    if not isinstance(key, str) or not KEY_PATTERN.match(key):
        raise ValidationError("idempotency_key must be 8 to 64 characters of letters, digits, and _ . : -")
    return key


def _one(spec, value, path):
    kind = spec["type"]
    if kind == "string":
        if not isinstance(value, str):
            raise ValidationError(f"{path} must be a string")
        if CONTROL.search(value):
            raise ValidationError(f"{path} contains control characters")
        if len(value) < spec.get("min_length", 0) or len(value) > spec.get("max_length", 2000):
            raise ValidationError(f"{path} must be {spec.get('min_length', 0)} to {spec.get('max_length', 2000)} characters")
        if "pattern" in spec and not re.fullmatch(spec["pattern"], value):
            raise ValidationError(f"{path} has an invalid format")
        return value
    if kind in ("integer", "number"):
        if isinstance(value, bool) or not isinstance(value, (int, float) if kind == "number" else int):
            raise ValidationError(f"{path} must be {'an integer' if kind == 'integer' else 'a number'}")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValidationError(f"{path} must be a finite number")
        if "minimum" in spec and value < spec["minimum"] or "maximum" in spec and value > spec["maximum"]:
            raise ValidationError(f"{path} must be between {spec.get('minimum', '-inf')} and {spec.get('maximum', 'inf')}")
        return value
    if kind == "boolean":
        if not isinstance(value, bool):
            raise ValidationError(f"{path} must be true or false")
        return value
    if kind == "date":
        try:
            parsed = date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
        except ValueError:
            parsed = None
        if parsed is None:
            raise ValidationError(f"{path} must be a date like 2026-12-07")
        if "min" in spec and parsed < date.fromisoformat(spec["min"]) or "max" in spec and parsed > date.fromisoformat(spec["max"]):
            raise ValidationError(f"{path} is outside the allowed date range")
        return value
    if kind == "enum":
        if value not in spec["values"]:
            raise ValidationError(f"{path} must be one of: {', '.join(map(str, spec['values']))}")
        return value
    if kind == "object":
        if not isinstance(value, dict):
            raise ValidationError(f"{path} must be an object")
        sub = {"fields": spec["fields"], "required": spec.get("required", [])}
        unknown = set(value) - set(spec["fields"])
        if unknown:
            raise ValidationError(f"{path}: unknown field(s): {', '.join(sorted(map(str, unknown)))}")
        for name in sub["required"]:
            if value.get(name) is None:
                raise ValidationError(f"{path}.{name} is required")
        return {k: _one(spec["fields"][k], v, f"{path}.{k}") for k, v in value.items() if v is not None}
    if kind == "array":
        if not isinstance(value, list):
            raise ValidationError(f"{path} must be a list")
        if len(value) < spec.get("min_items", 0) or len(value) > spec.get("max_items", 50):
            raise ValidationError(f"{path} must have {spec.get('min_items', 0)} to {spec.get('max_items', 50)} items")
        return [_one(spec["items"], item, f"{path}[{i}]") for i, item in enumerate(value)]
    raise ValueError(f"unknown spec type {kind}")


def validate(schema, params):
    """Return a cleaned copy of params, or raise ValidationError naming the field."""
    if not isinstance(params, dict):
        raise ValidationError("arguments must be an object")
    try:
        size = len(json.dumps(params))
    except (TypeError, ValueError):
        raise ValidationError("arguments must be plain JSON")
    if size > min(schema.get("max_bytes", MAX_PAYLOAD_BYTES), MAX_PAYLOAD_CEILING):
        raise ValidationError("arguments are too large")
    fields = schema["fields"]
    unknown = set(params) - set(fields)
    if unknown:
        raise ValidationError(f"Unknown field(s): {', '.join(sorted(map(str, unknown)))}")
    for name in schema.get("required", []):
        if name not in params or params[name] is None:
            raise ValidationError(f"{name} is required")
    return {name: _one(fields[name], value, name) for name, value in params.items() if value is not None}


def to_json_schema(schema):
    """The same schema as JSON Schema, for MCP tool definitions."""
    def convert(spec):
        kind = spec["type"]
        out = {"type": {"date": "string", "enum": "string"}.get(kind, kind)}
        if kind == "string":
            for src, dst in (("min_length", "minLength"), ("max_length", "maxLength"), ("pattern", "pattern")):
                if src in spec:
                    out[dst] = spec[src]
        if kind in ("integer", "number"):
            for src, dst in (("minimum", "minimum"), ("maximum", "maximum")):
                if src in spec:
                    out[dst] = spec[src]
        if kind == "enum":
            out["enum"] = list(spec["values"])
        if kind == "date":
            out["format"] = "date"
        if kind == "object":
            out["additionalProperties"] = False
            out["properties"] = {k: convert(v) for k, v in spec["fields"].items()}
            if spec.get("required"):
                out["required"] = list(spec["required"])
        if kind == "array":
            out["items"] = convert(spec["items"])
            for src, dst in (("min_items", "minItems"), ("max_items", "maxItems")):
                if src in spec:
                    out[dst] = spec[src]
        if "description" in spec:
            out["description"] = spec["description"]
        return out

    return {"type": "object", "additionalProperties": False,
            "properties": {name: convert(spec) for name, spec in schema["fields"].items()},
            "required": list(schema.get("required", []))}
