@echo off
echo Starting C++ MCP Server (fastMCP)...
set CPP_PROJECT_ROOT=c:\Project\ToyServer2
REM Activate virtual environment
call .venv\Scripts\activate

REM Run fastMCP server
echo Running in STDIO mode (default)...
python -m mcp_server.main_fastmcp

pause