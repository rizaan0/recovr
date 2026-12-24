"""Stable service identity. Container IDs are observations, not the identity."""

from __future__ import annotations

SENSITIVE_KEYS = frozenset(
    {
        "http.request.header.authorization",
        "http.request.header.cookie",
        "db.statement",
        "db.query.text",
        "db.query.parameter",
    }
)


def attribute_map(items) -> dict:
    values = {}
    for item in items:
        kind = item.value.WhichOneof("value")
        if kind is None:
            continue
        values[item.key] = getattr(item.value, kind)
    return values


def redact(attributes: dict) -> dict:
    return {key: value for key, value in attributes.items() if key not in SENSITIVE_KEYS}


def service_name(attributes: dict) -> str | None:
    name = attributes.get("service.name")
    if not name:
        return None
    return str(name)
