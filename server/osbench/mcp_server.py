"""The four agent tools as a stdio MCP server, for the Claude Code development backend.

Usage (written into an MCP config by backends/claude_code.py):
  python -m osbench.mcp_server --runtime <runtime.json> --events <events.jsonl>
"""
import argparse
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from .sandbox import Sandbox
from .tools import Databases, ToolRuntime

ap = argparse.ArgumentParser()
ap.add_argument("--runtime", type=Path, required=True)
ap.add_argument("--events", type=Path, required=True)
args = ap.parse_args()

cfg = json.loads(args.runtime.read_text())
runtime = ToolRuntime(databases=Databases(cfg["databases"]), sandbox=Sandbox(mode=cfg["sandbox"]))
worker = ThreadPoolExecutor(max_workers=1)


def _call(name, tool_args):
    r = runtime.call(name, tool_args)
    with args.events.open("a") as f:
        f.write(json.dumps({**r.event, "answer": r.answer}) + "\n")
    return r.text


async def _run(name, tool_args):
    return await asyncio.get_running_loop().run_in_executor(worker, _call, name, tool_args)


server = MCPServer(name="osb")


@server.tool(description="Execute a query (SQL or MongoDB query) on a specific database and return the result as a "
                         "list of records. For MongoDB, `query` is a JSON string with a `collection` field and "
                         "optional `filter`, `projection` and `limit` fields; or `collection` plus `pipeline` (a list "
                         "of aggregation stages) to run an aggregation instead.")
async def query_db(db_name: str, query: str) -> str:
    return await _run("query_db", {"db_name": db_name, "query": query})


@server.tool(description="List the tables or collections of a database.")
async def list_db(db_name: str) -> str:
    return await _run("list_db", {"db_name": db_name})


@server.tool(description="Run Python code in a Python 3.12 environment with pandas. Every stored result is "
                         "available as a variable named by its storage key (a list of records). Print what you "
                         "need to see.")
async def execute_python(code: str) -> str:
    return await _run("execute_python", {"code": code})


@server.tool(description="Finish and return the final answer (plain text).")
async def return_answer(answer: str) -> str:
    return await _run("return_answer", {"answer": answer})


if __name__ == "__main__":
    try:
        server.run("stdio")
    finally:
        runtime.close()
