"""Declarative option schemas.

A command declares its options as a dataclass whose fields are created with
:func:`opt`. From that single declaration the CLI builds its flags, the GUI
builds its form, and the config loader validates presets. Supported field
types: ``bool``, ``int``, ``float``, ``str``, ``Path``, any of those ``| None``,
and ``list[...]`` of a scalar.
"""

import dataclasses
import math
import os
import re
import types
import typing
from collections.abc import Mapping, Sequence
from dataclasses import MISSING
from functools import cache
from pathlib import Path
from typing import Any

from menuforge.errors import OptionError

_SCALARS: tuple[type, ...] = (bool, int, float, str, Path)
_TRUE = {"1", "true", "yes", "on", "y"}
_FALSE = {"0", "false", "no", "off", "n"}


def opt(
    default: Any = MISSING,
    *,
    help: str = "",
    choices: Sequence[Any] | None = None,
    prompt: bool = False,
    secret: bool = False,
    factory: Any = None,
) -> Any:
    """Declare a command option.

    ``prompt=True`` marks an option the GUI asks for when the menu entry does
    not preset it. Omitting ``default`` makes the option required.
    """
    metadata = {
        "help": help,
        "choices": tuple(choices) if choices else None,
        "prompt": prompt,
        "secret": secret,
    }
    if factory is not None:
        return dataclasses.field(default_factory=factory, metadata=metadata)
    if default is MISSING:
        return dataclasses.field(metadata=metadata)
    return dataclasses.field(default=default, metadata=metadata)


@dataclasses.dataclass(frozen=True, slots=True)
class OptionSpec:
    name: str
    type: type
    multiple: bool
    nullable: bool
    default: Any
    required: bool
    help: str
    choices: tuple[Any, ...] | None
    prompt: bool
    secret: bool

    @property
    def flag(self) -> str:
        return "--" + self.name.replace("_", "-")


@dataclasses.dataclass(slots=True)
class NoOptions:
    """Options class for commands that take none."""


def _analyse(hint: Any, owner: str, name: str) -> tuple[type, bool, bool]:
    """Return (scalar type, multiple, nullable) for a field annotation."""
    nullable = False
    origin = typing.get_origin(hint)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(hint) if a is not type(None)]
        if len(args) != 1:
            raise TypeError(f"{owner}.{name}: unions other than 'T | None' are not supported")
        nullable = True
        hint = args[0]
        origin = typing.get_origin(hint)
    if origin is list:
        (inner,) = typing.get_args(hint)
        if inner not in _SCALARS:
            raise TypeError(f"{owner}.{name}: unsupported list item type {inner!r}")
        return inner, True, nullable
    if hint in _SCALARS:
        return hint, False, nullable
    raise TypeError(f"{owner}.{name}: unsupported option type {hint!r}")


@cache
def schema(options_cls: type) -> tuple[OptionSpec, ...]:
    """Introspect an options dataclass into a tuple of :class:`OptionSpec`."""
    if not dataclasses.is_dataclass(options_cls):
        raise TypeError(f"{options_cls.__name__} must be a dataclass")
    hints = typing.get_type_hints(options_cls)
    specs = []
    for f in dataclasses.fields(options_cls):
        base, multiple, nullable = _analyse(hints[f.name], options_cls.__name__, f.name)
        if f.default is not MISSING:
            default, required = f.default, False
        elif f.default_factory is not MISSING:
            default, required = f.default_factory(), False
        else:
            default, required = None, True
        specs.append(
            OptionSpec(
                name=f.name,
                type=base,
                multiple=multiple,
                nullable=nullable,
                default=default,
                required=required,
                help=f.metadata.get("help", ""),
                choices=f.metadata.get("choices"),
                prompt=f.metadata.get("prompt", False),
                secret=f.metadata.get("secret", False),
            )
        )
    return tuple(specs)


_ENV = re.compile(r"%([A-Za-z_][A-Za-z0-9_()]*)%")


def _scalar(spec: OptionSpec, value: Any) -> Any:
    kind = spec.type
    try:
        if kind is bool:
            if isinstance(value, bool):
                return value
            if isinstance(value, str) and value.strip().lower() in _TRUE | _FALSE:
                return value.strip().lower() in _TRUE
            raise ValueError("expected true/false")
        if kind is int:
            if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
                raise ValueError("expected an integer")
            return int(value)
        if kind is float:
            if isinstance(value, bool):
                raise ValueError("expected a number")
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("expected a finite number")
            return number
        if kind is Path:
            if not isinstance(value, str | os.PathLike):
                raise ValueError("expected a path")
            # %VAR% only: "$" is an ordinary character in Windows file names.
            expanded = _ENV.sub(lambda m: os.environ.get(m.group(1), m.group(0)), os.fspath(value))
            return Path(os.path.expanduser(expanded))
        if not isinstance(value, str | int | float) or isinstance(value, bool):
            raise ValueError("expected text")
        return str(value)
    except (TypeError, ValueError) as exc:
        raise OptionError(f"option '{spec.name}': invalid value {value!r} ({exc})") from None


def coerce(spec: OptionSpec, value: Any) -> Any:
    """Convert a raw value (from CLI, config or a form) to the option's type."""
    if spec.multiple:
        if value is None or (value == "" and spec.nullable):
            return None if spec.nullable else []
        if isinstance(value, str):
            # Leading blanks are separator padding; trailing ones may be meant
            # ("replace:_: " turns underscores into spaces).
            value = [part.lstrip() for part in value.split(";") if part.strip()]
        if not isinstance(value, Sequence):
            raise OptionError(f"option '{spec.name}': expected a list")
        result = [_scalar(spec, v) for v in value]
        for item in result:
            _check_choice(spec, item)
        return result
    # An empty value means "not given" unless the option is plain text. For
    # optional text (str | None) it also means "not given": a blank form field must
    # never be read as "replace with nothing".
    if value is None or (value == "" and (spec.type is not str or spec.nullable)):
        if spec.nullable:
            return None
        if spec.required:
            raise OptionError(f"option '{spec.name}' is required")
        return spec.default
    result = _scalar(spec, value)
    _check_choice(spec, result)
    return result


def _check_choice(spec: OptionSpec, value: Any) -> None:
    if spec.choices and value not in spec.choices:
        allowed = ", ".join(map(str, spec.choices))
        raise OptionError(f"option '{spec.name}': {value!r} is not one of: {allowed}")


def build(options_cls: type, raw: Mapping[str, Any]) -> Any:
    """Validate ``raw`` against the schema and instantiate the options class."""
    specs = {s.name: s for s in schema(options_cls)}
    values: dict[str, Any] = {}
    for key, value in raw.items():
        name = key.replace("-", "_")
        if name not in specs:
            known = ", ".join(sorted(specs)) or "(none)"
            raise OptionError(f"unknown option '{key}'. Known options: {known}")
        values[name] = coerce(specs[name], value)
    for name, spec in specs.items():
        if name in values:
            blank = isinstance(values[name], str) and not values[name].strip()
            if spec.required and (blank or values[name] in (None, [])):
                raise OptionError(f"option '{name}' is required")
            continue
        if spec.required:
            raise OptionError(f"option '{name}' is required")
    return options_cls(**values)
