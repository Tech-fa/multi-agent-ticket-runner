"""Forgiving conversions the services use on stored and submitted values.

to_int, to_str, trim, get and friends never raise on odd input: a missing key, None, a number given as text
or text given as a number all come out as a usable value. JSON follows one fixed convention so stored text
stays stable: objects decode to dicts and arrays to lists; on encode, a dict whose keys are 0..n-1 becomes a
list, and EMPTY_OBJECT marks an empty object where an empty list would otherwise be written.
"""

from __future__ import annotations

import json
import math
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

TRIM_CHARS = " \t\n\r\0\x0B"


class _EmptyObject:
    """PHP `new stdClass()`: always encodes as {}."""

    def __repr__(self) -> str:
        return "EMPTY_OBJECT"


EMPTY_OBJECT = _EmptyObject()


def trim(value: str, chars: str = TRIM_CHARS) -> str:
    return value.strip(chars)


def rtrim(value: str, chars: str = TRIM_CHARS) -> str:
    return value.rstrip(chars)


def ltrim(value: str, chars: str = TRIM_CHARS) -> str:
    return value.lstrip(chars)


def upper(value: str) -> str:
    """strtoupper: ASCII letters only."""
    return value.translate(_UPPER)


def lower(value: str) -> str:
    """strtolower: ASCII letters only."""
    return value.translate(_LOWER)


_UPPER = {c: c - 32 for c in range(ord("a"), ord("z") + 1)}
_LOWER = {c: c + 32 for c in range(ord("A"), ord("Z") + 1)}


def ucfirst(value: str) -> str:
    return upper(value[:1]) + value[1:] if value else value


def float_str(value: float) -> str:
    """(string) of a PHP float (serialize_precision -1)."""
    if math.isnan(value):
        return "NAN"
    if math.isinf(value):
        return "INF" if value > 0 else "-INF"
    if value == int(value) and abs(value) < 1e15:
        return str(int(value)) if value != 0 or math.copysign(1, value) > 0 else "-0"
    text = repr(value)
    if "e" in text:
        mantissa, exp = text.split("e")
        if "." not in mantissa:
            mantissa += ".0"
        sign = exp[0] if exp[0] in "+-" else "+"
        digits = exp.lstrip("+-")
        text = mantissa + "E" + sign + digits
    return text


def to_str(value: Any) -> str:
    """PHP (string) cast."""
    if value is None or value is False:
        return ""
    if value is True:
        return "1"
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return float_str(value)
    if isinstance(value, (list, dict)):
        return "Array"
    return str(value)


_INT_PREFIX = re.compile(r"[ \t\n\r\v\f]*([+-]?[0-9]*(?:\.[0-9]*)?(?:[eE][+-]?[0-9]+)?)")


def to_int(value: Any) -> int:
    """PHP (int) cast. Non-numeric strings give 0, '12abc' gives 12."""
    if value is None or value is False:
        return 0
    if value is True:
        return 1
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return 0
        return int(value)
    if isinstance(value, str):
        m = _INT_PREFIX.match(value)
        text = m.group(1) if m else ""
        if text in ("", "+", "-", ".", "+.", "-."):
            return 0
        try:
            if re.fullmatch(r"[+-]?[0-9]+", text):
                return int(text)
            return int(float(text))
        except (ValueError, OverflowError):
            return 0
    if isinstance(value, (list, dict)):
        return 1 if value else 0
    return 0


def to_float(value: Any) -> float:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if value is None:
        return 0.0
    if isinstance(value, str):
        m = _INT_PREFIX.match(value)
        text = m.group(1) if m else ""
        try:
            return float(text)
        except ValueError:
            return 0.0
    return 0.0


def is_array(value: Any) -> bool:
    return isinstance(value, (list, dict))


def is_list(value: Any) -> bool:
    """array_is_list: a list, or a dict keyed 0..n-1 in order (an empty dict included)."""
    if isinstance(value, list):
        return True
    if isinstance(value, dict):
        return all(str(key) == str(i) for i, key in enumerate(value.keys()))
    return False


def _is_int_text(key: Any) -> bool:
    return isinstance(key, str) and re.fullmatch(r"-?[0-9]+", key) is not None


def is_empty(value: Any) -> bool:
    """`$x === []`."""
    return isinstance(value, (list, dict)) and len(value) == 0


def get(arr: Any, key: Any, default: Any = None) -> Any:
    """`$arr[$key] ?? $default` for a decoded array. Missing, null, or not an array gives the default."""
    if isinstance(arr, dict):
        value = arr.get(key)
        if value is None and not isinstance(key, str):
            value = arr.get(str(key))
        return default if value is None else value
    if isinstance(arr, list) and isinstance(key, int) and not isinstance(key, bool) and 0 <= key < len(arr):
        value = arr[key]
        return default if value is None else value
    if isinstance(arr, list) and _is_int_text(key):
        return get(arr, int(key), default)
    return default


def isset(arr: Any, key: Any) -> bool:
    return get(arr, key) is not None


def has_key(arr: Any, key: Any) -> bool:
    """array_key_exists."""
    if isinstance(arr, dict):
        return key in arr or (not isinstance(key, str) and str(key) in arr)
    if isinstance(arr, list):
        if _is_int_text(key):
            key = int(key)
        return isinstance(key, int) and 0 <= key < len(arr)
    return False


def values(value: Any) -> list:
    """array_values, or what foreach would visit. Not an array gives []."""
    if isinstance(value, list):
        return list(value)
    if isinstance(value, dict):
        return list(value.values())
    return []


def items(value: Any) -> list[tuple[Any, Any]]:
    if isinstance(value, list):
        return list(enumerate(value))
    if isinstance(value, dict):
        return list(value.items())
    return []


def as_map(value: Any) -> dict:
    """A PHP array to be used with string keys. A list becomes a dict keyed by its indexes."""
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return {str(i): v for i, v in enumerate(value)}
    return {}


# --- JSON ------------------------------------------------------------------------------------

def _no_constant(name: str) -> Any:
    raise ValueError("Syntax error")


def json_decode(text: str) -> Any:
    """json_decode($text, true). Invalid JSON gives None."""
    try:
        return json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError, TypeError):
        return None


def json_decode_or_raise(text: str, depth: int = 512) -> Any:
    """json_decode with JSON_THROW_ON_ERROR. Raises ValueError with a PHP-like message."""
    if text.strip(" \t\n\r") == "":
        raise ValueError("Syntax error")
    try:
        value = json.loads(text, parse_constant=_no_constant)
    except RecursionError:
        raise ValueError("Maximum stack depth exceeded") from None
    except ValueError:
        raise ValueError("Syntax error") from None
    if _depth(value) > depth:
        raise ValueError("Maximum stack depth exceeded")
    return value


def _depth(value: Any) -> int:
    if isinstance(value, dict):
        return 1 + max((_depth(v) for v in value.values()), default=0)
    if isinstance(value, list):
        return 1 + max((_depth(v) for v in value), default=0)
    return 0


def json_encode(value: Any, unescaped_slashes: bool = False, unescaped_unicode: bool = False,
                pretty: bool = False) -> str:
    """json_encode with the given flags (JSON_UNESCAPED_SLASHES, JSON_UNESCAPED_UNICODE, JSON_PRETTY_PRINT)."""
    return _enc(value, unescaped_slashes, unescaped_unicode, pretty, 0)


def _enc_str(s: str, slashes: bool, uni: bool) -> str:
    out = json.dumps(s, ensure_ascii=not uni)
    if not slashes:
        out = out.replace("/", "\\/")
    if uni:
        out = out.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return out


def _enc_float(f: float) -> str:
    if math.isnan(f) or math.isinf(f):
        raise ValueError("Inf and NaN cannot be JSON encoded")
    text = repr(f)
    if "e" in text:
        mantissa, exp = text.split("e")
        if "." not in mantissa:
            mantissa += ".0"
        text = mantissa + "e" + (exp if exp[0] in "+-" else "+" + exp)
    elif text.endswith(".0"):
        # PHP drops a zero fraction unless JSON_PRESERVE_ZERO_FRACTION: json_encode(2.0) === "2".
        text = text[:-2]
    return text


def _enc(v: Any, slashes: bool, uni: bool, pretty: bool, level: int) -> str:
    if v is EMPTY_OBJECT:
        return "{}"
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return _enc_float(v)
    if isinstance(v, str):
        return _enc_str(v, slashes, uni)
    if isinstance(v, (list, tuple)) or (isinstance(v, dict) and is_list(v)):
        elems = list(v) if not isinstance(v, dict) else list(v.values())
        if not elems:
            return "[]"
        parts = [_enc(e, slashes, uni, pretty, level + 1) for e in elems]
        if pretty:
            pad = "    " * (level + 1)
            return "[\n" + ",\n".join(pad + p for p in parts) + "\n" + "    " * level + "]"
        return "[" + ",".join(parts) + "]"
    if isinstance(v, dict):
        parts = []
        for k, e in v.items():
            key = _enc_str(to_str(k), slashes, uni)
            sep = ": " if pretty else ":"
            parts.append(key + sep + _enc(e, slashes, uni, pretty, level + 1))
        if pretty:
            pad = "    " * (level + 1)
            return "{\n" + ",\n".join(pad + p for p in parts) + "\n" + "    " * level + "}"
        return "{" + ",".join(parts) + "}"
    raise TypeError("Type is not supported")


def number_format(value: float, decimals: int) -> str:
    """number_format($value, $decimals, '.', '') with PHP's half-up rounding."""
    q = Decimal(1).scaleb(-decimals)
    return str(Decimal(repr(float(value))).quantize(q, rounding=ROUND_HALF_UP))
