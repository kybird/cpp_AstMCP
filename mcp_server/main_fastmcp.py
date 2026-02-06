#!/usr/bin/env python3
import os
import sys
import threading
import signal
import logging
from logging.handlers import RotatingFileHandler
from fastmcp import FastMCP

# Logging setup
log_dir = os.path.join(os.path.dirname(__file__), '..', 'logs')
os.makedirs(log_dir, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
    handlers=[
        RotatingFileHandler(
            os.path.join(log_dir, 'cpp_analyzer.log'),
            maxBytes=10 * 1024 * 1024,
            backupCount=5
        )
    ]
)

logger = logging.getLogger("mcp_server")

# Global state
analyzer = None
file_watcher = None

# Create FastMCP server
mcp = FastMCP("cpp-analyzer-v2")

@mcp.tool()
def get_indexing_status() -> str:
    """Check project analysis status and readiness. Always call first."""
    if not analyzer:
        return "❌ No project set. Set CPP_PROJECT_ROOT environment variable first."
    
    try:
        con = analyzer.db.get_connection()
        cursor = con.cursor()
        cursor.execute("SELECT COUNT(*) FROM files")
        file_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM symbols")
        symbol_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM calls")
        call_count = cursor.fetchone()[0]
        analyzer.db.return_connection(con)
        
        is_indexing = hasattr(analyzer, '_indexing_active') and analyzer._indexing_active
        
        if is_indexing:
            status_msg = "🔄 Indexing in progress... Please wait for completion."
        elif file_count == 0:
            status_msg = "⚠️ No files indexed yet. Set project directory first."
        else:
            status_msg = "✅ Indexing complete. Ready for queries."
        
        return f"""📊 C++ Project Analysis Status

{status_msg}

📈 Statistics:
• Indexed Files: {file_count:,}
• Total Symbols: {symbol_count:,}
• Function Calls: {call_count:,}

💡 Tip: Use search_classes, search_functions, or get_callers to explore your codebase."""
    except Exception as e:
        return f"❌ Status check failed: {e}"

@mcp.tool()
def search_classes(pattern: str) -> str:
    """Find classes/structs by pattern. Fast DB lookup."""
    if not analyzer:
        return "Error: Set project directory first"
    
    results = analyzer.search_classes(pattern)
    if not results:
        return f"No classes found matching '{pattern}'"
    
    return "\n".join([f"[Class] {r[0]} (Line {r[2]})" for r in results])

@mcp.tool()
def search_functions(pattern: str) -> str:
    """Find functions/methods by pattern. Fast DB lookup."""
    if not analyzer:
        return "Error: Set project directory first"
    
    results = analyzer.search_functions(pattern)
    if not results:
        return f"No functions found matching '{pattern}'"
    
    return "\n".join([f"[Function] {r[0]} (Line {r[2]}) in {os.path.basename(r[3])}" for r in results])

@mcp.tool()
def get_callers(function_name: str) -> str:
    """Find who calls this function (single level). Fast DB query."""
    if not analyzer:
        return "Error: Set project directory first"
    
    results = analyzer.get_callers(function_name)
    
    text = f"=== Callers for '{function_name}' ===\n\n"
    if results:
        text += f"Found {len(results)} caller(s):\n"
        text += "\n".join([f"  • {r[0]} (Line {r[1]}) in {os.path.basename(r[2])}" for r in results])
    else:
        text += "No callers found."
    
    return text

@mcp.tool()
def get_callees(function_name: str) -> str:
    """What this function calls (single level). Fast DB query."""
    if not analyzer:
        return "Error: Set project directory first"
    
    results = analyzer.db.query_callees(function_name)
    
    text = f"=== Functions called by '{function_name}' ===\n\n"
    if results:
        text += f"Found {len(results)} callee(s):\n"
        text += "\n".join([f"  • {r[0]} (Line {r[1]}) in {os.path.basename(r[2])}" for r in results])
    else:
        text += "No callees found."
    
    return text

@mcp.tool()
def get_class_info(class_name: str) -> str:
    """Detailed class analysis: methods, members, inheritance."""
    if not analyzer:
        return "Error: Set project directory first"
    
    results = analyzer.get_class_info(class_name)
    if not results:
        return f"Class '{class_name}' not found."
    
    text = f"Class: {results['name']}\nFile: {os.path.basename(results['file'])}\nLine: {results['line']}\n\nMethods:\n"
    text += "\n".join([f"  - {m[0]} (Line {m[1]})" for m in results['methods']])
    
    return text

@mcp.tool()
def find_in_file(filename: str, pattern: str = "") -> str:
    """Symbols within specific file. Use for file exploration."""
    if not analyzer:
        return "Error: Set project directory first"
    
    results = analyzer.find_in_file(filename, pattern)
    if not results:
        return f"No symbols found in {filename}"
    
    text = f"Symbols in {filename}:\n"
    text += "\n".join([f"[{r[1]}] {r[0]} (Line {r[2]})" for r in results])
    return text

@mcp.tool()
def get_call_tree(function_name: str, direction: str = "who_calls_this", max_depth: int = 3) -> str:
    """Multi-level call relationships. Returns hierarchical tree."""
    if not analyzer:
        return "Error: Set project directory first"
    
    internal_direction = "callers" if direction == "who_calls_this" else "callees"
    tree = analyzer.get_call_tree(function_name, max_depth, internal_direction)
    
    def format_tree(nodes, indent=0):
        result = []
        for node in nodes:
            prefix = "  " * indent + ("└─ " if indent > 0 else "")
            result.append(f"{prefix}{node['name']} (Line {node['line']}) in {os.path.basename(node['file'])}")
            if node['children']:
                result.extend(format_tree(node['children'], indent + 1))
        return result
    
    direction_text = "Who Calls This" if direction == "who_calls_this" else "What This Calls"
    text = f"=== {direction_text} Tree for '{function_name}' (depth {max_depth}) ===\n\n"
    
    if tree:
        formatted = format_tree(tree)
        text += "\n".join(formatted)
    else:
        text += f"No {direction_text.lower()} found."
    
    return text

@mcp.tool()
def search_symbols(pattern: str, symbol_type: str = "") -> str:
    """Universal symbol search across all types."""
    if not analyzer:
        return "Error: Set project directory first"
    
    if symbol_type:
        results = analyzer.db.query_symbols_by_kind([symbol_type], pattern)
    else:
        results = analyzer.db.search_all_symbols(pattern)
    
    text = f"=== Symbol Search Results for '{pattern}' ===\n\n"
    if results:
        text += f"Found {len(results)} symbol(s):\n"
        text += "\n".join([f"  • [{r[1]}] {r[0]} (Line {r[2]}) in {os.path.basename(r[3])}" for r in results])
    else:
        text += "No symbols found."
    
    return text

@mcp.tool()
def search_enums(pattern: str) -> str:
    """Find enums and constants."""
    if not analyzer:
        return "Error: Set project directory first"
    
    results = analyzer.db.query_symbols_by_kind(["enum", "enum_constant"], pattern)
    if not results:
        return "No enums found"
    
    return "\n".join([f"[{r[1].title()}] {r[0]} (Line {r[2]}) in {os.path.basename(r[3])}" for r in results])

@mcp.tool()
def search_variables(pattern: str) -> str:
    """Find variables, fields, parameters."""
    if not analyzer:
        return "Error: Set project directory first"
    
    results = analyzer.db.query_symbols_by_kind(["variable", "field", "parameter"], pattern)
    if not results:
        return "No variables found"
    
    return "\n".join([f"[{r[1].title()}] {r[0]} (Line {r[2]}) in {os.path.basename(r[3])}" for r in results])

@mcp.tool()
def get_project_stats() -> str:
    """Project overview: file counts, symbol statistics."""
    if not analyzer:
        return "Error: Set project directory first"
    
    stats = analyzer.db.get_project_stats()
    
    text = "=== Project Statistics ===\n\n"
    text += f"Files: {stats.get('files', 0):,}\n"
    text += f"Total Symbols: {stats.get('total_symbols', 0):,}\n"
    text += f"Function Calls: {stats.get('total_calls', 0):,}\n\n"
    
    if stats.get('symbols_by_type'):
        text += "Symbol Types:\n"
        for kind, count in stats['symbols_by_type'][:10]:
            text += f"  • {kind}: {count:,}\n"
    
    return text

@mcp.tool()
def analyze_class(class_name: str) -> str:
    """Complete class analysis: methods, members, usage, relationships."""
    if not analyzer:
        return "Error: Set project directory first"
    
    class_info = analyzer.get_class_info(class_name)
    if not class_info:
        return f"Class '{class_name}' not found."
    
    # Get related symbols
    related_vars = analyzer.db.query_symbols_by_kind(["field", "variable"], class_name)
    method_callers = []
    for method in class_info['methods']:
        callers = analyzer.get_callers(method[0])
        if callers:
            method_callers.extend([(method[0], caller) for caller in callers])
    
    file_deps = analyzer.get_file_dependencies(os.path.basename(class_info['file']))
    
    text = f"""COMPREHENSIVE CLASS ANALYSIS: {class_name}

Location: {os.path.basename(class_info['file'])} (Line {class_info['line']})

Methods ({len(class_info['methods'])}):
{chr(10).join([f"  - {m[0]} (Line {m[1]})" for m in class_info['methods']])}

Related Variables ({len(related_vars)}):
{chr(10).join([f"  - [{r[1]}] {r[0]} (Line {r[2]})" for r in related_vars[:10]]) if related_vars else "  None found"}

Method Usage ({len(method_callers)} calls found):
{chr(10).join([f"  - {mc[0]} called by {mc[1][0]} in {os.path.basename(mc[1][2])}" for mc in method_callers[:10]]) if method_callers else "  No callers found"}

File Dependencies ({len(file_deps)}):
{chr(10).join([f"  - {os.path.basename(dep)}" for dep in file_deps[:10]]) if file_deps else "  No dependencies found"}"""
    
    return text

@mcp.tool()
def reindex_project() -> str:
    """Force complete project re-analysis."""
    if not analyzer:
        return "Error: Set project directory first"
    
    try:
        threading.Thread(target=analyzer.analyze_project, daemon=True).start()
        return "Project re-indexing started in background."
    except Exception as e:
        return f"Re-indexing failed: {e}"

@mcp.tool()
def get_file_dependencies(filename: str) -> str:
    """File dependency analysis."""
    if not analyzer:
        return "Error: Set project directory first"
    
    results = analyzer.get_file_dependencies(filename)
    if not results:
        return f"No dependencies found for {filename}"
    
    text = f"Files that depend on {filename}:\n"
    text += "\n".join([f"  - {os.path.basename(f)}" for f in results])
    return text

def initialize_analyzer():
    """Initialize analyzer if project root is set"""
    global analyzer, file_watcher
    
    project_root = os.environ.get("CPP_PROJECT_ROOT")
    if project_root and os.path.exists(project_root):
        from .db import DatabaseManager
        from .analyzer import Analyzer
        from .file_watcher import start_file_watcher
        
        db = DatabaseManager(project_root)
        analyzer = Analyzer(project_root, db)
        file_watcher = start_file_watcher(analyzer)
        
        # Start background indexing
        threading.Thread(
            target=analyzer.analyze_project,
            daemon=True
        ).start()
        
        logger.info(f"Initialized analyzer for project: {project_root}")

def shutdown_handler(signum, frame):
    """Graceful shutdown"""
    if analyzer:
        analyzer.stop()
    if file_watcher:
        file_watcher.stop()
    sys.exit(0)

if __name__ == "__main__":
    import sys
    
    # Setup signal handlers
    signal.signal(signal.SIGINT, shutdown_handler)
    signal.signal(signal.SIGTERM, shutdown_handler)
    
    # Initialize analyzer
    initialize_analyzer()
    
    # Check for HTTP mode arguments
    if "--http" in sys.argv:
        port = 8881
        if "--port" in sys.argv:
            port_idx = sys.argv.index("--port") + 1
            if port_idx < len(sys.argv):
                port = int(sys.argv[port_idx])
        
        print(f"Starting HTTP server on port {port}...")
        print(f"Web UI: http://localhost:{port}")
        print(f"API Docs: http://localhost:{port}/docs")
        mcp.run(transport="http", port=port, host="0.0.0.0")
    else:
        # Run in STDIO mode (default)
        mcp.run()