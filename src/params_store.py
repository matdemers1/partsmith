# SPDX-FileCopyrightText: 2026 JLay2026
# SPDX-License-Identifier: MIT
"""
A design's parameters (#51): named numbers its code reads instead of
hard-coding them, so one source can serve several printers, fits or
sizes, and a dimension can change without editing code. Parameters
belong to one design: they live beside its versions in
``{designs_dir}/{name}/params.json``. Changing one and rebuilding makes
the next version.

Two kinds of set:

``values`` -- plain named values::

    {"kind": "values", "description": "FDM fits",
     "columns": [{"key": "clearance", "unit": "mm", "description": ""}],
     "rows": [{"key": "value", "values": {"clearance": 0.2}}]}

    code:  params.fit.clearance

``table`` -- rows that share columns, e.g. one row per printer::

    {"kind": "table", "description": "Bambu printers",
     "columns": [{"key": "chute_w", "unit": "mm"}, ...],
     "rows": [{"key": "h2s", "label": "H2S", "values": {"chute_w": 62}},
              {"key": "x1c", "label": "X1C", "values": {"chute_w": 58}}]}

    code:  params.printers.h2s.chute_w     (or params.printers["h2s"].chute_w)

A design can be built once per row of a table (its ``variant_set``): the
build then also sees ``variant`` (the row key) and ``row`` (that row).

Every read during a build is recorded as ``{"set.row.col": value}``
(``{"set.col": value}`` for a values set) and saved with the version, so
an old version rebuilds with the values it was made with, and the history
can tell when the latest version is out of date.
"""

from __future__ import annotations

import json
import math
import re
import threading
from pathlib import Path
from typing import Any, Optional

KEY_PATTERN = r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$"
_KEY_RE = re.compile(KEY_PATTERN)
# Methods of the objects a build reads through: a column called "rows"
# would hand the code a method instead of its value.
RESERVED_KEYS = frozenset(("get", "key", "keys", "kind", "rows"))
_KINDS = ("values", "table")
VALUES_ROW = "value"

_lock = threading.Lock()


def param_key(set_name: str, row: str, col: str) -> str:
    """How a value is named in records: "printers.h2s.chute_w", or
    "fit.clearance" for a values set (as it is written in code)."""
    return f"{set_name}.{col}" if row == VALUES_ROW else f"{set_name}.{row}.{col}"


def _check_key(key: str, what: str) -> str:
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        raise ValueError(f"Invalid {what} {key!r}: must match {KEY_PATTERN}")
    if key in RESERVED_KEYS:
        raise ValueError(f"Invalid {what} {key!r}: the name is taken; try '{key}_n'")
    return key


def _check_value(value: Any, where: str) -> Any:
    """Values are numbers, strings or booleans: what a design needs."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value
    if isinstance(value, str) and len(value) <= 200:
        return value
    raise ValueError(f"{where}: value must be a finite number, string (<=200) or bool")


def normalize_set(name: str, data: dict) -> dict:
    """Validate a set and return it in canonical form."""
    _check_key(name, "set name")
    kind = data.get("kind", "table")
    if kind not in _KINDS:
        raise ValueError(f"kind must be one of {_KINDS}")
    cols_in = data.get("columns") or []
    columns, seen = [], set()
    for c in cols_in:
        if isinstance(c, str):
            c = {"key": c}
        key = _check_key(c.get("key"), "column key")
        if key in seen:
            raise ValueError(f"Duplicate column {key!r}")
        seen.add(key)
        columns.append({
            "key": key,
            "unit": str(c.get("unit") or "")[:16],
            "description": str(c.get("description") or "")[:300],
        })
    rows_in = data.get("rows") or []
    if kind == "values":
        values = {}
        for r in rows_in:
            values.update(r.get("values") or {})
        rows_in = [{"key": VALUES_ROW, "values": values}]
    rows, seen_rows = [], set()
    for r in rows_in:
        rkey = _check_key(r.get("key"), "row key")
        if rkey in seen_rows:
            raise ValueError(f"Duplicate row {rkey!r}")
        seen_rows.add(rkey)
        vals = {}
        for k, v in (r.get("values") or {}).items():
            if k not in seen:
                raise ValueError(f"Row {rkey!r} sets unknown column {k!r}")
            vals[k] = _check_value(v, f"{name}.{rkey}.{k}")
        rows.append({"key": rkey, "label": str(r.get("label") or "")[:64], "values": vals})
    return {
        "name": name,
        "kind": kind,
        "description": str(data.get("description") or "")[:500],
        "columns": columns,
        "rows": rows,
    }


def _merge(
    name: str,
    current: dict,
    values: dict,
    description: Optional[str],
    columns: Optional[list],
    row_labels: Optional[dict],
) -> tuple[dict, list[dict]]:
    """``current`` with new values, and what changed."""
    cols = {c["key"]: c for c in current["columns"]}
    for c in columns or []:
        c = {"key": c} if isinstance(c, str) else dict(c)
        key = _check_key(c.get("key"), "column key")
        cols[key] = {**cols.get(key, {}), **c}
    rows = {r["key"]: r for r in current["rows"]}
    if current["kind"] == "values":
        values = {VALUES_ROW: values}
    changes = []
    for rkey, rvals in values.items():
        if not isinstance(rvals, dict):
            raise ValueError(f"values[{rkey!r}] must be an object of column: value")
        row = rows.setdefault(rkey, {"key": rkey, "label": "", "values": {}})
        for ckey, v in rvals.items():
            _check_key(ckey, "column key")
            cols.setdefault(ckey, {"key": ckey})
            old = row["values"].get(ckey)
            if old != v:
                changes.append({"key": param_key(name, rkey, ckey), "old": old, "new": v})
            row["values"][ckey] = v
    for rkey, label in (row_labels or {}).items():
        if rkey in rows:
            rows[rkey]["label"] = label
    return {
        "kind": current["kind"],
        "description": current["description"] if description is None else description,
        "columns": list(cols.values()),
        "rows": list(rows.values()),
    }, changes


class ParamsStore:
    """One design's parameter sets, in one small JSON file."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _read(self) -> dict:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8")).get("sets", {})

    def _write(self, sets: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"sets": sets}, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def list_sets(self) -> list[dict]:
        out = []
        for name, data in sorted(self._read().items()):
            try:
                out.append(normalize_set(name, data))
            except ValueError:
                continue
        return out

    def has(self, name: str) -> bool:
        try:
            return name in self._read()
        except ValueError:  # unreadable file: the build says so
            return False

    def get(self, name: str) -> dict:
        _check_key(name, "set name")
        data = self._read().get(name)
        if data is None:
            raise FileNotFoundError(f"Parameter set not found: {name}")
        return normalize_set(name, data)

    def set_values(
        self,
        name: str,
        values: dict,
        kind: Optional[str] = None,
        description: Optional[str] = None,
        columns: Optional[list] = None,
        row_labels: Optional[dict] = None,
    ) -> tuple[dict, list[dict]]:
        """Merge values into a set, creating it, its rows and columns as needed.

        ``values`` is ``{row: {col: value}}`` for a table or ``{col: value}``
        for a values set. Returns (set, changes) where each change is
        ``{"key": "set.row.col", "old": ..., "new": ...}``.
        """
        # Read, merge and write under one lock: two calls at once must not
        # both start from the same set, or the second drops the first's.
        with _lock:
            sets = self._read()
            current = (
                normalize_set(name, sets[name]) if name in sets
                else {"kind": kind or "table", "description": "", "columns": [], "rows": []}
            )
            if kind and kind != current["kind"]:
                raise ValueError(f"Set {name!r} is a {current['kind']} set, not {kind}")
            merged, changes = _merge(name, current, values, description, columns, row_labels)
            clean = normalize_set(name, merged)
            sets[name] = {k: v for k, v in clean.items() if k != "name"}
            self._write(sets)
        return clean, changes

    def delete(self, name: str) -> bool:
        _check_key(name, "set name")
        with _lock:
            sets = self._read()
            if name not in sets:
                return False
            del sets[name]
            self._write(sets)
        return True

    def snapshot(self) -> dict[str, Any]:
        """Every current value as {"set.row.col": value}."""
        out = {}
        for s in self.list_sets():
            for r in s["rows"]:
                for k, v in r["values"].items():
                    out[param_key(s["name"], r["key"], k)] = v
        return out


# ── build-time view ─────────────────────────────────────────


class ParamsError(AttributeError):
    """A design read a parameter that doesn't exist."""


class _Row:
    def __init__(self, view: "ParamsView", set_name: str, row: dict):
        self._view, self._set, self._row = view, set_name, row

    def __getattr__(self, col: str) -> Any:
        if col.startswith("_"):
            raise AttributeError(col)
        return self._view._read(self._set, self._row, col)

    __getitem__ = __getattr__

    def get(self, col: str, default: Any = None) -> Any:
        try:
            return self._view._read(self._set, self._row, col)
        except ParamsError:
            return default

    @property
    def key(self) -> str:
        return self._row["key"]

    def __repr__(self) -> str:
        return f"<row {self._set}.{self._row['key']}>"


class _Set:
    def __init__(self, view: "ParamsView", data: dict):
        self._view, self._data = view, data

    def _row(self, key: str) -> dict:
        for r in self._data["rows"]:
            if r["key"] == key:
                return r
        raise ParamsError(
            f"params.{self._data['name']} has no row {key!r} "
            f"(rows: {[r['key'] for r in self._data['rows']]})"
        )

    def __getattr__(self, key: str) -> Any:
        if key.startswith("_"):
            raise AttributeError(key)
        if self._data["kind"] == "values":
            return self._view._read(self._data["name"], self._row(VALUES_ROW), key)
        return _Row(self._view, self._data["name"], self._row(key))

    __getitem__ = __getattr__

    @property
    def kind(self) -> str:
        return self._data["kind"]

    def keys(self) -> list[str]:
        if self._data["kind"] == "values":
            return [c["key"] for c in self._data["columns"]]
        return [r["key"] for r in self._data["rows"]]

    def rows(self) -> list[_Row]:
        return [_Row(self._view, self._data["name"], r) for r in self._data["rows"]]

    def __iter__(self):
        return iter(self.rows())

    def __repr__(self) -> str:
        return f"<params.{self._data['name']} {self.keys()}>"


class ParamsView:
    """``params`` inside a build: reads values and records every read."""

    def __init__(self, sets: list[dict]):
        self._sets = {s["name"]: s for s in sets}
        self.used: dict[str, Any] = {}

    @classmethod
    def recorded(cls, params_used: dict) -> "ParamsView":
        """Only what a version read when it was made, whatever became of
        its sets since, so it rebuilds the same."""
        sets: dict[str, dict] = {}
        for key, value in params_used.items():
            set_name, *row, col = key.split(".")
            s = sets.setdefault(set_name, {
                "name": set_name, "kind": "table" if row else "values", "columns": [], "rows": {},
            })
            rkey = row[0] if row else VALUES_ROW
            s["rows"].setdefault(rkey, {"key": rkey, "values": {}})["values"][col] = value
            if col not in [c["key"] for c in s["columns"]]:
                s["columns"].append({"key": col})
        return cls([{**s, "rows": list(s["rows"].values())} for s in sets.values()])

    def row_or_empty(self, set_name: str, key: str) -> _Row:
        """A version's variant row, even when its code read nothing in it."""
        rows = self._sets.get(set_name, {}).get("rows", [])
        row = next((r for r in rows if r["key"] == key), {"key": key, "values": {}})
        return _Row(self, set_name, row)

    def _read(self, set_name: str, row: dict, col: str) -> Any:
        key = param_key(set_name, row["key"], col)
        if col not in row["values"]:
            raise ParamsError(f"params: {key} is not set")
        self.used[key] = row["values"][col]
        return row["values"][col]

    def __getattr__(self, name: str) -> _Set:
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in self._sets:
            raise ParamsError(f"No parameter set {name!r} (sets: {sorted(self._sets)})")
        return _Set(self, self._sets[name])

    __getitem__ = __getattr__

    def __repr__(self) -> str:
        return f"<params {sorted(self._sets)}>"


def stale_keys(params_used: Optional[dict], current: dict) -> list[str]:
    """Keys a version read whose value has since changed or vanished."""
    if not params_used:
        return []
    return sorted(k for k, v in params_used.items() if current.get(k, object()) != v)
