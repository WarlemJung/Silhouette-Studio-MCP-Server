import pytest
from silhouette_mcp import server
from mcp.shared.memory import create_connected_server_and_client_session


def _assert_ok(res):
    assert res is not None
    assert res.isError is False
    assert len(res.content) > 0


@pytest.mark.anyio
async def test_mcp_call_tool_flow():
    async with create_connected_server_and_client_session(server.mcp) as client:
        # 1. Preset list
        presets_res = await client.call_tool("silhouette_list_page_presets", {})
        _assert_ok(presets_res)

        # 2. New design
        new_res = await client.call_tool(
            "silhouette_new_design", {"name": "mcp_flow_test", "preset": "a4", "overwrite": True}
        )
        _assert_ok(new_res)

        # 3. Add rectangle
        rect_res = await client.call_tool(
            "silhouette_add_rectangle",
            {"design": "mcp_flow_test", "x_mm": 20, "y_mm": 20, "width_mm": 50, "height_mm": 30, "layer": "CUT"}
        )
        _assert_ok(rect_res)

        # 4. Add circle
        circ_res = await client.call_tool(
            "silhouette_add_circle",
            {"design": "mcp_flow_test", "cx_mm": 100, "cy_mm": 100, "radius_mm": 15, "layer": "CUT"}
        )
        _assert_ok(circ_res)

        # 5. Add score line
        line_res = await client.call_tool(
            "silhouette_add_line",
            {"design": "mcp_flow_test", "x1_mm": 20, "y1_mm": 20, "x2_mm": 70, "y2_mm": 20, "dashed": True, "layer": "SCORE"}
        )
        _assert_ok(line_res)

        # 6. Describe design
        desc_res = await client.call_tool(
            "silhouette_describe_design", {"design": "mcp_flow_test"}
        )
        _assert_ok(desc_res)

        # 7. Export
        exp_res = await client.call_tool(
            "silhouette_export", {"design": "mcp_flow_test", "formats": "dxf,svg"}
        )
        _assert_ok(exp_res)

