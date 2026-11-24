from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import time
from typing import Optional, Union

from internal.settings import get_extension_userdata_dir


class ImageDatabase:
    def __init__(self, db_path: Optional[Union[str, Path]] = None) -> None:
        if db_path is None:
            resolved_db: Path = get_extension_userdata_dir() / "cache" / "app_data.db"
        else:
            candidate: Path = Path(db_path)
            resolved_db = candidate if candidate.is_absolute() else (get_extension_userdata_dir() / candidate)
        self.db_path: str = str(resolved_db)
        db_dir: str = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        self.conn: Optional[sqlite3.Connection] = None
        self.connect()
        self.create_tables()

    def connect(self):
        self.conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row

        cursor = self.conn.cursor()
        # WAL mode untangles concurrent reads and writes; NORMAL sync lowers disk overhead
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA temp_store=MEMORY;")
        cursor.execute("PRAGMA cache_size=-16000;")

    def create_tables(self):
        cursor = self.conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS images (
                checksum TEXT PRIMARY KEY,
                file_path TEXT NOT NULL UNIQUE,
                file_size INTEGER NOT NULL,
                dhash TEXT NOT NULL,
                dhashes TEXT,
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'active',
                trash_path TEXT,
                deleted_at REAL
            )
        """)

        # Ensure schema upgrades cleanly if an older app_data.db already existed
        existing_cols = {
            row["name"]
            for row in cursor.execute("PRAGMA table_info(images)").fetchall()
        }
        if "dhashes" not in existing_cols:
            cursor.execute("ALTER TABLE images ADD COLUMN dhashes TEXT")
        if "width" not in existing_cols:
            cursor.execute("ALTER TABLE images ADD COLUMN width INTEGER NOT NULL DEFAULT 0")
        if "height" not in existing_cols:
            cursor.execute("ALTER TABLE images ADD COLUMN height INTEGER NOT NULL DEFAULT 0")
        if "status" not in existing_cols:
            cursor.execute("ALTER TABLE images ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
        if "trash_path" not in existing_cols:
            cursor.execute("ALTER TABLE images ADD COLUMN trash_path TEXT")
        if "deleted_at" not in existing_cols:
            cursor.execute("ALTER TABLE images ADD COLUMN deleted_at REAL")

        # Covering & composite indexes to eliminate full-table scans
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_path ON images(file_path)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_images_dhash ON images(dhash)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_images_path_size ON images(file_path, file_size)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_images_status ON images(status)")
        self.conn.commit()

    def get_image_by_checksum(self, checksum):
        """Legacy single-row lookup retained for comparative benchmarking."""
        cursor = self.conn.cursor()
        cursor.execute("SELECT * FROM images WHERE checksum = ?", (checksum,))
        return cursor.fetchone()

    def get_path_size_map(self):
        """
        Batch-fetches all known (file_path, file_size) mappings in one query
        to eliminate N+1 per-file lookups during indexing.
        """
        cursor = self.conn.cursor()
        cursor.execute(
            "SELECT checksum, file_path, file_size, dhash, dhashes, width, height, status FROM images"
        )
        mapping = {}
        for row in cursor.fetchall():
            mapping[(row["file_path"], row["file_size"])] = dict(row)
        return mapping

    def get_by_paths_batch(self, file_paths):
        if not file_paths:
            return {}
        cursor = self.conn.cursor()
        result = {}
        # Chunk at 500 to stay comfortably under SQLite SQLITE_MAX_VARIABLE_NUMBER
        for i in range(0, len(file_paths), 500):
            chunk = file_paths[i:i + 500]
            placeholders = ",".join("?" for _ in chunk)
            cursor.execute(
                f"SELECT * FROM images WHERE file_path IN ({placeholders})",
                chunk,
            )
            for row in cursor.fetchall():
                result[row["file_path"]] = dict(row)
        return result

    def insert_image_no_commit(self, cursor, checksum, file_path, file_size, dhash, width=0, height=0, dhashes=None):
        cursor.execute(
            """
            INSERT INTO images (checksum, file_path, file_size, dhash, dhashes, width, height, status, trash_path, deleted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'active', NULL, NULL)
            ON CONFLICT(file_path) DO UPDATE SET
                checksum = excluded.checksum,
                file_size = excluded.file_size,
                dhash = excluded.dhash,
                dhashes = excluded.dhashes,
                width = excluded.width,
                height = excluded.height,
                status = 'active',
                trash_path = NULL,
                deleted_at = NULL
            """,
            (checksum, file_path, file_size, dhash, dhashes, width, height),
        )

    def insert_batch(self, records):
        """Atomic batch upsert inside a single SQLite transaction."""
        if not records:
            return
        cursor = self.conn.cursor()
        norm_records = [
            r if len(r) == 7 else (r[0], r[1], r[2], r[3], None, r[4], r[5])
            for r in records
        ]
        cursor.executemany(
            """
            INSERT INTO images (checksum, file_path, file_size, dhash, dhashes, width, height, status, trash_path, deleted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'active', NULL, NULL)
            ON CONFLICT(file_path) DO UPDATE SET
                checksum = excluded.checksum,
                file_size = excluded.file_size,
                dhash = excluded.dhash,
                dhashes = excluded.dhashes,
                width = excluded.width,
                height = excluded.height,
                status = 'active',
                trash_path = NULL,
                deleted_at = NULL
            """,
            norm_records,
        )
        self.conn.commit()

    def get_all_active_records(self, path_prefix=None):
        cursor = self.conn.cursor()
        if path_prefix:
            cursor.execute(
                """
                SELECT checksum, file_path, file_size, dhash, dhashes, width, height
                FROM images
                WHERE status = 'active' AND file_path LIKE ?
                """,
                (f"{path_prefix}%",),
            )
        else:
            cursor.execute(
                "SELECT checksum, file_path, file_size, dhash, dhashes, width, height FROM images WHERE status = 'active'"
            )
        return [dict(row) for row in cursor.fetchall()]

    def get_trashed_records(self, path_prefix=None):
        cursor = self.conn.cursor()
        if path_prefix:
            cursor.execute(
                """
                SELECT checksum, file_path, file_size, dhash, dhashes, width, height, trash_path, deleted_at
                FROM images
                WHERE status = 'trashed' AND file_path LIKE ?
                ORDER BY deleted_at DESC
                """,
                (f"{path_prefix}%",),
            )
        else:
            cursor.execute(
                """
                SELECT checksum, file_path, file_size, dhash, dhashes, width, height, trash_path, deleted_at
                FROM images
                WHERE status = 'trashed'
                ORDER BY deleted_at DESC
                """
            )
        return [dict(row) for row in cursor.fetchall()]

    def soft_delete_by_path(self, file_path, trash_path):
        cursor = self.conn.cursor()
        cursor.execute(
            """
            UPDATE images
            SET status = 'trashed', trash_path = ?, deleted_at = ?
            WHERE file_path = ? AND status = 'active'
            """,
            (trash_path, time.time(), file_path),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def upsert_trashed_file(self, checksum, file_path, file_size, dhash, width, height, trash_path, dhashes=None):
        cursor = self.conn.cursor()
        cursor.execute(
            """
            INSERT INTO images (checksum, file_path, file_size, dhash, dhashes, width, height, status, trash_path, deleted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'trashed', ?, ?)
            ON CONFLICT(file_path) DO UPDATE SET
                checksum = excluded.checksum,
                file_size = excluded.file_size,
                dhash = excluded.dhash,
                dhashes = excluded.dhashes,
                width = excluded.width,
                height = excluded.height,
                status = 'trashed',
                trash_path = excluded.trash_path,
                deleted_at = excluded.deleted_at
            """,
            (checksum, file_path, file_size, dhash, dhashes, width, height, trash_path, time.time()),
        )
        self.conn.commit()

    def restore_by_path(self, file_path):
        cursor = self.conn.cursor()
        cursor.execute("SELECT * FROM images WHERE file_path = ?", (file_path,))
        row = cursor.fetchone()
        if not row:
            return None
        row_dict = dict(row)
        cursor.execute(
            "UPDATE images SET status = 'active', trash_path = NULL, deleted_at = NULL WHERE file_path = ?",
            (file_path,),
        )
        self.conn.commit()
        return row_dict

    def remove_by_path(self, file_path):
        cursor = self.conn.cursor()
        cursor.execute("DELETE FROM images WHERE file_path = ?", (file_path,))
        self.conn.commit()

    def get_trashed_by_path(self, file_path):
        cursor = self.conn.cursor()
        cursor.execute("SELECT * FROM images WHERE file_path = ? AND status = 'trashed'", (file_path,))
        row = cursor.fetchone()
        return dict(row) if row else None

    def permanent_delete_by_path(self, file_path):
        cursor = self.conn.cursor()
        cursor.execute("DELETE FROM images WHERE file_path = ? AND status = 'trashed'", (file_path,))
        self.conn.commit()
        return cursor.rowcount > 0

    def permanent_delete_all_trashed(self, path_prefix=None):
        cursor = self.conn.cursor()
        if path_prefix:
            cursor.execute(
                "DELETE FROM images WHERE status = 'trashed' AND file_path LIKE ?",
                (f"{path_prefix}%",),
            )
        else:
            cursor.execute("DELETE FROM images WHERE status = 'trashed'")
        self.conn.commit()
        return cursor.rowcount

    def inspect_query_plans(self):
        cursor = self.conn.cursor()
        legacy_rows = cursor.execute(
            "EXPLAIN QUERY PLAN SELECT file_path, dhash FROM images WHERE dhash LIKE '%a%'"
        ).fetchall()
        optimized_rows = cursor.execute(
            "EXPLAIN QUERY PLAN SELECT checksum, file_path, file_size, dhash, width, height FROM images WHERE status = 'active'"
        ).fetchall()
        return {
            "legacyPlan": [row["detail"] for row in legacy_rows],
            "optimizedPlan": [row["detail"] for row in optimized_rows],
        }

    def close(self):
        if self.conn:
            self.conn.close()
