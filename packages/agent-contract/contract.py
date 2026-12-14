"""Contract helpers (Python). Used by the backend adapter and by contract tests for both backends."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONTRACT_VERSION = (HERE / "CONTRACT_VERSION").read_text().strip()


@lru_cache
def schema() -> dict:
    return json.loads((HERE / "agent-contract.schema.json").read_text(encoding="utf-8"))


@lru_cache
def endpoints() -> dict:
    return json.loads((HERE / "endpoints.json").read_text(encoding="utf-8"))


def validator(name: str):
    from jsonschema import Draft202012Validator

    root = schema()
    return Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": root["$defs"]})


def validate(name: str, instance) -> list[str]:
    """Return human-readable violations (empty list = valid)."""
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
            for e in validator(name).iter_errors(instance)]
