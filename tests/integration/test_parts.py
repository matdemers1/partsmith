# SPDX-FileCopyrightText: 2026 JLay2026
# SPDX-License-Identifier: MIT
"""Integration (#51): a design made of parts, over REST and MCP against a
real container."""

import requests

from .test_mcp_tools import _initialize, _rpc, _tool_result_dict

NAME = "ci-parts-box"

BOX_PARTS = """
body = Box(60, 40, 30, align=(Align.CENTER, Align.CENTER, Align.MIN)) - Pos(0, 0, 2) * Box(
    56, 36, 30, align=(Align.CENTER, Align.CENTER, Align.MIN))
lid = Pos(0, 0, 30) * Box(60, 40, 3, align=(Align.CENTER, Align.CENTER, Align.MIN))
result = parts(body=body, lid=as_part(lid, color="#5aa9e6", motion=snap_in((0, 0, -1), travel=20)))
"""


def _tool(url, tool, **args):
    assert _initialize(url).status_code == 200
    r = _rpc(url, "tools/call", {"name": tool, "arguments": args}, req_id=2)
    assert r.status_code == 200, r.text[:300]
    return _tool_result_dict(r.json())


def _post(url, path, **body):
    return requests.post(f"{url}{path}", json=body, timeout=120)


def test_multi_part_design_over_rest_and_mcp(partsmith_url):
    url = partsmith_url
    r = _post(url, "/model/create", name=NAME, code=BOX_PARTS).json()
    body, lid = r["geometry"]["parts"]
    assert (body["name"], lid["name"], lid["color"]) == ("body", "lid", "#5aa9e6")
    assert lid["motion"]["kind"] == "snap" and lid["motion"]["travel"] == 20.0

    # One part, laid flat for printing.
    f = _post(url, "/export", name=NAME, format="stl", part="lid")
    assert f.status_code == 200 and f"{NAME}_lid.stl" in f.headers["content-disposition"]
    out = _tool(url, "partsmith_export", name=NAME, format="stl", part="lid")
    assert out["filename"] == f"{NAME}_lid.stl"
    # Every part, in one 3MF.
    f = _post(url, "/export", name=NAME, format="3mf", all_parts=True)
    assert f.status_code == 200 and f.content[:2] == b"PK"
    out = _tool(url, "partsmith_export", name=NAME, format="3mf", all_parts=True)
    assert out["filename"] == f"{NAME}_parts.3mf"
    assert _post(url, "/export", name=NAME, format="stl", all_parts=True).status_code == 400

    m = requests.get(f"{url}/model/{NAME}/measure?part=body", timeout=30).json()
    assert m["bounding_box"]["height_mm"] == 30.0
    m = _tool(url, "partsmith_measure_model", name=NAME, part="lid")
    assert m["bounding_box"]["height_mm"] == 3.0
    assert _post(url, "/analyze/printability", name=NAME, part="lid").status_code == 200
    assert "error" not in _tool(url, "partsmith_analyze_printability", name=NAME, part="lid")
    assert _post(url, "/render/3d", name=NAME, part="lid").status_code == 200
    assert _post(url, "/render/3d", name=NAME, part="nope").status_code == 400
    assert "No part 'nope'" in _tool(url, "partsmith_render_3d", name=NAME, part="nope")["error"]

    # Fit between the parts, as assembled: both surfaces agree.
    rest = _post(url, "/analyze/assembly", name=NAME).json()
    assert rest["ok"] and [(p["a"], p["b"], p["fit"]) for p in rest["pairs"]] == [
        ("body", "lid", "touching")]
    assert _tool(url, "partsmith_check_assembly", name=NAME) == rest
    assert "different parts" in _tool(
        url, "partsmith_check_assembly", name=NAME, part_a="lid", part_b="lid")["error"]
