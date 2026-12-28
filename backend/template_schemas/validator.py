"""Zero-dependency Draft-07 JSON Schema validator for FlightDeck template payloads."""
from __future__ import annotations

import re
from typing import Any


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def _validate_node(
    schema: dict[str, Any],
    value: Any,
    path: str,
    errors: list[dict[str, str]],
) -> None:
    expected_type = schema.get("type")
    if isinstance(expected_type, str):
        if not _matches_type(value, expected_type):
            errors.append(
                {
                    "path": path,
                    "message": f"Expected type '{expected_type}', got '{type(value).__name__}'",
                }
            )
            return
    elif isinstance(expected_type, list):
        if not any(_matches_type(value, t) for t in expected_type if isinstance(t, str)):
            errors.append(
                {
                    "path": path,
                    "message": f"Expected type in {expected_type}, got '{type(value).__name__}'",
                }
            )
            return

    if "const" in schema and value != schema["const"]:
        errors.append(
            {
                "path": path,
                "message": f"Value must equal {schema['const']!r}",
            }
        )

    if "enum" in schema and isinstance(schema["enum"], list):
        if value not in schema["enum"]:
            errors.append(
                {
                    "path": path,
                    "message": f"Value {value!r} is not in allowed enum {schema['enum']!r}",
                }
            )

    if isinstance(value, str):
        min_len = schema.get("minLength")
        if isinstance(min_len, int) and len(value) < min_len:
            errors.append(
                {
                    "path": path,
                    "message": f"String length {len(value)} is shorter than minLength {min_len}",
                }
            )
        max_len = schema.get("maxLength")
        if isinstance(max_len, int) and len(value) > max_len:
            errors.append(
                {
                    "path": path,
                    "message": f"String length {len(value)} exceeds maxLength {max_len}",
                }
            )
        pattern = schema.get("pattern")
        if isinstance(pattern, str) and re.search(pattern, value) is None:
            errors.append(
                {
                    "path": path,
                    "message": f"String {value!r} does not match pattern {pattern!r}",
                }
            )

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum = schema.get("minimum")
        if isinstance(minimum, (int, float)) and value < minimum:
            errors.append({"path": path, "message": f"Value {value} is less than minimum {minimum}"})
        maximum = schema.get("maximum")
        if isinstance(maximum, (int, float)) and value > maximum:
            errors.append({"path": path, "message": f"Value {value} exceeds maximum {maximum}"})
        ex_min = schema.get("exclusiveMinimum")
        if isinstance(ex_min, (int, float)) and value <= ex_min:
            errors.append(
                {"path": path, "message": f"Value {value} must be greater than {ex_min}"}
            )
        ex_max = schema.get("exclusiveMaximum")
        if isinstance(ex_max, (int, float)) and value >= ex_max:
            errors.append(
                {"path": path, "message": f"Value {value} must be less than {ex_max}"}
            )

    if isinstance(value, dict):
        required = schema.get("required")
        if isinstance(required, list):
            for req_key in required:
                if isinstance(req_key, str) and req_key not in value:
                    errors.append(
                        {
                            "path": f"{path}.{req_key}",
                            "message": f"Missing required property '{req_key}'",
                        }
                    )
        props = schema.get("properties")
        prop_map = props if isinstance(props, dict) else {}
        addl = schema.get("additionalProperties", True)
        for k, v in value.items():
            child_path = f"{path}.{k}"
            if k in prop_map and isinstance(prop_map[k], dict):
                _validate_node(prop_map[k], v, child_path, errors)
            elif addl is False:
                errors.append(
                    {
                        "path": child_path,
                        "message": f"Additional property '{k}' is not allowed",
                    }
                )
            elif isinstance(addl, dict):
                _validate_node(addl, v, child_path, errors)

    if isinstance(value, list):
        min_items = schema.get("minItems")
        if isinstance(min_items, int) and len(value) < min_items:
            errors.append(
                {
                    "path": path,
                    "message": f"Array length {len(value)} is less than minItems {min_items}",
                }
            )
        max_items = schema.get("maxItems")
        if isinstance(max_items, int) and len(value) > max_items:
            errors.append(
                {
                    "path": path,
                    "message": f"Array length {len(value)} exceeds maxItems {max_items}",
                }
            )
        items_schema = schema.get("items")
        if isinstance(items_schema, dict):
            for idx, item in enumerate(value):
                _validate_node(items_schema, item, f"{path}[{idx}]", errors)


def validate_payload(schema: dict[str, Any], payload: Any) -> list[dict[str, str]]:
    """Validate payload against a Draft-07 JSON Schema and return structured error dicts."""
    if not isinstance(schema, dict):
        raise ValueError("JSON Schema must be a JSON object")
    errors: list[dict[str, str]] = []
    _validate_node(schema, payload, "$", errors)
    return errors
