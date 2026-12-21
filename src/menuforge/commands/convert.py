"""Convert between JSON and CSV (standard library only).

JSON to CSV: an array of objects becomes one row per object. Nested objects are
flattened to dotted column names (``address.city``); arrays inside a row are kept
as JSON text in the cell. CSV to JSON reverses it, and ``--nested`` turns dotted
column names back into nested objects, so the pair round-trips.
"""

import csv
import dataclasses
import io
import json
import re
from functools import partial
from pathlib import Path
from typing import Any

from menuforge.core.command import Accepts, Command
from menuforge.core.context import Context
from menuforge.core.options import opt
from menuforge.core.util import human_size, parse_size, read_text, temp_sibling
from menuforge.errors import OptionError

_CONFLICTS = ("rename", "overwrite", "skip", "error")
_DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|"}
_INT = re.compile(r"-?(0|[1-9]\d*)\Z")
_FLOAT = re.compile(r"-?(0|[1-9]\d*)(\.\d+)?([eE][+-]?\d+)?\Z")
_LINES_SUFFIXES = (".jsonl", ".ndjson")


def _load_text(path: Path, encoding: str, limit: int) -> str:
    """Read a text file, refusing ones over the size cap (they are held in memory)."""
    size = path.stat().st_size
    if size > limit:
        raise OSError(f"{human_size(size)} is over the --max-size limit")
    found = read_text(path, encoding)
    if found is None:
        raise OSError("not a text file in a known encoding")
    return found[0].lstrip("\ufeff")


def _write_text(ctx: Context, target: Path, text: str, encoding: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = temp_sibling(target)
    try:
        temp.write_bytes(text.encode(encoding))
        ctx.fs.place(temp, target)
    finally:
        temp.unlink(missing_ok=True)


# --------------------------------------------------------------- JSON -> CSV


def flatten(value: Any, prefix: str, into: dict[str, Any]) -> None:
    """Spread nested objects over dotted keys; anything else is one cell."""
    if isinstance(value, dict) and value:
        for key, child in value.items():
            flatten(child, f"{prefix}.{key}" if prefix else str(key), into)
    else:
        into[prefix or "value"] = value


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, int | float):
        return json.dumps(value)
    return json.dumps(value, ensure_ascii=False)  # arrays and empty objects


def parse_json(text: str, lines: bool) -> Any:
    try:
        if lines:
            return [json.loads(line) for line in text.splitlines() if line.strip()]
        return json.loads(text)
    except ValueError as exc:
        raise OSError(f"not valid JSON: {exc}") from None


def records(data: Any) -> list[Any]:
    """The rows in a JSON document: a top-level array, the single array inside a
    wrapper object such as {"items": [...]}, or else the document as one row."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        arrays = [v for v in data.values() if isinstance(v, list) and v]
        if len(arrays) == 1 and all(isinstance(item, dict) for item in arrays[0]):
            return list(arrays[0])
    return [data]


def json_to_csv(data: Any, delimiter: str, flat: bool) -> str:
    rows = []
    columns: dict[str, None] = {}  # insertion-ordered set: first appearance wins
    for record in records(data):
        row: dict[str, Any] = {}
        if flat:
            flatten(record, "", row)
        elif isinstance(record, dict):
            row = {str(key): value for key, value in record.items()}
        else:
            row = {"value": record}
        rows.append(row)
        columns.update(dict.fromkeys(row))
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator="\r\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([_cell(row.get(column)) for column in columns])
    return buffer.getvalue()


@dataclasses.dataclass(slots=True)
class JsonToCsvOptions:
    out: Path | None = opt(None, help="Folder for the result (default: next to each file)")
    delimiter: str = opt("comma", choices=tuple(_DELIMITERS), help="Column separator")
    flatten: bool = opt(True, help="Spread nested objects over dotted columns (a.b.c)")
    excel: bool = opt(True, help="Write a UTF-8 signature so Excel reads accents correctly")
    encoding: str = opt("auto", help="Encoding of the JSON files")
    max_size: str = opt("256MB", help="Refuse larger files (they are loaded into memory)")
    conflict: str = opt("rename", choices=_CONFLICTS, help="If the result already exists")


class JsonToCsv(Command):
    name = "json-to-csv"
    title = "Convert JSON to CSV"
    description = "Turn a JSON array of objects (or JSON Lines) into a CSV table."
    group = "Convert"
    accepts = Accepts(dirs=False)
    Options = JsonToCsvOptions

    def run(self, ctx: Context, opts: JsonToCsvOptions) -> None:
        limit = parse_size(opts.max_size)
        out = ctx.resolve(opts.out) if opts.out else None
        suffix = ".tsv" if opts.delimiter == "tab" else ".csv"
        for source in ctx.selection:
            target = ctx.fs.reserve((out or source.parent) / (source.stem + suffix), opts.conflict)
            if target is None:
                continue

            ctx.fs.apply(
                "convert",
                source,
                partial(self._convert, ctx, opts, limit, source, target),
                f"-> {target}",
            )

    @staticmethod
    def _convert(
        ctx: Context, opts: JsonToCsvOptions, limit: int, source: Path, target: Path
    ) -> None:
        text = _load_text(source, opts.encoding, limit)
        data = parse_json(text, source.suffix.lower() in _LINES_SUFFIXES)
        table = json_to_csv(data, _DELIMITERS[opts.delimiter], opts.flatten)
        _write_text(ctx, target, table, "utf-8-sig" if opts.excel else "utf-8")


# --------------------------------------------------------------- CSV -> JSON


def infer(text: str) -> Any:
    """A cell's JSON value. Only unambiguous forms are converted: '007' and '1,5'
    stay text, so codes with leading zeros are never mangled."""
    if text == "":
        return None
    if text in ("true", "false"):
        return text == "true"
    if _INT.match(text):
        return int(text)
    if _FLOAT.match(text):
        return float(text)
    return text


def unique_headers(header: list[str]) -> list[str]:
    """Blank headers become 'columnN'; repeated ones get '_2', '_3'..."""
    seen: set[str] = set()
    result = []
    for index, raw in enumerate(header, 1):
        base = raw.strip() or f"column{index}"
        name, counter = base, 2
        while name in seen:
            name, counter = f"{base}_{counter}", counter + 1
        seen.add(name)
        result.append(name)
    return result


def nest(row: dict[str, Any]) -> dict[str, Any]:
    """Turn dotted keys back into nested objects. A key that would have to be both
    a value and an object keeps its dotted name."""
    result: dict[str, Any] = {}
    for key, value in row.items():
        parts = key.split(".")
        node = result
        for part in parts[:-1]:
            child = node.setdefault(part, {})
            if not isinstance(child, dict):
                break
            node = child
        else:
            if isinstance(node.get(parts[-1]), dict):
                node[parts[-1]].setdefault("", value)  # "a" after "a.b": keep both
            else:
                node[parts[-1]] = value
            continue
        result[key] = value
    return result


def sniff(text: str) -> str:
    sample = text[:16384]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        first = sample.split("\n", 1)[0]
        return max(",;\t|", key=first.count) if any(c in first for c in ";\t|") else ","


def csv_to_rows(text: str, delimiter: str, header: bool, types: bool, nested: bool) -> list[Any]:
    try:
        table = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
    except csv.Error as exc:
        raise OSError(f"not valid CSV: {exc}") from None
    table = [row for row in table if row]  # blank lines carry nothing
    if not table:
        return []
    width = max(len(row) for row in table)
    names = unique_headers((table[0] if header else []) + [""] * width)[:width]
    rows = []
    for raw in table[1:] if header else table:
        cells = raw + [""] * (width - len(raw))
        row = {
            name: (infer(cell) if types else cell) for name, cell in zip(names, cells, strict=True)
        }
        rows.append(nest(row) if nested else row)
    return rows


@dataclasses.dataclass(slots=True)
class CsvToJsonOptions:
    out: Path | None = opt(None, help="Folder for the result (default: next to each file)")
    delimiter: str = opt("auto", choices=("auto", *_DELIMITERS), help="Column separator")
    header: bool = opt(True, help="The first row holds the column names")
    types: bool = opt(True, help="Turn numbers, true/false and empty cells into JSON values")
    nested: bool = opt(False, help="Turn dotted column names (a.b.c) into nested objects")
    lines: bool = opt(False, help="Write JSON Lines (one object per line, .jsonl)")
    indent: int = opt(2, help="Spaces of indentation (0 = compact)")
    encoding: str = opt("auto", help="Encoding of the CSV files")
    max_size: str = opt("256MB", help="Refuse larger files (they are loaded into memory)")
    conflict: str = opt("rename", choices=_CONFLICTS, help="If the result already exists")


class CsvToJson(Command):
    name = "csv-to-json"
    title = "Convert CSV to JSON"
    description = "Turn a CSV or TSV table into a JSON array of objects (or JSON Lines)."
    group = "Convert"
    accepts = Accepts(dirs=False)
    Options = CsvToJsonOptions

    def run(self, ctx: Context, opts: CsvToJsonOptions) -> None:
        if not 0 <= opts.indent <= 16:
            raise OptionError("csv-to-json: --indent must be between 0 and 16")
        limit = parse_size(opts.max_size)
        out = ctx.resolve(opts.out) if opts.out else None
        suffix = ".jsonl" if opts.lines else ".json"
        for source in ctx.selection:
            target = ctx.fs.reserve((out or source.parent) / (source.stem + suffix), opts.conflict)
            if target is None:
                continue
            ctx.fs.apply(
                "convert",
                source,
                partial(self._convert, ctx, opts, limit, source, target),
                f"-> {target}",
            )

    @staticmethod
    def _convert(
        ctx: Context, opts: CsvToJsonOptions, limit: int, source: Path, target: Path
    ) -> None:
        text = _load_text(source, opts.encoding, limit)
        if opts.delimiter == "auto":
            delimiter = "\t" if source.suffix.lower() == ".tsv" else sniff(text)
        else:
            delimiter = _DELIMITERS[opts.delimiter]
        rows = csv_to_rows(text, delimiter, opts.header, opts.types, opts.nested)
        if opts.lines:
            result = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        else:
            result = json.dumps(rows, ensure_ascii=False, indent=opts.indent or None) + "\n"
        _write_text(ctx, target, result, "utf-8")
