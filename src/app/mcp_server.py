"""Minimal local MCP server (stdio). Run: python -m app.mcp_server  (or: make mcp)

Add a tool: write a function, decorate it with @mcp.tool(), give it type hints and a
docstring (the docstring is what the agent sees). Mark it read-only if it changes nothing.
"""

from __future__ import annotations

from datetime import datetime, timezone

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .config import load_config

mcp = MCPServer("app")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_status() -> dict:
    """Report what is in the project's data/ folder: file count, total size and each file."""
    config = load_config()
    data_dir = config.path("data")
    files = []
    if data_dir.is_dir():
        for path in sorted(p for p in data_dir.rglob("*") if p.is_file()):
            if path.name.startswith("."):
                continue
            stat = path.stat()
            files.append(
                {
                    "path": path.relative_to(data_dir).as_posix(),
                    "bytes": stat.st_size,
                    "modified": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(
                        timespec="seconds"
                    ),
                }
            )
    return {
        "data_dir": str(data_dir),
        "file_count": len(files),
        "total_bytes": sum(f["bytes"] for f in files),
        "files": files,
    }


def main() -> None:
    mcp.run()  # stdio transport


if __name__ == "__main__":
    main()
