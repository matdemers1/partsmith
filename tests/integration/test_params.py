# SPDX-FileCopyrightText: 2026 JLay2026
# SPDX-License-Identifier: MIT
"""Integration (#51): a design's parameters and variants, over REST and MCP
against a real container."""

import requests

from .test_mcp_tools import _initialize, _rpc, _tool_result_dict

NAME = "ci-params-chute"
CHUTE = """
w, d, h = row.w, row.d, params.fit.wall * 20
result = Box(w, d, h) - Box(w - 2 * params.fit.wall, d - 2 * params.fit.wall, h + 2)
"""


def _tool(url, tool, **args):
    assert _initialize(url).status_code == 200
    r = _rpc(url, "tools/call", {"name": tool, "arguments": args}, req_id=2)
    assert r.status_code == 200, r.text[:300]
    return _tool_result_dict(r.json())


def _req(url, method, path, **body):
    r = requests.request(method, f"{url}/design/{NAME}{path}", json=body or None, timeout=60)
    assert r.status_code < 400, f"{method} {path}: {r.status_code} {r.text[:400]}"
    return r.json()


def _width(result):
    assert result["success"], result["error"]
    return result["geometry"]["bounding_box"]["size"][0]


def test_params_and_variants_over_rest_and_mcp(partsmith_url):
    url = partsmith_url
    requests.delete(f"{url}/design/{NAME}", timeout=30)
    try:
        # Set before the first build: one set over REST, one over MCP.
        _req(url, "PATCH", "/params/printers",
             values={"h2s": {"w": 60, "d": 40}, "x1c": {"w": 50, "d": 30}})
        out = _tool(url, "partsmith_set_params", name=NAME, set_name="fit",
                    values={"wall": 2}, kind="values")
        assert out["changes"] == [{"key": "fit.wall", "old": None, "new": 2}]
        # A delete that finds no version leaves them alone.
        assert requests.delete(f"{url}/design/{NAME}?version=1", timeout=30).status_code == 404
        sets = _tool(url, "partsmith_list_params", name=NAME)
        assert sets == _req(url, "GET", "/params") and len(sets["sets"]) == 2

        r = requests.post(f"{url}/model/create", json={
            "name": NAME, "code": CHUTE, "save": True, "variant_set": "printers"}, timeout=60)
        assert r.json()["variant"] == "h2s" and _width(r.json()) == 60.0
        # Over MCP; the variant set carries over.
        r = _tool(url, "partsmith_modify_model", name=NAME, code=CHUTE, variant="x1c", save=True)
        assert r["version"] == 2 and _width(r) == 50.0

        out = _req(url, "PATCH", "/params/printers", values={"x1c": {"w": 54}})
        assert out["rebuilt"]["version"] == 3 and _width(out["rebuilt"]) == 54.0
        out = _tool(url, "partsmith_set_params", name=NAME, set_name="printers",
                    values={"x1c": {"w": 55}}, rebuild=False)
        assert out["affects_latest"] == ["printers.x1c.w"] and "rebuilt" not in out
        history = _tool(url, "partsmith_list_versions", name=NAME)["history"]
        assert history[-1]["stale_params"] == ["printers.x1c.w"]
        assert "50→54" in history[-1]["message"]
        assert _width(_tool(url, "partsmith_rebuild_design", name=NAME)) == 55.0

        # Old versions load as they were made, on both surfaces, even
        # after the table is gone.
        assert _tool(url, "partsmith_delete_params", name=NAME, set_name="printers")["deleted"]
        assert _width(_req(url, "POST", "/load?version=1")) == 60.0
        assert _width(_tool(url, "partsmith_load_design", name=NAME, version=3)) == 54.0
        assert requests.delete(f"{url}/design/{NAME}/params/printers",
                               timeout=30).status_code == 404
    finally:
        requests.delete(f"{url}/design/{NAME}", timeout=30)
