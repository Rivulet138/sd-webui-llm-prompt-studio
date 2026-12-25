"""Regression tests for Ranbooru source selection and metadata preservation."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from prompt_studio_core import load_ranbooru_cache


class RanbooruCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "tag_cache.db"
        connection = sqlite3.connect(self.path)
        connection.execute(
            """
            CREATE TABLE tags (
                id INTEGER PRIMARY KEY,
                tags_prompt TEXT,
                tags_raw TEXT,
                natural_prompt TEXT,
                natural_source_hash TEXT,
                score TEXT,
                rating TEXT,
                booru TEXT,
                post_id TEXT,
                search_query TEXT
            )
            """
        )
        rows = [
            (1, "old, low_score", "", "", "", "10", "g", "danbooru", "101", ""),
            (2, "high, explicit", "", "", "", "900", "e", "danbooru", "102", ""),
            (3, "high, safe", "", "", "", "900", "g", "konachan", "103", ""),
            (4, "middle, safe", "", "", "", "500", "g", "danbooru", "104", ""),
        ]
        connection.executemany(
            "INSERT INTO tags VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
        )
        connection.commit()
        connection.close()

    def test_mapped_records_contain_no_retired_source_or_score_fields(self):
        result = load_ranbooru_cache(self.path, content_mode="tags", source_limit=2)
        self.assertEqual(result["loaded_sources"], 2)
        for record in result["records"]:
            self.assertEqual(set(record), {"prompt", "output_mode", "base_model", "tags"})
            self.assertFalse({"source_kind", "source_ref", "score", "score_source", "score_reason",
                              "score_model", "_ranbooru_id", "_ranbooru_score", "_ranbooru_rating"}
                             & record.keys())

    def test_rating_filter_still_applies_before_source_limit(self):
        result = load_ranbooru_cache(
            self.path, content_mode="tags", rating_filter="sfw", source_limit=1,
        )
        self.assertEqual(result["total_sources"], 3)
        self.assertEqual(result["loaded_sources"], 1)
        self.assertEqual(result["records"][0]["prompt"], "high, safe")


if __name__ == "__main__":
    unittest.main()
