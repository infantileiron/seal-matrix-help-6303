import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.schema import SCHEMA
from app.service import CatalogService


class SchemaMigrationTests(unittest.TestCase):
    def test_v1_impressions_upgrade_keeps_rows_and_adds_query(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "v1.db"
        v1_schema = SCHEMA.replace("    query TEXT NOT NULL DEFAULT '{}',\n", "")
        db = sqlite3.connect(path)
        for statement in v1_schema.split(";"):
            if statement.strip():
                db.execute(statement)
        db.execute("PRAGMA user_version=1")
        db.execute("INSERT INTO impressions(id,actor,generation,ids) VALUES (?,?,?,?)",
                   ("imp-1", "demo-viewer", 1, '["SE-C12"]'))
        db.commit()
        db.close()

        CatalogService(path)  # 打开即迁移
        db = sqlite3.connect(path)
        try:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            columns = {row[1] for row in db.execute("PRAGMA table_info(impressions)")}
            self.assertIn("query", columns)
            self.assertEqual(
                db.execute("SELECT id, actor, generation, query FROM impressions").fetchone(),
                ("imp-1", "demo-viewer", 1, "{}"),
            )
        finally:
            db.close()
