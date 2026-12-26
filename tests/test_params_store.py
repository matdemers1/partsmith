# SPDX-FileCopyrightText: 2026 JLay2026
# SPDX-License-Identifier: MIT
"""A design's parameters (#51): storage, validation, build-time view.

Pure stdlib + tmp_path, so these run in the lightweight CI job.
"""

import threading
from pathlib import Path

import pytest


def _printers(store):
    return store.set_values(
        "printers",
        {"h2s": {"chute_w": 62, "chute_d": 38}, "x1c": {"chute_w": 54, "chute_d": 30}},
        kind="table",
        columns=[{"key": "chute_w", "unit": "mm"}],
        row_labels={"h2s": "H2S"},
    )


def test_set_values_creates_table_and_reports_changes(tmp_path: Path):
    from src.params_store import ParamsStore

    s = ParamsStore(tmp_path / "bracket" / "params.json")
    saved, changes = _printers(s)
    assert saved["kind"] == "table"
    assert [r["key"] for r in saved["rows"]] == ["h2s", "x1c"]
    assert saved["rows"][0]["label"] == "H2S"
    assert {c["key"] for c in saved["columns"]} == {"chute_w", "chute_d"}
    assert {"key": "printers.h2s.chute_w", "old": None, "new": 62} in changes

    _, changes = s.set_values("printers", {"h2s": {"chute_w": 64}})
    assert changes == [{"key": "printers.h2s.chute_w", "old": 62, "new": 64}]
    _, changes = s.set_values("printers", {"h2s": {"chute_w": 64}})
    assert changes == []
    assert (tmp_path / "bracket" / "params.json").exists()
    assert s.delete("printers") and not s.delete("printers")
    assert s.list_sets() == []


def test_values_set_keys_read_like_code(tmp_path: Path):
    from src.params_store import ParamsStore

    s = ParamsStore(tmp_path / "bracket" / "params.json")
    s.set_values("fit", {"clearance": 0.2}, kind="values")
    assert s.snapshot() == {"fit.clearance": 0.2}
    with pytest.raises(ValueError):
        s.set_values("fit", {"x": {"y": 1}}, kind="table")


@pytest.mark.parametrize(
    "name,values",
    [
        ("../escape", {"a": {"b": 1}}),
        ("ok", {"bad-row": {"b": 1}}),
        ("ok", {"a": {"b": [1, 2]}}),
        ("ok", {"a": {"b": "x" * 201}}),
        ("ok", {"a": {"b": float("nan")}}),
        ("ok", {"a": {"_hidden": 1}}),  # params.ok.a._hidden wouldn't read
        ("ok", {"a": {"rows": 3}}),  # ... and .rows is a method
    ],
)
def test_rejects_bad_names_and_values(tmp_path: Path, name, values):
    from src.params_store import ParamsStore

    with pytest.raises(ValueError):
        ParamsStore(tmp_path / "bracket" / "params.json").set_values(name, values)


def test_view_records_reads(tmp_path: Path):
    from src.params_store import ParamsError, ParamsStore, ParamsView

    s = ParamsStore(tmp_path / "bracket" / "params.json")
    _printers(s)
    s.set_values("fit", {"wall": 2.4}, kind="values")

    view = ParamsView(s.list_sets())
    assert view.printers.h2s.chute_w == 62
    assert view["printers"]["x1c"].chute_d == 30
    assert view.fit.wall == 2.4
    assert view.used == {
        "printers.h2s.chute_w": 62, "printers.x1c.chute_d": 30, "fit.wall": 2.4,
    }
    assert view.printers.keys() == ["h2s", "x1c"]
    assert view.printers.h2s.get("missing", 7) == 7

    with pytest.raises(ParamsError):
        view.nope
    with pytest.raises(ParamsError):
        view.printers.p1s
    with pytest.raises(ParamsError):
        view.printers.h2s.missing


def test_stale_keys():
    from src.params_store import stale_keys

    assert stale_keys(None, {"a": 1}) == []
    assert stale_keys({"a": 1, "b": 2}, {"a": 1, "b": 3}) == ["b"]
    assert stale_keys({"gone": 1}, {}) == ["gone"]


def test_updates_at_once_are_all_kept(tmp_path: Path, monkeypatch):
    """The read, the merge and the write are one step (#55 review): two
    calls that both read first would drop one of the changes."""
    import time

    from src.params_store import ParamsStore

    s = ParamsStore(tmp_path / "bracket" / "params.json")
    read = ParamsStore._read

    def slow_read(self):
        out = read(self)
        time.sleep(0.01)
        return out

    monkeypatch.setattr(ParamsStore, "_read", slow_read)
    threads = [
        threading.Thread(target=s.set_values, args=("fit", {f"v{i}": i}, "values"))
        for i in range(10)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert s.snapshot() == {f"fit.v{i}": i for i in range(10)}


def test_recorded_view_needs_nothing_but_the_record():
    from src.params_store import ParamsError, ParamsView

    view = ParamsView.recorded({"fit.wall": 2, "printers.h2s.w": 62, "printers.x1c.w": 54})
    assert view.fit.wall == 2 and view.printers.keys() == ["h2s", "x1c"]
    assert [r.w for r in view.printers] == [62, 54]
    with pytest.raises(ParamsError):
        view.printers.h2s.d
    assert view.row_or_empty("printers", "p1s").get("w", 7) == 7
