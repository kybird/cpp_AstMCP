import sqlite3
import os
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
import logging
import threading
import queue

class DatabaseManager:
    """Manages SQLite3 connection pool and schema."""

    def __init__(self, project_root: str, pool_size: int = 5):
        self.project_root = Path(project_root).resolve()
        self.db_path = self._get_db_path()
        self.pool_size = pool_size
        self._connection_pool = queue.Queue(maxsize=pool_size)
        self._initialize_db()

    def _get_db_path(self) -> Path:
        """Determines the database file path based on the project root hash."""
        import hashlib
        mcp_cache_dir = Path(__file__).parent.parent / ".mcp_cache"
        mcp_cache_dir.mkdir(parents=True, exist_ok=True)
        
        project_hash = hashlib.md5(str(self.project_root).encode()).hexdigest()[:8]
        project_name = self.project_root.name
        return mcp_cache_dir / f"{project_name}_{project_hash}_sqlite3.db"

    def _initialize_db(self):
        """Initialize connection pool and schema."""
        # Create initial connection for schema setup
        init_con = sqlite3.connect(str(self.db_path), check_same_thread=False)
        init_con.execute("PRAGMA journal_mode=WAL")
        init_con.execute("PRAGMA synchronous=NORMAL")
        
        # Create Schema
        init_con.execute("""
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL UNIQUE,
                hash TEXT,
                last_indexed TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                indexing_phase INTEGER DEFAULT 0 
            );
        """)
        
        init_con.execute("""
            CREATE TABLE IF NOT EXISTS symbols (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_id INTEGER,
                usr TEXT,
                name TEXT,
                kind TEXT,
                signature TEXT,
                line INTEGER,
                col INTEGER,
                parent_usr TEXT,
                FOREIGN KEY (file_id) REFERENCES files(id)
            );
        """)
        
        init_con.execute("""
            CREATE TABLE IF NOT EXISTS dependencies (
                file_id INTEGER,
                included_path TEXT,
                FOREIGN KEY (file_id) REFERENCES files(id)
            );
        """)
        
        init_con.execute("""
            CREATE TABLE IF NOT EXISTS calls (
                caller_usr TEXT,
                callee_usr TEXT,
                caller_file_id INTEGER,
                FOREIGN KEY (caller_file_id) REFERENCES files(id)
            );
        """)
        
        # Indexes
        init_con.execute("CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);")
        init_con.execute("CREATE INDEX IF NOT EXISTS idx_symbols_usr ON symbols(usr);")
        init_con.execute("CREATE INDEX IF NOT EXISTS idx_symbols_kind ON symbols(kind);")
        init_con.execute("CREATE INDEX IF NOT EXISTS idx_symbols_file_id ON symbols(file_id);")
        init_con.execute("CREATE INDEX IF NOT EXISTS idx_calls_caller ON calls(caller_usr);")
        init_con.execute("CREATE INDEX IF NOT EXISTS idx_calls_callee ON calls(callee_usr);")
        init_con.execute("CREATE INDEX IF NOT EXISTS idx_calls_file_id ON calls(caller_file_id);")
        init_con.execute("CREATE INDEX IF NOT EXISTS idx_deps_file_id ON dependencies(file_id);")
        
        init_con.commit()
        init_con.close()
        
        # Create connection pool
        for _ in range(self.pool_size):
            con = sqlite3.connect(str(self.db_path), check_same_thread=False)
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=NORMAL")
            con.execute("PRAGMA cache_size=10000")
            con.execute("PRAGMA temp_store=MEMORY")
            self._connection_pool.put(con)

    def get_connection(self, timeout=30):
        """Get connection from pool with timeout and retry logic."""
        try:
            return self._connection_pool.get(timeout=timeout)
        except queue.Empty:
            logging.error("Connection pool exhausted - creating emergency connection")
            # Create emergency connection if pool is exhausted
            try:
                con = sqlite3.connect(str(self.db_path), check_same_thread=False)
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("PRAGMA synchronous=NORMAL")
                return con
            except Exception as e:
                logging.error(f"Failed to create emergency connection: {e}")
                raise
    
    def return_connection(self, con):
        """Return connection to pool with health check."""
        try:
            # Test connection health before returning to pool
            con.execute("SELECT 1")
            if self._connection_pool.qsize() < self.pool_size:
                self._connection_pool.put(con)
            else:
                # Pool is full, close this connection
                con.close()
        except Exception as e:
            logging.warning(f"Connection health check failed, closing: {e}")
            try:
                con.close()
            except:
                pass
    
    def close(self):
        """Close all connections."""
        while not self._connection_pool.empty():
            try:
                con = self._connection_pool.get_nowait()
                con.close()
            except queue.Empty:
                break

    def upsert_file(self, file_path: str, file_hash: str, phase: int = 0) -> int:
        """Upsert file using connection pool with transaction safety and retry logic."""
        max_retries = 3
        for attempt in range(max_retries):
            con = self.get_connection()
            try:
                cursor = con.cursor()
                con.execute("PRAGMA busy_timeout = 30000")  # 30 second timeout
                con.execute("BEGIN IMMEDIATE")
                
                # Clear existing data
                cursor.execute("SELECT id FROM files WHERE path = ?", (file_path,))
                existing = cursor.fetchone()
                if existing:
                    fid = existing[0]
                    cursor.execute("DELETE FROM symbols WHERE file_id = ?", (fid,))
                    cursor.execute("DELETE FROM dependencies WHERE file_id = ?", (fid,))
                    cursor.execute("DELETE FROM calls WHERE caller_file_id = ?", (fid,))
                    cursor.execute("DELETE FROM files WHERE id = ?", (fid,))
                
                # Insert new record
                cursor.execute("INSERT INTO files (path, hash, indexing_phase) VALUES (?, ?, ?)", 
                              (file_path, file_hash, phase))
                file_id = cursor.lastrowid
                con.commit()
                return file_id
            except sqlite3.OperationalError as e:
                if "database is locked" in str(e) and attempt < max_retries - 1:
                    logging.warning(f"Database locked, retry {attempt + 1}/{max_retries} for {Path(file_path).name}")
                    try:
                        con.rollback()
                    except:
                        pass
                    self.return_connection(con)
                    __import__('time').sleep(0.1 * (attempt + 1))  # Exponential backoff
                    continue
                else:
                    logging.error(f"Database lock error in upsert_file for {file_path}: {e}")
                    try:
                        con.rollback()
                    except:
                        pass
                    raise
            except Exception as e:
                logging.error(f"Error in upsert_file for {file_path}: {e}")
                try:
                    con.rollback()
                except:
                    pass
                raise
            finally:
                self.return_connection(con)
        raise sqlite3.OperationalError(f"Failed to upsert file after {max_retries} attempts")

    def insert_batch_symbols(self, symbols: List[Tuple]):
        """Batch insert symbols using connection pool with retry logic."""
        if not symbols: return
        
        max_retries = 3
        for attempt in range(max_retries):
            con = self.get_connection()
            try:
                cursor = con.cursor()
                con.execute("PRAGMA busy_timeout = 30000")
                con.execute("BEGIN IMMEDIATE")
                cursor.executemany(
                    "INSERT INTO symbols (file_id, usr, name, kind, signature, line, col, parent_usr) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    symbols
                )
                con.commit()
                return
            except sqlite3.OperationalError as e:
                if "database is locked" in str(e) and attempt < max_retries - 1:
                    logging.warning(f"Database locked during symbol insert, retry {attempt + 1}/{max_retries}")
                    try:
                        con.rollback()
                    except:
                        pass
                    self.return_connection(con)
                    __import__('time').sleep(0.1 * (attempt + 1))
                    continue
                else:
                    logging.error(f"Database lock error inserting {len(symbols)} symbols: {e}")
                    try:
                        con.rollback()
                    except:
                        pass
                    raise
            except Exception as e:
                logging.error(f"Error inserting {len(symbols)} symbols: {e}")
                try:
                    con.rollback()
                except:
                    pass
                raise
            finally:
                self.return_connection(con)

    def insert_batch_dependencies(self, dependencies: List[Tuple]):
        """Batch insert dependencies using connection pool with retry logic."""
        if not dependencies: return
        
        max_retries = 3
        for attempt in range(max_retries):
            con = self.get_connection()
            try:
                cursor = con.cursor()
                con.execute("PRAGMA busy_timeout = 30000")
                con.execute("BEGIN IMMEDIATE")
                cursor.executemany(
                    "INSERT INTO dependencies (file_id, included_path) VALUES (?, ?)",
                    dependencies
                )
                con.commit()
                return
            except sqlite3.OperationalError as e:
                if "database is locked" in str(e) and attempt < max_retries - 1:
                    logging.warning(f"Database locked during dependencies insert, retry {attempt + 1}/{max_retries}")
                    try:
                        con.rollback()
                    except:
                        pass
                    self.return_connection(con)
                    __import__('time').sleep(0.1 * (attempt + 1))
                    continue
                else:
                    raise
            except Exception as e:
                logging.error(f"Error inserting {len(dependencies)} dependencies: {e}")
                try:
                    con.rollback()
                except:
                    pass
                raise
            finally:
                self.return_connection(con)
    
    def insert_batch_calls(self, calls: List[Tuple]):
        """Batch insert calls using connection pool with retry logic."""
        if not calls: return
        
        max_retries = 3
        for attempt in range(max_retries):
            con = self.get_connection()
            try:
                cursor = con.cursor()
                con.execute("PRAGMA busy_timeout = 30000")
                con.execute("BEGIN IMMEDIATE")
                cursor.executemany(
                    "INSERT INTO calls (caller_usr, callee_usr, caller_file_id) VALUES (?, ?, ?)",
                    calls
                )
                con.commit()
                return
            except sqlite3.OperationalError as e:
                if "database is locked" in str(e) and attempt < max_retries - 1:
                    logging.warning(f"Database locked during calls insert, retry {attempt + 1}/{max_retries}")
                    try:
                        con.rollback()
                    except:
                        pass
                    self.return_connection(con)
                    __import__('time').sleep(0.1 * (attempt + 1))
                    continue
                else:
                    raise
            except Exception as e:
                logging.error(f"Error inserting {len(calls)} calls: {e}")
                try:
                    con.rollback()
                except:
                    pass
                raise
            finally:
                self.return_connection(con)

    def get_file_hash(self, file_path: str) -> Optional[str]:
        """Get file hash using connection pool."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            cursor.execute("SELECT hash FROM files WHERE path = ?", (file_path,))
            res = cursor.fetchone()
            return res[0] if res else None
        finally:
            self.return_connection(con)

    def get_indexing_phase(self, file_path: str) -> int:
        """Get indexing phase using connection pool."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            cursor.execute("SELECT indexing_phase FROM files WHERE path = ?", (file_path,))
            res = cursor.fetchone()
            return res[0] if res else 0
        finally:
            self.return_connection(con)

    def get_dependent_files(self, changed_header_path: str) -> List[str]:
        """Get dependent files using connection pool."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            cursor.execute(
                "SELECT f.path FROM files f JOIN dependencies d ON f.id = d.file_id WHERE d.included_path = ?", 
                (changed_header_path,)
            )
            return [r[0] for r in cursor.fetchall()]
        finally:
            self.return_connection(con)
    
    def query_classes(self, pattern: str):
        """Query classes using connection pool."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            cursor.execute("SELECT name, signature, line FROM symbols WHERE kind IN ('class', 'struct') AND name LIKE ?", (f'%{pattern}%',))
            return cursor.fetchall()
        except Exception as e:
            logging.error(f"Error in query_classes: {e}")
            return []
        finally:
            self.return_connection(con)
    
    def query_callers(self, function_name: str):
        """Query callers using connection pool."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            # First try the complex query
            cursor.execute("""
                SELECT DISTINCT s_caller.name, s_caller.line, f.path
                FROM calls c
                JOIN symbols s_callee ON c.callee_usr = s_callee.usr
                JOIN symbols s_caller ON c.caller_usr = s_caller.usr
                JOIN files f ON s_caller.file_id = f.id
                WHERE s_callee.name LIKE ?
                LIMIT 20
            """, (f'%{function_name}%',))
            results = cursor.fetchall()
            
            # If no results, try simpler approach using function name in calls
            if not results:
                cursor.execute("""
                    SELECT DISTINCT s.name, s.line, f.path
                    FROM symbols s
                    JOIN files f ON s.file_id = f.id
                    WHERE s.usr IN (
                        SELECT DISTINCT c.caller_usr 
                        FROM calls c 
                        JOIN symbols s2 ON c.callee_usr = s2.usr 
                        WHERE s2.name LIKE ?
                    )
                    LIMIT 20
                """, (f'%{function_name}%',))
                results = cursor.fetchall()
            
            return results
        except Exception as e:
            logging.error(f"Error in query_callers: {e}")
            return []
        finally:
            self.return_connection(con)
    
    def query_callees(self, function_name: str):
        """Query callees (functions called by this function) using connection pool."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            cursor.execute("""
                SELECT DISTINCT s_callee.name, s_callee.line, f.path
                FROM calls c
                JOIN symbols s_caller ON c.caller_usr = s_caller.usr
                JOIN symbols s_callee ON c.callee_usr = s_callee.usr
                JOIN files f ON s_callee.file_id = f.id
                WHERE s_caller.name LIKE ?
                LIMIT 20
            """, (f'%{function_name}%',))
            return cursor.fetchall()
        except Exception as e:
            logging.error(f"Error in query_callees: {e}")
            return []
        finally:
            self.return_connection(con)
    
    def query_functions(self, pattern: str):
        """Query functions using connection pool."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            cursor.execute("""
                SELECT s.name, s.signature, s.line, f.path
                FROM symbols s
                JOIN files f ON s.file_id = f.id
                WHERE s.kind IN ('function', 'method') AND s.name LIKE ?
                ORDER BY s.name
                LIMIT 50
            """, (f'%{pattern}%',))
            return cursor.fetchall()
        except Exception as e:
            logging.error(f"Error in query_functions: {e}")
            return []
        finally:
            self.return_connection(con)
    
    def query_class_info(self, class_name: str):
        """Get class info using connection pool."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            # Get class info
            cursor.execute("""
                SELECT s.name, s.line, f.path
                FROM symbols s
                JOIN files f ON s.file_id = f.id
                WHERE s.kind IN ('class', 'struct') AND s.name LIKE ?
                LIMIT 1
            """, (f'%{class_name}%',))
            class_info = cursor.fetchone()
            
            if not class_info:
                return None
            
            # Get methods
            cursor.execute("""
                SELECT s.name, s.line
                FROM symbols s
                JOIN files f ON s.file_id = f.id
                WHERE s.kind = 'method' AND s.parent_usr IN (
                    SELECT usr FROM symbols WHERE name LIKE ? AND kind IN ('class', 'struct')
                )
                ORDER BY s.line
            """, (f'%{class_name}%',))
            methods = cursor.fetchall()
            
            return {
                'name': class_info[0],
                'line': class_info[1],
                'file': class_info[2],
                'methods': methods
            }
        except Exception as e:
            logging.error(f"Error in query_class_info: {e}")
            return None
        finally:
            self.return_connection(con)
    
    def query_file_symbols(self, filename: str, pattern: str = ""):
        """Query symbols in file using connection pool."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            if pattern:
                cursor.execute("""
                    SELECT s.name, s.kind, s.line
                    FROM symbols s
                    JOIN files f ON s.file_id = f.id
                    WHERE f.path LIKE ? AND s.name LIKE ?
                    ORDER BY s.line
                """, (f'%{filename}%', f'%{pattern}%'))
            else:
                cursor.execute("""
                    SELECT s.name, s.kind, s.line
                    FROM symbols s
                    JOIN files f ON s.file_id = f.id
                    WHERE f.path LIKE ?
                    ORDER BY s.line
                """, (f'%{filename}%',))
            return cursor.fetchall()
        except Exception as e:
            logging.error(f"Error in query_file_symbols: {e}")
            return []
        finally:
            self.return_connection(con)
    
    def query_file_dependencies(self, filename: str):
        """Query file dependencies using connection pool."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            cursor.execute("""
                SELECT DISTINCT f.path
                FROM files f
                JOIN dependencies d ON f.id = d.file_id
                WHERE d.included_path LIKE ?
            """, (f'%{filename}%',))
            return [r[0] for r in cursor.fetchall()]
        except Exception as e:
            logging.error(f"Error in query_file_dependencies: {e}")
            return []
        finally:
            self.return_connection(con)
    
    def delete_file_data(self, file_path: str):
        """Delete all data for a specific file."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            cursor.execute("SELECT id FROM files WHERE path = ?", (file_path,))
            file_record = cursor.fetchone()
            
            if file_record:
                file_id = file_record[0]
                cursor.execute("DELETE FROM symbols WHERE file_id = ?", (file_id,))
                cursor.execute("DELETE FROM dependencies WHERE file_id = ?", (file_id,))
                cursor.execute("DELETE FROM calls WHERE caller_file_id = ?", (file_id,))
                cursor.execute("DELETE FROM files WHERE id = ?", (file_id,))
                con.commit()
                return True
            return False
        except Exception as e:
            logging.error(f"Error deleting file data: {e}")
            con.rollback()
            return False
        finally:
            self.return_connection(con)
    
    def query_symbols_by_kind(self, kinds: list, pattern: str = ""):
        """Query symbols by kind using connection pool."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            placeholders = ','.join(['?' for _ in kinds])
            
            if pattern:
                cursor.execute(f"""
                    SELECT s.name, s.kind, s.line, f.path
                    FROM symbols s
                    JOIN files f ON s.file_id = f.id
                    WHERE s.kind IN ({placeholders}) AND s.name LIKE ?
                    ORDER BY s.name
                    LIMIT 50
                """, kinds + [f'%{pattern}%'])
            else:
                cursor.execute(f"""
                    SELECT s.name, s.kind, s.line, f.path
                    FROM symbols s
                    JOIN files f ON s.file_id = f.id
                    WHERE s.kind IN ({placeholders})
                    ORDER BY s.name
                    LIMIT 50
                """, kinds)
            
            return cursor.fetchall()
        except Exception as e:
            logging.error(f"Error in query_symbols_by_kind: {e}")
            return []
        finally:
            self.return_connection(con)
    
    def get_stats(self):
        """Get database statistics."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            stats = {}
            
            cursor.execute("SELECT COUNT(*) FROM files")
            stats['files'] = cursor.fetchone()[0]
            
            cursor.execute("SELECT COUNT(*) FROM symbols")
            stats['symbols'] = cursor.fetchone()[0]
            
            cursor.execute("SELECT COUNT(*) FROM calls")
            stats['calls'] = cursor.fetchone()[0]
            
            cursor.execute("SELECT COUNT(*) FROM dependencies")
            stats['dependencies'] = cursor.fetchone()[0]
            
            return stats
        except Exception as e:
            logging.error(f"Error getting stats: {e}")
            return {}
        finally:
            self.return_connection(con)
    
    def search_all_symbols(self, pattern: str, limit: int = 50):
        """Universal symbol search across all types."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            cursor.execute("""
                SELECT s.name, s.kind, s.line, f.path, s.signature
                FROM symbols s
                JOIN files f ON s.file_id = f.id
                WHERE s.name LIKE ?
                ORDER BY 
                    CASE s.kind
                        WHEN 'class' THEN 1
                        WHEN 'struct' THEN 1
                        WHEN 'function' THEN 2
                        WHEN 'method' THEN 2
                        ELSE 3
                    END,
                    s.name
                LIMIT ?
            """, (f"%{pattern}%", limit))
            return cursor.fetchall()
        except Exception as e:
            logging.error(f"Error in search_all_symbols: {e}")
            return []
        finally:
            self.return_connection(con)
    
    def query_symbol_references(self, symbol_name: str):
        """Find all references to a symbol."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            cursor.execute("""
                SELECT s.name, s.kind, s.line, f.path
                FROM symbols s
                JOIN files f ON s.file_id = f.id
                WHERE s.name LIKE ? OR s.signature LIKE ?
                ORDER BY f.path, s.line
                LIMIT 100
            """, (f"%{symbol_name}%", f"%{symbol_name}%"))
            return cursor.fetchall()
        except Exception as e:
            logging.error(f"Error in query_symbol_references: {e}")
            return []
        finally:
            self.return_connection(con)
    
    def query_definition(self, symbol_name: str):
        """Find symbol definition (prefer non-declaration kinds)."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            cursor.execute("""
                SELECT s.name, s.kind, s.signature, s.line, f.path
                FROM symbols s
                JOIN files f ON s.file_id = f.id
                WHERE s.name LIKE ?
                ORDER BY 
                    CASE 
                        WHEN s.kind IN ('function', 'method', 'class', 'struct') THEN 1
                        WHEN s.kind LIKE '%_decl' THEN 2
                        ELSE 1
                    END,
                    s.line
                LIMIT 5
            """, (f"%{symbol_name}%",))
            return cursor.fetchall()
        except Exception as e:
            logging.error(f"Error in query_definition: {e}")
            return []
        finally:
            self.return_connection(con)
    
    def get_project_stats(self):
        """Get comprehensive project statistics."""
        con = self.get_connection()
        try:
            cursor = con.cursor()
            
            # File count
            cursor.execute("SELECT COUNT(*) FROM files")
            file_count = cursor.fetchone()[0]
            
            # Symbol counts by type
            cursor.execute("""
                SELECT kind, COUNT(*) 
                FROM symbols 
                GROUP BY kind 
                ORDER BY COUNT(*) DESC
            """)
            symbol_stats = cursor.fetchall()
            
            # Call relationship count
            cursor.execute("SELECT COUNT(*) FROM calls")
            call_count = cursor.fetchone()[0]
            
            # Total symbols
            cursor.execute("SELECT COUNT(*) FROM symbols")
            total_symbols = cursor.fetchone()[0]
            
            return {
                "files": file_count,
                "total_symbols": total_symbols,
                "symbols_by_type": symbol_stats,
                "total_calls": call_count
            }
        except Exception as e:
            logging.error(f"Error in get_project_stats: {e}")
            return {}
        finally:
            self.return_connection(con)