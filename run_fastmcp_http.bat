@echo off
echo Starting C++ MCP Server (fastMCP HTTP)...

set CPP_PROJECT_ROOT=c:\Project\ToyServer2

REM Activate virtual environment
call .venv\Scripts\activate

REM Run fastMCP server in HTTP mode
echo Running in HTTP mode on port 8881...
python -m mcp_server.main_fastmcp --http --port 8881

pause