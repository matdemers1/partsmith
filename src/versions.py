# SPDX-FileCopyrightText: 2026 JLay2026
# SPDX-License-Identifier: MIT
"""
Every build a version (#51), shared by the REST routes and the MCP tools
so both behave the same (REST/MCP parity).

``run`` builds code and, when autosave is on (``PARTSMITH_AUTOSAVE=1``, or
``save=True`` for one call), keeps each successful build as the next
version of the design, with a one-line message, who made it and the
version it came from. Off by default.

Builds see the design's own parameters (``params``, see params_store);
a version records the values it read, and loads with them.
"""

from __future__ import annotations

import os
from typing import Optional, Union

from .cad_engine import CADEngine
from .design_store import DesignMetadata, DesignStore, versioned_name_warning
from .params_store import ParamsError, ParamsStore, ParamsView, stale_keys
from .safe_paths import is_valid_name

# execute_code's default name: a scratch pad, never kept as a design.
UNSAVED_NAMES = frozenset(("default",))


def autosave_default() -> bool:
    return os.environ.get("PARTSMITH_AUTOSAVE", "0").strip().lower() in ("1", "true", "yes", "on")


class Versions:
    def __init__(self, engine: CADEngine, store: DesignStore):
        self.engine = engine
        self.store = store

    def _latest(self, name: str) -> tuple[Optional[str], Optional[DesignMetadata]]:
        try:
            return self.store.load(name)
        except (FileNotFoundError, ValueError):
            return None, None

    def _params(self, name: str, for_write: bool = False) -> ParamsStore:
        return ParamsStore(self.store.params_path(name, for_write=for_write))

    def _build(
        self,
        code: str,
        name: str,
        variant_set: Optional[str],
        variant: Optional[str],
        recorded: Optional[dict] = None,
    ) -> dict:
        """execute_code with the design's parameters in scope: its current
        values, or the ones a version ``recorded``."""
        if not is_valid_name(name):
            return self.engine.execute_code(code, name)  # says what's wrong
        try:
            if recorded is None:
                view = ParamsView(self._params(name).list_sets())
            else:
                view = ParamsView.recorded(recorded)
            row = None
            if variant_set and recorded is not None:
                row = view.row_or_empty(variant_set, variant)
            elif variant_set:
                table = view[variant_set]
                keys = table.keys()
                if not keys or table.kind != "table":
                    raise ParamsError(f"params.{variant_set} is not a table with rows")
                variant = variant or keys[0]
                row = table[variant]
            elif variant:
                raise ValueError("variant needs variant_set (the table it is a row of)")
        except (ParamsError, ValueError) as e:
            return {"success": False, "stdout": "", "error": str(e), "geometry": None}

        result = self.engine.execute_code(
            code, name, inject={"params": view, "variant": variant, "row": row},
        )
        if view.used:
            result["params_used"] = view.used
        if variant_set:
            result["variant_set"], result["variant"] = variant_set, variant
        return result

    @staticmethod
    def built_with(result: dict) -> dict:
        """What a build's version records about its parameters."""
        return {k: result.get(k) for k in ("params_used", "variant_set", "variant")}

    def load(self, code: str, name: str, meta: DesignMetadata) -> dict:
        """Build a saved version with the values it was made with."""
        # A version saved before #51, or whose build failed, recorded no
        # full set of values: use today's.
        recorded = (meta.params_used or {}) if meta.geometry and (
            meta.params_used or meta.variant_set) else None
        return self._build(code, name, meta.variant_set, meta.variant, recorded=recorded)

    def run(
        self,
        code: str,
        name: str,
        message: str = "",
        via: str = "",
        save: Optional[bool] = None,
        variant_set: Optional[str] = None,
        variant: Optional[str] = None,
    ) -> dict:
        """Build code as model ``name``; with autosave, keep it as a version.

        The result is execute_code's, plus ``params_used`` when the code
        read parameters, ``version`` when the build is on disk and
        ``version_note`` when a requested save kept nothing new.
        ``save=None`` follows PARTSMITH_AUTOSAVE. ``variant_set`` defaults
        to the latest version's, so a design built per printer stays that
        way without the caller repeating it.
        """
        if variant_set is None and is_valid_name(name):
            _, latest = self._latest(name)
            # Unless its table was deleted: that must not block every build.
            if latest and latest.variant_set and self._params(name).has(latest.variant_set):
                variant_set = latest.variant_set
        result = self._build(code, name, variant_set, variant)
        if not (autosave_default() if save is None else save):
            return result
        if name in UNSAVED_NAMES:
            result["version_note"] = (
                f"Not saved as a version: '{name}' is a scratch name. Give the "
                "model a real name to keep its history."
            )
            return result
        if not (result["success"] and result["geometry"]):
            result["version_note"] = "Not saved: the build failed or made no shape."
            return result

        # One save at a time, so two builds can't pick the same number.
        with self.store.lock:
            latest_code, latest = self._latest(name)
            made_with = self.built_with(result)
            if latest is not None and latest_code == code and made_with == {
                k: getattr(latest, k) for k in made_with
            }:
                result["version"] = latest.version
                result["version_note"] = "Unchanged from the latest version; nothing new saved."
                return result
            try:
                meta = self.save(
                    name, code, message=message, via=via, geometry=result["geometry"],
                    description=latest.description if latest else "", **made_with,
                )
            except OSError as e:
                # The model is built and loaded; only keeping it failed.
                result["version_note"] = (
                    f"Not saved: {e}. Check that {self.store.designs_dir} is "
                    "writable by uid 1000."
                )
                return result
        result["version"] = meta.version
        warning = versioned_name_warning(self.store, name)
        if warning:
            result["warning"] = warning
        return result

    def save(
        self,
        name: str,
        code: str,
        message: str = "",
        via: str = "",
        version: Union[int, str] = "auto",
        **fields,
    ) -> DesignMetadata:
        """DesignStore.save with provenance. The parent is the version
        before this one: the latest, or for an explicit ``version`` slot
        the newest one below it. One save at a time, so two can't pick
        the same number."""
        with self.store.lock:
            below = [
                v for v in self.store.list_versions(name)
                if not isinstance(version, int) or v < version
            ]
            return self.store.save(
                name, code, version=version, message=(message or "").strip()[:300], via=via,
                parent=below[-1] if below else None, **fields,
            )

    def history(self, name: str) -> list[dict]:
        """Every version's metadata, oldest first, without its source.
        ``stale_params``: values it read that have changed since."""
        current = self._params(name).snapshot()
        out = []
        for meta in self.store.history(name):
            d = meta.to_dict()
            if meta.params_used:
                d["stale_params"] = stale_keys(meta.params_used, current)
            out.append(d)
        return out

    # ── parameters ────────────────────────────────────────────

    def list_params(self, name: str, set_name: Optional[str] = None) -> dict:
        params = self._params(name)
        return {
            "name": name, "sets": [params.get(set_name)] if set_name else params.list_sets(),
        }

    def set_params(
        self, name: str, set_name: str, values: dict, rebuild: bool = True, via: str = "",
        **about,
    ) -> dict:
        """Merge values into one of a design's sets and, when the latest
        version read a changed value, rebuild it as the next version
        (``rebuild=False`` leaves it marked out of date)."""
        with self.store.lock:  # not while a save migrates the same folder
            params = self._params(name, for_write=True)
            saved, changes = params.set_values(set_name, values, **about)
        _, latest = self._latest(name)
        read = (latest.params_used if latest else None) or {}
        hit = sorted(c["key"] for c in changes if c["key"] in read)
        out = {"set": saved, "changes": changes, "affects_latest": hit}
        if rebuild and hit:
            out["rebuilt"] = self.rebuild(name, via=via)
        return out

    def delete_params(self, name: str, set_name: str) -> bool:
        return self._params(name).delete(set_name)

    def rebuild(self, name: str, message: str = "", via: str = "") -> dict:
        """Build the latest source with today's values and keep it as the
        next version, whatever the autosave setting."""
        code, meta = self.store.load(name)
        if not message:
            current = self._params(name).snapshot()
            changed = stale_keys(meta.params_used, current)
            message = "Parameters changed: " + ", ".join(
                f"{k} {meta.params_used[k]}→{current.get(k)}" for k in changed
            ) if changed else "Rebuilt with current parameters"
        return self.run(
            code, name, message=message, via=via, save=True,
            variant_set=meta.variant_set, variant=meta.variant,
        )
