# SPDX-FileCopyrightText: 2026 JLay2026
# SPDX-License-Identifier: MIT
"""Every build a version, with provenance (#51). A stand-in engine, so no
CAD stack is needed."""

import json
import threading
from pathlib import Path

import pytest


class FakeEngine:
    """Runs code; "shape" is whatever `result` is."""

    def execute_code(self, code, name="default", inject=None):
        ns = dict(inject or {})
        try:
            exec(code, ns)
        except Exception as e:
            return {"success": False, "stdout": "", "error": str(e), "geometry": None}
        shape = ns.get("result")
        geometry = {"volume_mm3": shape} if shape is not None else None
        return {"success": True, "stdout": "", "error": None, "geometry": geometry}


@pytest.fixture
def versions(tmp_path: Path, monkeypatch):
    from src.design_store import DesignStore
    from src.versions import Versions

    monkeypatch.delenv("PARTSMITH_AUTOSAVE", raising=False)
    return Versions(FakeEngine(), DesignStore(tmp_path))


def test_off_by_default_changes_nothing(versions):
    r = versions.run("result = 1", "box")
    assert r == versions.engine.execute_code("result = 1", "box")
    assert versions.store.list_versions("box") == []


def test_every_build_is_a_version_with_provenance(versions, monkeypatch):
    monkeypatch.setenv("PARTSMITH_AUTOSAVE", "1")
    r1 = versions.run("result = 1", "box", message=" first ", via="mcp")
    r2 = versions.run("result = 2", "box", message="taller", via="rest")
    assert (r1["version"], r2["version"]) == (1, 2)
    h = versions.history("box")
    assert [(x["message"], x["via"], x["parent"]) for x in h] == [
        ("first", "mcp", None), ("taller", "rest", 1)]
    assert h[1]["geometry"] == {"volume_mm3": 2}

    # save=False wins over the environment.
    assert "version" not in versions.run("result = 3", "box", save=False)
    assert versions.store.list_versions("box") == [1, 2]


def test_what_is_not_saved_says_why(versions):
    versions.run("result = 1", "box", save=True)
    same = versions.run("result = 1", "box", message="again", save=True)
    assert same["version"] == 1 and "Unchanged" in same["version_note"]
    scratch = versions.run("result = 1", "default", save=True)
    assert "version" not in scratch and "scratch" in scratch["version_note"]
    failed = versions.run("raise ValueError('nope')", "box", save=True)
    assert "version" not in failed and "build failed" in failed["version_note"]
    empty = versions.run("x = 1", "box", save=True)
    assert "version" not in empty and "no shape" in empty["version_note"]
    assert versions.store.list_versions("box") == [1]


def test_a_failed_write_keeps_the_build(versions, monkeypatch):
    def full(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(versions.store, "save", full)
    r = versions.run("result = 1", "box", save=True)
    assert r["success"] and "version" not in r and "disk full" in r["version_note"]


def test_a_version_in_the_name_is_flagged(versions):
    assert "bracket" in versions.run("result = 1", "bracket_v2", save=True)["warning"]


def test_parent_of_an_overwritten_slot_is_the_one_below(versions):
    for i in (1, 2, 3):
        versions.save("box", f"v{i}")
    assert versions.save("box", "v2 fixed", version=2).parent == 1
    assert versions.save("box", "v1 fixed", version=1).parent is None
    assert versions.save("box", "v4").parent == 3


def test_saves_at_once_get_their_own_numbers(versions):
    threads = [
        threading.Thread(target=versions.run, args=(f"result = {i}", "box"), kwargs={"save": True})
        for i in range(1, 13)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert versions.store.list_versions("box") == list(range(1, 13))
    codes = {versions.store.load("box", version=v)[0] for v in range(1, 13)}
    assert len(codes) == 12
    assert [h["parent"] for h in versions.history("box")] == [None, *range(1, 12)]


def test_old_sidecars_load_without_provenance(versions):
    versions.save("box", "v1")
    side = versions.store.designs_dir / "box" / "v1.json"
    old = {k: v for k, v in json.loads(side.read_text()).items()
           if k not in ("message", "via", "parent")}
    side.write_text(json.dumps(old))
    h = versions.history("box")[0]
    assert (h["message"], h["via"], h["parent"]) == ("", "", None)


def test_designs_dir_can_leave_the_workspace(tmp_path: Path):
    from src.design_store import DesignStore

    s = DesignStore(tmp_path / "ws", designs_dir=tmp_path / "kept")
    s.save("box", "v1")
    assert (tmp_path / "kept" / "box" / "v1.py").exists()
    assert not (tmp_path / "ws" / "designs").exists()


# ── a design's parameters ─────────────────────────────────


@pytest.fixture
def chute(versions):
    versions.set_params("chute", "printers", {"h2s": {"w": 62}, "x1c": {"w": 54}})
    versions.set_params("chute", "fit", {"wall": 2}, kind="values")
    return versions


def _size(result):
    assert result["success"], result["error"]
    return result["geometry"]["volume_mm3"]


def test_variants_build_per_row_and_stick(chute):
    r = chute.run("result = row.w", "chute", save=True, variant_set="printers")
    assert (r["variant"], _size(r)) == ("h2s", 62)
    r = chute.run("result = row.w + 1", "chute", save=True, variant="x1c")
    assert r["variant_set"] == "printers" and _size(r) == 55
    assert "nope" in chute.run("result = 1", "chute", variant_set="nope")["error"]
    assert "not a table" in chute.run("result = 1", "chute", variant_set="fit")["error"]

    # Deleting the table doesn't leave the design unbuildable.
    assert chute.delete_params("chute", "printers")
    assert _size(chute.run("result = 1", "chute")) == 1


def test_a_changed_value_rebuilds_the_version_that_read_it(chute):
    chute.run("result = params.printers.h2s.w", "chute", save=True)
    out = chute.set_params("chute", "printers", {"h2s": {"w": 70}}, via="rest")
    assert out["affects_latest"] == ["printers.h2s.w"]
    assert out["rebuilt"]["version"] == 2 and _size(out["rebuilt"]) == 70
    last = chute.history("chute")[-1]
    assert last["message"] == "Parameters changed: printers.h2s.w 62→70"
    assert (last["via"], last["parent"]) == ("rest", 1)

    # One it didn't read changes nothing.
    out = chute.set_params("chute", "printers", {"x1c": {"w": 1}})
    assert out["affects_latest"] == [] and "rebuilt" not in out

    # rebuild=False only marks it, until asked.
    out = chute.set_params("chute", "printers", {"h2s": {"w": 80}}, rebuild=False)
    assert "rebuilt" not in out
    assert chute.history("chute")[-1]["stale_params"] == ["printers.h2s.w"]
    assert _size(chute.rebuild("chute")) == 80
    assert chute.history("chute")[-1]["stale_params"] == []


def test_a_version_loads_with_its_own_values(chute):
    code = "result = params.fit.wall * row.w"
    chute.run(code, "chute", save=True, variant_set="printers", variant="x1c")
    chute.set_params("chute", "fit", {"wall": 3}, rebuild=False)
    chute.set_params("chute", "printers", {"x1c": {"w": 1}}, rebuild=False)
    source, meta = chute.store.load("chute")
    assert _size(chute.load(source, "chute", meta)) == 108
    # Even once the sets are gone.
    assert chute.delete_params("chute", "fit") and chute.delete_params("chute", "printers")
    assert _size(chute.load(source, "chute", meta)) == 108


def test_same_code_with_new_values_is_a_new_version(chute):
    chute.run("result = params.fit.wall", "chute", save=True)
    assert "Unchanged" in chute.run("result = params.fit.wall", "chute", save=True)["version_note"]
    chute.set_params("chute", "fit", {"wall": 5}, rebuild=False)
    assert chute.run("result = params.fit.wall", "chute", save=True)["version"] == 2


def test_parameters_set_before_the_first_build_survive_a_missed_delete(chute):
    """Deleting a version that isn't there must not take the parameters
    with it (#55 review)."""
    assert chute.store.delete("chute", version=1) is False
    assert len(chute.list_params("chute")["sets"]) == 2

    # Removing the last version does; so does deleting the design.
    chute.run("result = 1", "chute", save=True)
    chute.run("result = 2", "chute", save=True)
    assert chute.store.delete("chute", version=1)
    assert len(chute.list_params("chute")["sets"]) == 2
    assert chute.store.delete("chute", version=2)
    assert not (chute.store.designs_dir / "chute").exists()


def test_parameters_on_a_flat_layout_design_keep_its_version(versions):
    (versions.store.designs_dir / "old.py").write_text("result = 7")
    versions.set_params("old", "fit", {"wall": 2}, kind="values")
    assert versions.store.list_versions("old") == [1]
    assert versions.store.load("old")[0] == "result = 7"


def test_an_invalid_name_is_the_engines_to_refuse(versions, monkeypatch):
    seen = []
    monkeypatch.setattr(versions.engine, "execute_code", lambda *a, **k: seen.append(a) or {})
    versions.run("result = 1", "../x")
    assert seen == [("result = 1", "../x")] and not list(versions.store.designs_dir.iterdir())
