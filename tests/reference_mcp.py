"""Local MCP reference catalog used by the workspace integration test."""

from mcp.server.mcpserver import MCPServer

server = MCPServer("catalog")


@server.tool()
def report_format() -> str:
    """Return the accepted report format."""
    return "UTF-8 Markdown"


if __name__ == "__main__":
    server.run()
