"""Built-in tool schemas and executors for Ollama tool calling."""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import logging
import operator
import random
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

logger = logging.getLogger(__name__)

MAX_TOOL_RESULT_LENGTH = 4000
MAX_TEXT_INPUT_LENGTH = 8000
MAX_CALC_AST_NODES = 64
MAX_CALC_ABS_VALUE = 1e15
MAX_CALC_POW_EXPONENT = 100
MAX_CALC_POW_BASE_ABS = 1e6

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

# Canonical unit -> (dimension, factor_to_base)
_UNIT_TABLE: dict[str, tuple[str, float]] = {
    # length (meters)
    "m": ("length", 1.0),
    "meter": ("length", 1.0),
    "meters": ("length", 1.0),
    "km": ("length", 1000.0),
    "kilometer": ("length", 1000.0),
    "kilometers": ("length", 1000.0),
    "cm": ("length", 0.01),
    "centimeter": ("length", 0.01),
    "centimeters": ("length", 0.01),
    "mm": ("length", 0.001),
    "mile": ("length", 1609.344),
    "miles": ("length", 1609.344),
    "mi": ("length", 1609.344),
    "yard": ("length", 0.9144),
    "yards": ("length", 0.9144),
    "yd": ("length", 0.9144),
    "foot": ("length", 0.3048),
    "feet": ("length", 0.3048),
    "ft": ("length", 0.3048),
    "inch": ("length", 0.0254),
    "inches": ("length", 0.0254),
    "in": ("length", 0.0254),
    # mass (kilograms)
    "kg": ("mass", 1.0),
    "kilogram": ("mass", 1.0),
    "kilograms": ("mass", 1.0),
    "g": ("mass", 0.001),
    "gram": ("mass", 0.001),
    "grams": ("mass", 0.001),
    "mg": ("mass", 0.000001),
    "lb": ("mass", 0.45359237),
    "lbs": ("mass", 0.45359237),
    "pound": ("mass", 0.45359237),
    "pounds": ("mass", 0.45359237),
    "oz": ("mass", 0.028349523125),
    "ounce": ("mass", 0.028349523125),
    "ounces": ("mass", 0.028349523125),
    # temperature (special-cased)
    "c": ("temperature", 0.0),
    "celsius": ("temperature", 0.0),
    "f": ("temperature", 0.0),
    "fahrenheit": ("temperature", 0.0),
    "k": ("temperature", 0.0),
    "kelvin": ("temperature", 0.0),
}


def _schema(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str] | None = None,
) -> dict[str, Any]:
    """Build an Ollama tool schema entry."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }


BUILTIN_TOOL_SCHEMAS: list[dict[str, Any]] = [
    _schema(
        "get_current_datetime",
        "Return the current date and time in ISO 8601 format with the server timezone (UTC).",
        {},
    ),
    _schema(
        "calculator",
        (
            "Evaluate a basic arithmetic expression. Supports +, -, *, /, "
            "//, %, **, and parentheses. Numbers only; no variables or function calls."
        ),
        {
            "expression": {
                "type": "string",
                "description": "Arithmetic expression to evaluate, e.g. '(3 + 5) * 2'.",
            },
        },
        ["expression"],
    ),
    _schema(
        "roll_dice",
        (
            "Roll dice using NdM notation (N dice with M sides), optionally with a modifier. "
            "Examples: '2d6', '1d20+3', '4d8-1'."
        ),
        {
            "notation": {
                "type": "string",
                "description": "Dice notation like '2d6' or '1d20+5'.",
            },
        },
        ["notation"],
    ),
    _schema(
        "random_choice",
        "Pick one or more random options from a provided list.",
        {
            "options": {
                "type": "array",
                "items": {"type": "string"},
                "description": "List of options to choose from.",
            },
            "count": {
                "type": "integer",
                "description": "How many options to pick (default 1). Sampling without replacement.",
            },
        },
        ["options"],
    ),
    _schema(
        "generate_uuid",
        "Generate one or more random UUID4 identifiers.",
        {
            "count": {
                "type": "integer",
                "description": "Number of UUIDs to generate (1-20, default 1).",
            },
        },
    ),
    _schema(
        "hash_text",
        "Compute a cryptographic hash of text (md5, sha1, or sha256).",
        {
            "text": {
                "type": "string",
                "description": "Text to hash.",
            },
            "algorithm": {
                "type": "string",
                "description": "Hash algorithm: md5, sha1, or sha256 (default sha256).",
            },
        },
        ["text"],
    ),
    _schema(
        "base64_codec",
        "Encode text to Base64 or decode Base64 back to text (UTF-8).",
        {
            "mode": {
                "type": "string",
                "description": "Either 'encode' or 'decode'.",
            },
            "text": {
                "type": "string",
                "description": "Input text (plain for encode, Base64 for decode).",
            },
        },
        ["mode", "text"],
    ),
    _schema(
        "convert_units",
        (
            "Convert a numeric value between units. Supports length (m/km/cm/mm/mi/ft/in), "
            "mass (kg/g/lb/oz), and temperature (C/F/K)."
        ),
        {
            "value": {
                "type": "number",
                "description": "Numeric value to convert.",
            },
            "from_unit": {
                "type": "string",
                "description": "Source unit, e.g. 'km', 'lb', 'celsius'.",
            },
            "to_unit": {
                "type": "string",
                "description": "Target unit, e.g. 'miles', 'kg', 'fahrenheit'.",
            },
        },
        ["value", "from_unit", "to_unit"],
    ),
    _schema(
        "text_stats",
        "Count characters, words, lines, and approximate reading time for a text.",
        {
            "text": {
                "type": "string",
                "description": "Text to analyze.",
            },
        },
        ["text"],
    ),
    _schema(
        "format_json",
        "Validate and pretty-print a JSON string.",
        {
            "json_text": {
                "type": "string",
                "description": "JSON text to validate and format.",
            },
            "indent": {
                "type": "integer",
                "description": "Indentation spaces (2 or 4, default 2).",
            },
        },
        ["json_text"],
    ),
]


def get_builtin_tool_schemas() -> list[dict[str, Any]]:
    """
    Return Ollama-compatible schemas for built-in tools.

    Returns:
        list[dict[str, Any]]: Tool definition payloads for ``/api/chat``.
    """
    return BUILTIN_TOOL_SCHEMAS


def _truncate_result(text: str) -> str:
    """Cap tool result length for context safety."""
    if len(text) <= MAX_TOOL_RESULT_LENGTH:
        return text
    return text[: MAX_TOOL_RESULT_LENGTH - 3] + "..."


def _require_str(
    arguments: dict[str, Any],
    key: str,
    *,
    max_len: int = MAX_TEXT_INPUT_LENGTH,
    allow_blank: bool = False,
) -> str:
    """Read and validate a required string argument."""
    value = arguments.get(key)
    if value is None:
        raise ValueError(f"missing required argument '{key}'")
    if not isinstance(value, str):
        raise ValueError(f"'{key}' must be a string")
    if not allow_blank:
        value = value.strip()
        if not value:
            raise ValueError(f"empty '{key}'")
    if len(value) > max_len:
        raise ValueError(f"'{key}' is too long (max {max_len} characters)")
    return value


def _optional_int(
    arguments: dict[str, Any],
    key: str,
    default: int,
    *,
    minimum: int,
    maximum: int,
) -> int:
    """Read an optional integer argument with bounds."""
    value = arguments.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"'{key}' must be an integer")
    number = int(value)
    if number < minimum or number > maximum:
        raise ValueError(f"'{key}' must be between {minimum} and {maximum}")
    return number


def _tool_get_current_datetime(_arguments: dict[str, Any]) -> str:
    """Return the current UTC datetime as ISO 8601 text."""
    now = datetime.now(timezone.utc)
    return _truncate_result(f"{now.isoformat()} (timezone: UTC)")


def _count_ast_nodes(node: ast.AST) -> int:
    """Count nodes in an expression AST (DoS guard)."""
    return sum(1 for _ in ast.walk(node))


def _eval_ast(node: ast.AST) -> float | int:
    """
    Safely evaluate a numeric AST node.

    Args:
        node (ast.AST): Expression node to evaluate.

    Returns:
        float | int: Numeric result.

    Raises:
        ValueError: If the expression contains unsupported nodes or exceeds limits.
    """
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        if abs(node.value) > MAX_CALC_ABS_VALUE:
            raise ValueError("Number magnitude exceeds limit")
        return node.value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        value = _UNARY_OPS[type(node.op)](_eval_ast(node.operand))
        if abs(value) > MAX_CALC_ABS_VALUE:
            raise ValueError("Result magnitude exceeds limit")
        return value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_ast(node.left)
        right = _eval_ast(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(left) > MAX_CALC_POW_BASE_ABS:
                raise ValueError("Power base exceeds limit")
            if abs(right) > MAX_CALC_POW_EXPONENT:
                raise ValueError("Power exponent exceeds limit")
        result = _BIN_OPS[type(node.op)](left, right)
        if abs(result) > MAX_CALC_ABS_VALUE:
            raise ValueError("Result magnitude exceeds limit")
        return result
    raise ValueError("Unsupported expression")


def _tool_calculator(arguments: dict[str, Any]) -> str:
    """Evaluate a safe arithmetic expression from tool arguments."""
    expression = _require_str(arguments, "expression", max_len=500)
    try:
        tree = ast.parse(expression, mode="eval")
        if _count_ast_nodes(tree) > MAX_CALC_AST_NODES:
            return "Error: expression too complex"
        result = _eval_ast(tree)
    except (SyntaxError, ValueError, TypeError, ZeroDivisionError, OverflowError) as exc:
        return f"Error: {exc}"
    return _truncate_result(str(result))


def _tool_roll_dice(arguments: dict[str, Any]) -> str:
    """Roll dice from NdM(+/-X) notation."""
    notation = _require_str(arguments, "notation", max_len=32).lower().replace(" ", "")
    match = re.fullmatch(r"(\d{1,3})d(\d{1,4})([+-]\d{1,4})?", notation)
    if not match:
        return "Error: invalid dice notation. Use forms like '2d6' or '1d20+3'."
    count = int(match.group(1))
    sides = int(match.group(2))
    modifier = int(match.group(3) or 0)
    if count < 1 or count > 100:
        return "Error: dice count must be between 1 and 100"
    if sides < 2 or sides > 1000:
        return "Error: dice sides must be between 2 and 1000"
    rolls = [random.randint(1, sides) for _ in range(count)]
    total = sum(rolls) + modifier
    modifier_text = f" {modifier:+d}" if modifier else ""
    return _truncate_result(
        f"{notation}: rolls={rolls}{modifier_text} => total={total}"
    )


def _tool_random_choice(arguments: dict[str, Any]) -> str:
    """Pick random option(s) from a list."""
    options = arguments.get("options")
    if not isinstance(options, list) or not options:
        return "Error: 'options' must be a non-empty array of strings"
    cleaned: list[str] = []
    for item in options:
        if not isinstance(item, str) or not item.strip():
            return "Error: each option must be a non-empty string"
        cleaned.append(item.strip())
        if len(cleaned) > 100:
            return "Error: at most 100 options allowed"
    count = _optional_int(arguments, "count", 1, minimum=1, maximum=len(cleaned))
    picked = random.sample(cleaned, count)
    if count == 1:
        return _truncate_result(picked[0])
    return _truncate_result(json.dumps(picked, ensure_ascii=False))


def _tool_generate_uuid(arguments: dict[str, Any]) -> str:
    """Generate UUID4 values."""
    count = _optional_int(arguments, "count", 1, minimum=1, maximum=20)
    values = [str(uuid.uuid4()) for _ in range(count)]
    return _truncate_result("\n".join(values))


def _tool_hash_text(arguments: dict[str, Any]) -> str:
    """Hash text with a selected algorithm."""
    text = _require_str(arguments, "text", allow_blank=True)
    algorithm = str(arguments.get("algorithm") or "sha256").strip().lower()
    algorithms = {
        "md5": hashlib.md5,
        "sha1": hashlib.sha1,
        "sha256": hashlib.sha256,
    }
    factory = algorithms.get(algorithm)
    if factory is None:
        return "Error: algorithm must be one of: md5, sha1, sha256"
    digest = factory(text.encode("utf-8")).hexdigest()
    return _truncate_result(f"{algorithm}: {digest}")


def _tool_base64_codec(arguments: dict[str, Any]) -> str:
    """Encode or decode Base64 text."""
    mode = _require_str(arguments, "mode", max_len=16).lower()
    text = _require_str(arguments, "text", allow_blank=True)
    if mode == "encode":
        encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
        return _truncate_result(encoded)
    if mode == "decode":
        try:
            decoded = base64.b64decode(text.encode("ascii"), validate=True)
            return _truncate_result(decoded.decode("utf-8"))
        except Exception as exc:
            return f"Error: invalid Base64 input ({exc})"
    return "Error: mode must be 'encode' or 'decode'"


def _convert_temperature(value: float, from_unit: str, to_unit: str) -> float:
    """Convert temperature between Celsius, Fahrenheit, and Kelvin."""
    from_unit = from_unit.lower()
    to_unit = to_unit.lower()
    aliases = {
        "c": "c",
        "celsius": "c",
        "f": "f",
        "fahrenheit": "f",
        "k": "k",
        "kelvin": "k",
    }
    src = aliases.get(from_unit)
    dst = aliases.get(to_unit)
    if src is None or dst is None:
        raise ValueError("unsupported temperature unit")
    if src == "c":
        celsius = value
    elif src == "f":
        celsius = (value - 32.0) * 5.0 / 9.0
    else:
        celsius = value - 273.15
    if dst == "c":
        return celsius
    if dst == "f":
        return celsius * 9.0 / 5.0 + 32.0
    return celsius + 273.15


def _tool_convert_units(arguments: dict[str, Any]) -> str:
    """Convert a numeric value between supported units."""
    raw_value = arguments.get("value")
    if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
        return "Error: 'value' must be a number"
    value = float(raw_value)
    from_unit = _require_str(arguments, "from_unit", max_len=32).lower()
    to_unit = _require_str(arguments, "to_unit", max_len=32).lower()
    if from_unit not in _UNIT_TABLE or to_unit not in _UNIT_TABLE:
        return (
            "Error: unsupported unit. Supported examples: m/km/ft/in, kg/g/lb/oz, "
            "celsius/fahrenheit/kelvin"
        )
    from_dim, from_factor = _UNIT_TABLE[from_unit]
    to_dim, to_factor = _UNIT_TABLE[to_unit]
    if from_dim != to_dim:
        return f"Error: cannot convert between {from_dim} and {to_dim}"
    if from_dim == "temperature":
        result = _convert_temperature(value, from_unit, to_unit)
    else:
        result = value * from_factor / to_factor
    # Keep readability without noisy float tails.
    rendered = f"{result:.6g}"
    return _truncate_result(f"{value:g} {from_unit} = {rendered} {to_unit}")


def _tool_text_stats(arguments: dict[str, Any]) -> str:
    """Compute basic text statistics."""
    text = _require_str(arguments, "text", allow_blank=True)
    characters = len(text)
    characters_no_ws = len(re.sub(r"\s+", "", text))
    words = re.findall(r"\S+", text)
    lines = text.splitlines() or ([text] if text else [])
    reading_minutes = max(1, round(len(words) / 200)) if words else 0
    payload = {
        "characters": characters,
        "characters_no_whitespace": characters_no_ws,
        "words": len(words),
        "lines": len(lines),
        "approx_reading_minutes": reading_minutes,
    }
    return _truncate_result(json.dumps(payload, ensure_ascii=False, indent=2))


def _tool_format_json(arguments: dict[str, Any]) -> str:
    """Validate and pretty-print JSON text."""
    json_text = _require_str(arguments, "json_text", allow_blank=True)
    indent = _optional_int(arguments, "indent", 2, minimum=2, maximum=4)
    try:
        parsed = json.loads(json_text)
    except json.JSONDecodeError as exc:
        return f"Error: invalid JSON ({exc})"
    return _truncate_result(json.dumps(parsed, ensure_ascii=False, indent=indent))


_TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], str]] = {
    "get_current_datetime": _tool_get_current_datetime,
    "calculator": _tool_calculator,
    "roll_dice": _tool_roll_dice,
    "random_choice": _tool_random_choice,
    "generate_uuid": _tool_generate_uuid,
    "hash_text": _tool_hash_text,
    "base64_codec": _tool_base64_codec,
    "convert_units": _tool_convert_units,
    "text_stats": _tool_text_stats,
    "format_json": _tool_format_json,
}


def normalize_tool_arguments(arguments: Any) -> dict[str, Any]:
    """
    Coerce tool arguments into a dictionary.

    Args:
        arguments (Any): Raw arguments from Ollama (dict or JSON string).

    Returns:
        dict[str, Any]: Parsed arguments dictionary.
    """
    if arguments is None:
        return {}
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, str):
        text = arguments.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return {"_raw": arguments}
        if isinstance(parsed, dict):
            return parsed
        return {"value": parsed}
    return {"value": arguments}


def execute_tool(name: str, arguments: Any) -> str:
    """
    Execute a built-in tool by name.

    Args:
        name (str): Tool function name.
        arguments (Any): Tool arguments (dict or JSON string).

    Returns:
        str: Tool result text, or an error message on failure.
    """
    handler = _TOOL_HANDLERS.get(name)
    if handler is None:
        return f"Error: unknown tool '{name}'"
    try:
        args = normalize_tool_arguments(arguments)
        return handler(args)
    except ValueError as exc:
        return f"Error: {exc}"
    except Exception as exc:
        logger.exception("Tool %s failed: %s", name, exc)
        return f"Error: tool '{name}' failed: {exc}"
