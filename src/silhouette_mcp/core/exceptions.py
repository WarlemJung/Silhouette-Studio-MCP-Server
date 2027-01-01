"""MCP SDK v1 exceptions and tool annotation helper."""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

# Kept as a compatibility export; the supported SDK line is MCP v1.
_MCP_V2 = False


class SilhouetteValueError(ValueError, ToolError):
    """Domain validation error, also reported as an MCP tool error."""


class SilhouetteRuntimeError(RuntimeError, ToolError):
    """Expected runtime error, also reported as an MCP tool error."""


def _ann(
    *,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
    open_world: bool = False,
) -> Any:
    """Build MCP ToolAnnotations using the SDK v1 protocol field names."""
    return ToolAnnotations(
        readOnlyHint=read_only,
        destructiveHint=destructive,
        idempotentHint=idempotent,
        openWorldHint=open_world,
    )
