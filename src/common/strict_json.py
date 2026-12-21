import json
from math import isfinite


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = value
    return obj


def _finite_float(literal: str) -> float:
    value = float(literal)
    if not isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def decode_json(raw: bytes) -> object:
    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_unique,
        parse_constant=_finite_float,
        parse_float=_finite_float,
    )
