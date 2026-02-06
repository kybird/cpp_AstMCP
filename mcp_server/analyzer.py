import os
import sys
import logging
import hashlib
from typing import List, Set, Optional, Tuple, Dict
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
import queue
from datetime import datetime

try:
    import clang.cindex as clang
except ImportError:
    clang = None

from .db import DatabaseManager

class Analyzer:
    """
    libclang-based C++ Code Analysis.
    Manages indexing queue, library configuration, and database updates.
    """

    def __init__(self, project_root: str, db_manager: DatabaseManager):
        self.project_root = Path(project_root).resolve()
        self.db = db_manager
        self._stop_event = threading.Event()
        self.config = self._load_config()
        self._result_queue = queue.Queue(maxsize=50)
        self._indexing_active = False
        

        
        # Initialize libclang
        self._init_libclang()



    def _load_config(self):
        """Load configuration from cpp-analyzer-config.json"""
        config_path = Path(__file__).parent.parent / "cpp-analyzer-config.json"
        try:
            import json
            with open(config_path) as f:
                return json.load(f)
        except Exception as e:
            logging.warning(f"Failed to load config: {e}")
            return {"compiler_flags": [], "exclude_directories": [".git", "build"], "max_file_size_mb": 10}

    def stop(self):
        """Signals the analyzer to stop processing."""
        logging.info("Stopping analyzer...")
        self._stop_event.set()

    def analyze_project(self):
        """Scans and indexes the entire project using parallel threads."""
        self._indexing_active = True
        try:
            cpp_files = self._find_cpp_files()
            total_files = len(cpp_files)
            logging.info(f"Found {total_files} C++ files. Starting libclang indexing...")

            # Find files that need indexing and check for duplicates
            files_to_process = []
            seen_files = set()
            for f in cpp_files:
                abs_f = str(Path(f).resolve())
                if abs_f in seen_files:
                    logging.warning(f"Duplicate file found: {Path(f).name}")
                    continue
                seen_files.add(abs_f)
                if self._needs_update(f):
                    files_to_process.append(f)
            
            if files_to_process:
                logging.info(f"libclang indexing {len(files_to_process)} files...")
                self._run_parallel_indexing(files_to_process)
            else:
                logging.info("All files already indexed.")

            logging.info("libclang analysis complete.")
        finally:
            self._indexing_active = False

    def _run_parallel_indexing(self, files: List[str]):
        total = len(files)
        workers = int(os.cpu_count() // 2) or 1
        db_writers = 3
        logging.info(f"Processing {total} files using {workers} libclang threads + {db_writers} DB writers...")
        
        # Create file queue and check for duplicates
        file_queue = queue.Queue()
        file_set = set()
        duplicates = []
        for f in files:
            if f in file_set:
                duplicates.append(f)
            else:
                file_set.add(f)
                file_queue.put(f)
        
        if duplicates:
            logging.warning(f"Found {len(duplicates)} duplicate files in queue: {[Path(d).name for d in duplicates[:5]]}")
        
        # Start DB writer threads
        db_threads = []
        for i in range(db_writers):
            thread = threading.Thread(target=self._db_writer_worker, args=(total, i), daemon=True)
            thread.start()
            db_threads.append(thread)
        
        # Start parser threads
        parser_threads = []
        for i in range(workers):
            thread = threading.Thread(target=self._parser_worker, args=(file_queue, i), daemon=True)
            thread.start()
            parser_threads.append(thread)
        
        # Wait for all parsers to finish
        for thread in parser_threads:
            thread.join()
        
        # Signal DB writers to finish
        for _ in range(db_writers):
            self._result_queue.put(None)
        
        # Wait for DB writers
        for thread in db_threads:
            thread.join()
    
    def _find_cpp_files(self) -> List[str]:
        """Find C++ files with config-based exclusions."""
        exts = {'.cpp', '.cc', '.cxx', '.c++', '.h', '.hpp'}
        exclude_dirs = set(self.config.get("exclude_directories", [".git", "build"]))
        exclude_patterns = self.config.get("exclude_patterns", [])
        max_size_mb = self.config.get("max_file_size_mb", 10)
        
        files = []
        for root, _, filenames in os.walk(self.project_root):
            # Skip excluded directories
            if any(excl in root for excl in exclude_dirs):
                continue
                
            for f in filenames:
                if Path(f).suffix in exts:
                    # Check exclude patterns
                    if any(__import__('fnmatch').fnmatch(f, pattern) for pattern in exclude_patterns):
                        continue
                    
                    file_path = os.path.join(root, f)
                    # Check file size
                    try:
                        if os.path.getsize(file_path) > max_size_mb * 1024 * 1024:
                            logging.warning(f"Skipping large file: {f} ({os.path.getsize(file_path)/1024/1024:.1f}MB)")
                            continue
                    except OSError:
                        continue
                        
                    files.append(file_path)
        return files

    def _calculate_hash(self, file_path: str) -> str:
        """Calculate file hash with memory-efficient chunked reading."""
        try:
            hash_md5 = hashlib.md5()
            with open(file_path, 'rb') as f:
                # Read in 64KB chunks to avoid loading large files into memory
                for chunk in iter(lambda: f.read(65536), b""):
                    hash_md5.update(chunk)
            return hash_md5.hexdigest()
        except:
            return ""

    def _needs_update(self, file_path: str) -> bool:
        """Checks if a file needs re-indexing using simple hashing."""
        abs_path = str(Path(file_path).resolve())
        current_hash = self._calculate_hash(abs_path)
        cached_hash = self.db.get_file_hash(abs_path)
        return cached_hash != current_hash

    def _init_libclang(self):
        """Initialize libclang with proper library path."""
        if not clang:
            raise ImportError("libclang not available. Install with: pip install libclang")
        
        # Try to set library path from config or auto-detect
        lib_path = self.config.get("libclang_path")
        if lib_path and os.path.exists(lib_path):
            clang.conf.set_library_path(lib_path)
            logging.info(f"Using libclang from: {lib_path}")
        else:
            logging.info("Using system libclang")
    
    def _parse_task(self, file_path: str) -> Optional[Dict]:
        """libclang-based parsing task."""
        abs_path = str(Path(file_path).resolve())
        if self._stop_event.is_set(): 
            return None

        current_hash = self._calculate_hash(abs_path)
        try:
            thread_name = threading.current_thread().name
            time_start = __import__('time').time()
            
            # Parse with libclang
            symbols, calls, dependencies = self._parse_with_libclang(abs_path)
            
            # Memory optimization: limit symbol count for very large files
            if len(symbols) > 10000:
                logging.warning(f"{Path(file_path).name}: Large symbol count ({len(symbols)}), truncating to 10000")
                symbols = symbols[:10000]
            
            if len(calls) > 50000:
                logging.warning(f"{Path(file_path).name}: Large call count ({len(calls)}), truncating to 50000")
                calls = calls[:50000]
            
            elapsed = __import__('time').time() - time_start
            
            # Determine success indicator
            if len(symbols) > 0 or len(calls) > 0:
                success_indicator = "OK"
                status_msg = f"{len(symbols)} symbols, {len(calls)} calls"
            elif len(dependencies) > 0:
                success_indicator = "DEPS"
                status_msg = f"no symbols, {len(dependencies)} deps"
            else:
                success_indicator = "EMPTY"
                status_msg = "empty file"
            
            logging.info(f"[{thread_name}] {success_indicator} libclang parsed {Path(file_path).name} in {elapsed:.2f}s - {status_msg}")
            
            result = {
                "file_path": abs_path,
                "file_hash": current_hash,
                "symbols": symbols,
                "calls": calls,
                "dependencies": dependencies
            }
            return result
            
        except Exception as e:
            logging.error(f"libclang parsing error for {file_path}: {e}")
            import traceback
            logging.debug(f"Full traceback: {traceback.format_exc()}")
            
            # Return empty result on failure
            return {
                "file_path": abs_path,
                "file_hash": current_hash,
                "symbols": [],
                "calls": [],
                "dependencies": []
            }

    def _parser_worker(self, file_queue: queue.Queue, worker_id: int):
        """Parser worker thread - gets files from queue dynamically."""
        processed = 0
        while True:
            try:
                file_path = file_queue.get_nowait()
                logging.debug(f"libclang Parser {worker_id} got file: {Path(file_path).name}")
                result = self._parse_task(file_path)
                if result:
                    self._result_queue.put(result)
                    processed += 1
                else:
                    logging.warning(f"libclang Parser {worker_id} got None result for: {Path(file_path).name}")
                file_queue.task_done()
            except queue.Empty:
                break
            except Exception as e:
                logging.error(f"libclang Parser {worker_id} error: {e}")
        logging.info(f"libclang Parser {worker_id} completed: {processed} files")
    
    def _parse_with_libclang(self, file_path: str) -> Tuple[List, List, List]:
        """Parse C++ file using libclang."""
        symbols = []
        calls = []
        dependencies = []
        
        try:
            # Create translation unit
            args = self.config.get("compiler_flags", [])
            if not args:
                args = ["-std=c++17", "-I."]  # Default flags
            
            index = clang.Index.create()
            tu = index.parse(file_path, args=args)
            
            if not tu:
                logging.warning(f"Failed to parse {file_path}")
                return symbols, calls, dependencies
            
            # Extract includes
            for include in tu.get_includes():
                if include.include:
                    dependencies.append(str(include.include.name))
            
            # Walk AST
            self._walk_ast(tu.cursor, symbols, calls, file_path)
            
        except Exception as e:
            logging.error(f"libclang error parsing {file_path}: {e}")
        
        return symbols, calls, dependencies
    
    def _walk_ast(self, cursor, symbols: List, calls: List, file_path: str, current_function_usr: str = ""):
        """Walk AST and extract symbols and calls."""
        try:
            # Skip nodes not in our file
            if cursor.location.file and str(cursor.location.file.name) != file_path:
                return
            
            kind = cursor.kind
            
            # Track current function for call context
            if kind in [clang.CursorKind.FUNCTION_DECL, clang.CursorKind.CXX_METHOD, clang.CursorKind.CONSTRUCTOR, clang.CursorKind.DESTRUCTOR]:
                current_function_usr = cursor.get_usr() or f"func_{cursor.spelling}_{cursor.location.line}"
            
            # Extract symbols - comprehensive coverage
            usr = cursor.get_usr() or f"{kind.name}_{cursor.spelling}_{cursor.location.line}"
            parent_usr = cursor.semantic_parent.get_usr() if cursor.semantic_parent and cursor.semantic_parent.kind != clang.CursorKind.TRANSLATION_UNIT else ""
            
            # Classes and structs
            if kind in [clang.CursorKind.CLASS_DECL, clang.CursorKind.STRUCT_DECL]:
                symbols.append((None, usr, cursor.spelling, "class", "", cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            # Functions and methods
            elif kind == clang.CursorKind.FUNCTION_DECL:
                params = ", ".join([f"{p.type.spelling} {p.spelling}" for p in cursor.get_arguments()])
                return_type = cursor.result_type.spelling if cursor.result_type else ""
                signature = f"{return_type} {cursor.spelling}({params})"
                symbols.append((None, usr, cursor.spelling, "function", signature, cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            elif kind == clang.CursorKind.CXX_METHOD:
                params = ", ".join([f"{p.type.spelling} {p.spelling}" for p in cursor.get_arguments()])
                return_type = cursor.result_type.spelling if cursor.result_type else ""
                signature = f"{return_type} {cursor.spelling}({params})"
                symbols.append((None, usr, cursor.spelling, "method", signature, cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            elif kind == clang.CursorKind.CONSTRUCTOR:
                params = ", ".join([f"{p.type.spelling} {p.spelling}" for p in cursor.get_arguments()])
                signature = f"{cursor.spelling}({params})"
                symbols.append((None, usr, cursor.spelling, "constructor", signature, cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            elif kind == clang.CursorKind.DESTRUCTOR:
                symbols.append((None, usr, cursor.spelling, "destructor", "", cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            # Variables and fields
            elif kind == clang.CursorKind.VAR_DECL:
                var_type = cursor.type.spelling if cursor.type else ""
                symbols.append((None, usr, cursor.spelling, "variable", var_type, cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            elif kind == clang.CursorKind.FIELD_DECL:
                field_type = cursor.type.spelling if cursor.type else ""
                symbols.append((None, usr, cursor.spelling, "field", field_type, cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            elif kind == clang.CursorKind.PARM_DECL:
                param_type = cursor.type.spelling if cursor.type else ""
                symbols.append((None, usr, cursor.spelling, "parameter", param_type, cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            # Enums
            elif kind == clang.CursorKind.ENUM_DECL:
                symbols.append((None, usr, cursor.spelling, "enum", "", cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            elif kind == clang.CursorKind.ENUM_CONSTANT_DECL:
                symbols.append((None, usr, cursor.spelling, "enum_constant", "", cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            # Typedefs and aliases
            elif kind == clang.CursorKind.TYPEDEF_DECL:
                underlying_type = cursor.underlying_typedef_type.spelling if cursor.underlying_typedef_type else ""
                symbols.append((None, usr, cursor.spelling, "typedef", underlying_type, cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            elif hasattr(clang.CursorKind, 'TYPE_ALIAS_DECL') and kind == clang.CursorKind.TYPE_ALIAS_DECL:
                symbols.append((None, usr, cursor.spelling, "type_alias", "", cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            # Namespaces
            elif kind == clang.CursorKind.NAMESPACE:
                symbols.append((None, usr, cursor.spelling, "namespace", "", cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            # Templates
            elif kind == clang.CursorKind.CLASS_TEMPLATE:
                symbols.append((None, usr, cursor.spelling, "class_template", "", cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            elif kind == clang.CursorKind.FUNCTION_TEMPLATE:
                params = ", ".join([f"{p.type.spelling} {p.spelling}" for p in cursor.get_arguments()])
                signature = f"{cursor.spelling}({params})"
                symbols.append((None, usr, cursor.spelling, "function_template", signature, cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            # Unions
            elif kind == clang.CursorKind.UNION_DECL:
                symbols.append((None, usr, cursor.spelling, "union", "", cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            # Additional declarations
            elif kind == clang.CursorKind.USING_DECLARATION:
                symbols.append((None, usr, cursor.spelling, "using_decl", "", cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            elif kind == clang.CursorKind.USING_DIRECTIVE:
                symbols.append((None, usr, cursor.spelling, "using_directive", "", cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            elif hasattr(clang.CursorKind, 'CONVERSION_FUNCTION') and kind == clang.CursorKind.CONVERSION_FUNCTION:
                return_type = cursor.result_type.spelling if cursor.result_type else ""
                symbols.append((None, usr, cursor.spelling, "conversion_function", return_type, cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            elif hasattr(clang.CursorKind, 'TEMPLATE_TYPE_PARAMETER') and kind == clang.CursorKind.TEMPLATE_TYPE_PARAMETER:
                symbols.append((None, usr, cursor.spelling, "template_type_param", "", cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            elif hasattr(clang.CursorKind, 'NON_TYPE_TEMPLATE_PARAMETER') and kind == clang.CursorKind.NON_TYPE_TEMPLATE_PARAMETER:
                param_type = cursor.type.spelling if cursor.type else ""
                symbols.append((None, usr, cursor.spelling, "template_non_type_param", param_type, cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            # Macros
            elif kind == clang.CursorKind.MACRO_DEFINITION:
                symbols.append((None, usr, cursor.spelling, "macro", "", cursor.location.line or 0, cursor.location.column or 0, ""))
            
            elif kind == clang.CursorKind.MACRO_INSTANTIATION:
                symbols.append((None, usr, cursor.spelling, "macro_instantiation", "", cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            # Extract function calls and references (Expr types)
            if kind == clang.CursorKind.CALL_EXPR and current_function_usr:
                referenced = cursor.referenced
                if referenced and referenced.spelling:
                    callee_usr = referenced.get_usr() or f"call_{referenced.spelling}_{cursor.location.line}"
                    calls.append((current_function_usr, callee_usr, None))
            
            elif kind == clang.CursorKind.DECL_REF_EXPR and current_function_usr:
                referenced = cursor.referenced
                if referenced and referenced.spelling:
                    ref_usr = referenced.get_usr() or f"ref_{referenced.spelling}_{cursor.location.line}"
                    calls.append((current_function_usr, ref_usr, None))
            
            elif kind == clang.CursorKind.MEMBER_REF_EXPR and current_function_usr:
                referenced = cursor.referenced
                if referenced and referenced.spelling:
                    member_usr = referenced.get_usr() or f"member_{referenced.spelling}_{cursor.location.line}"
                    calls.append((current_function_usr, member_usr, None))
            
            # Additional expression types
            elif hasattr(clang.CursorKind, 'CXX_METHOD_CALL_EXPR') and kind == clang.CursorKind.CXX_METHOD_CALL_EXPR and current_function_usr:
                referenced = cursor.referenced
                if referenced and referenced.spelling:
                    method_usr = referenced.get_usr() or f"method_call_{referenced.spelling}_{cursor.location.line}"
                    calls.append((current_function_usr, method_usr, None))
            
            elif kind == clang.CursorKind.OBJC_MESSAGE_EXPR and current_function_usr:
                referenced = cursor.referenced
                if referenced and referenced.spelling:
                    msg_usr = referenced.get_usr() or f"objc_msg_{referenced.spelling}_{cursor.location.line}"
                    calls.append((current_function_usr, msg_usr, None))
            
            # Statement types (for control flow analysis)
            elif kind in [clang.CursorKind.IF_STMT, clang.CursorKind.WHILE_STMT, clang.CursorKind.FOR_STMT, 
                         clang.CursorKind.DO_STMT, clang.CursorKind.SWITCH_STMT, clang.CursorKind.CASE_STMT,
                         clang.CursorKind.DEFAULT_STMT, clang.CursorKind.BREAK_STMT, clang.CursorKind.CONTINUE_STMT,
                         clang.CursorKind.RETURN_STMT, clang.CursorKind.GOTO_STMT, clang.CursorKind.LABEL_STMT,
                         clang.CursorKind.COMPOUND_STMT, clang.CursorKind.NULL_STMT] and cursor.spelling:
                symbols.append((None, usr, cursor.spelling or f"stmt_{cursor.location.line}", "statement", kind.name.lower(), cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            # Type references
            elif kind == clang.CursorKind.TYPE_REF and cursor.spelling:
                type_name = cursor.type.spelling if cursor.type else cursor.spelling
                symbols.append((None, usr, cursor.spelling, "type_ref", type_name, cursor.location.line or 0, cursor.location.column or 0, parent_usr))
            
            # Recurse into children
            for child in cursor.get_children():
                self._walk_ast(child, symbols, calls, file_path, current_function_usr)
                
        except Exception as e:
            # Log specific errors for debugging
            logging.debug(f"AST walking error at {cursor.location.line}:{cursor.location.column}: {e}")
            pass
    
    def _db_writer_worker(self, total_files: int, worker_id: int):
        """DB writer thread - consumes from queue and writes to DB."""
        processed = 0
        
        logging.info(f"DB Writer {worker_id} started")
        
        while True:
            try:
                result = self._result_queue.get()
                
                if result is None:
                    logging.info(f"DB Writer {worker_id} received sentinel, finishing...")
                    break
                    
                # Process single file immediately
                file_path = result["file_path"]
                file_hash = result["file_hash"]
                symbols = result["symbols"]
                calls = result["calls"]
                raw_deps = result["dependencies"]
                
                # Write to DB
                file_id = self.db.upsert_file(file_path, file_hash, 1)
                
                if symbols:
                    # symbols already have correct 8-field structure, just replace file_id
                    fixed_symbols = [(file_id,) + s[1:] for s in symbols]
                    self.db.insert_batch_symbols(fixed_symbols)
                
                if calls:
                    fixed_calls = [(c[0], c[1], file_id) for c in calls]
                    self.db.insert_batch_calls(fixed_calls)
                
                if raw_deps:
                    fixed_deps = [(file_id, dep_path) for dep_path in raw_deps]
                    self.db.insert_batch_dependencies(fixed_deps)
                
                processed += 1
                if processed % 10 == 0:
                    logging.info(f"DB Writer {worker_id}: {processed} files processed")
                            
            except Exception as e:
                logging.error(f"DB Writer {worker_id} error: {e}")
                break
            
        logging.info(f"DB Writer {worker_id} completed: {processed} files")

    def search_classes(self, pattern: str):
        return self.db.query_classes(pattern)

    def get_callers(self, function_name: str):
        return self.db.query_callers(function_name)
    
    def get_callees(self, function_name: str):
        return self.db.query_callees(function_name)
    
    def get_call_tree(self, function_name: str, max_depth: int = 3, direction: str = "callers"):
        """Get multi-level call tree (callers or callees)."""
        return self._build_call_tree(function_name, max_depth, direction, set(), 0)
    
    def _build_call_tree(self, function_name: str, max_depth: int, direction: str, visited: set, current_depth: int):
        """Recursively build call tree."""
        if current_depth >= max_depth or function_name in visited:
            return []
        
        visited.add(function_name)
        tree = []
        
        if direction == "callers":
            results = self.db.query_callers(function_name)
        else:  # callees
            results = self.db.query_callees(function_name)
        
        for result in results[:10]:  # Limit to prevent explosion
            related_name = result[0]
            tree_item = {
                "name": related_name,
                "line": result[1],
                "file": result[2],
                "depth": current_depth,
                "children": self._build_call_tree(related_name, max_depth, direction, visited.copy(), current_depth + 1)
            }
            tree.append(tree_item)
        
        return tree
    
    def search_functions(self, pattern: str):
        return self.db.query_functions(pattern)
    
    def get_class_info(self, class_name: str):
        return self.db.query_class_info(class_name)
    
    def find_in_file(self, filename: str, pattern: str = ""):
        return self.db.query_file_symbols(filename, pattern)
    
    def get_file_dependencies(self, filename: str):
        return self.db.query_file_dependencies(filename)