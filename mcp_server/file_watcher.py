import os
import time
import threading
from pathlib import Path
from typing import Set
import logging

class FileWatcher:
    """Simple file watcher for C++ files using polling."""
    
    def __init__(self, analyzer, poll_interval=2.0):
        self.analyzer = analyzer
        self.poll_interval = poll_interval
        self.running = False
        self.thread = None
        self.last_check = {}
        
    def start(self):
        """Start watching for file changes."""
        if self.running:
            return
        
        # Initialize with existing files to prevent re-indexing
        self._initialize_existing_files()
            
        self.running = True
        self.thread = threading.Thread(target=self._watch_loop, daemon=True)
        self.thread.start()
        logging.info("File watcher started")
    
    def _initialize_existing_files(self):
        """Initialize last_check with existing files to prevent re-indexing."""
        try:
            cpp_files = self.analyzer._find_cpp_files()
            for file_path in cpp_files:
                try:
                    stat = os.stat(file_path)
                    self.last_check[file_path] = stat.st_mtime
                except OSError:
                    pass  # Skip inaccessible files
            logging.info(f"File watcher initialized with {len(self.last_check)} existing files")
        except Exception as e:
            logging.error(f"Failed to initialize file watcher: {e}")
        
    def stop(self):
        """Stop watching for file changes."""
        self.running = False
        if self.thread:
            self.thread.join(timeout=1.0)
        logging.info("File watcher stopped")
        
    def _watch_loop(self):
        """Main watching loop."""
        while self.running:
            try:
                self._check_changes()
                time.sleep(self.poll_interval)
            except Exception as e:
                logging.error(f"File watcher error: {e}")
                time.sleep(self.poll_interval)
                
    def _check_changes(self):
        """Check for file changes and trigger re-indexing."""
        cpp_files = self.analyzer._find_cpp_files()
        changed_files = []
        
        for file_path in cpp_files:
            try:
                stat = os.stat(file_path)
                mtime = stat.st_mtime
                
                if file_path not in self.last_check:
                    # Truly new file (created after watcher started)
                    self.last_check[file_path] = mtime
                    changed_files.append(file_path)
                    logging.info(f"New file detected: {Path(file_path).name}")
                    continue
                    
                if mtime > self.last_check[file_path]:
                    changed_files.append(file_path)
                    self.last_check[file_path] = mtime
                    
            except OSError:
                # File deleted or inaccessible
                if file_path in self.last_check:
                    logging.info(f"File deleted: {Path(file_path).name}")
                    self._handle_deleted_file(file_path)
                    del self.last_check[file_path]
                    
        if changed_files:
            logging.info(f"Detected {len(changed_files)} changed files, re-indexing...")
            self._reindex_files(changed_files)
            
    def _handle_deleted_file(self, file_path: str):
        """Handle file deletion by removing from database."""
        try:
            abs_path = str(Path(file_path).resolve())
            if self.analyzer.db.delete_file_data(abs_path):
                logging.info(f"Removed deleted file from database: {Path(file_path).name}")
            else:
                logging.warning(f"File not found in database: {Path(file_path).name}")
        except Exception as e:
            logging.error(f"Failed to remove deleted file from database: {e}")
    
    def _reindex_files(self, files):
        """Re-index specific files."""
        try:
            self.analyzer._run_parallel_indexing(files)
            logging.info(f"Re-indexed {len(files)} files")
        except Exception as e:
            logging.error(f"Re-indexing failed: {e}")

def start_file_watcher(analyzer):
    """Start file watcher for the given analyzer."""
    watcher = FileWatcher(analyzer)
    watcher.start()
    return watcher