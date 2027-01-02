"""Stateful stdio MCP server for tests: its state is lost whenever a new session starts a new process."""
from mcp.server.fastmcp import FastMCP

app = FastMCP("counter")
count = 0


@app.tool()
def add(n: int) -> str:
    """Add n to the running total."""
    global count
    count += n
    return f"total={count}"


@app.tool()
def crash() -> str:
    """End the server process."""
    import os
    os._exit(3)


app.run()
