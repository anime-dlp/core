import unittest
from pathlib import Path

from anime_dlp import core
from anime_dlp.core import formatting, genre_posters, prefetch, refresh


class CoreClientHelpersTests(unittest.TestCase):
    def test_all_genre_posters_available(self):
        genres = core.GENRES
        self.assertEqual(len(genres), 19)
        for genre in genres:
            data = genre_posters.get_genre_poster(genre)
            self.assertIsInstance(data, bytes)
            self.assertGreater(len(data), 1000)

    def test_formatting_helpers(self):
        self.assertEqual(formatting.format_time(0), "0:00")
        self.assertEqual(formatting.format_time(125), "2:05")
        self.assertEqual(formatting.format_time(3661), "1:01:01")
        self.assertIn("МБ", formatting.humanize_bytes(2 * 1024 * 1024))

        res = core.BatchResult(done=[], failed=[], cancelled=True)
        title, desc = formatting.summarize_result(res, Path("/tmp"))
        self.assertIn("отменено", title.lower())
        self.assertIn("/tmp", desc)

    def test_refresh_and_prefetch_exports(self):
        self.assertTrue(callable(core.clear_all_caches))
        self.assertTrue(callable(refresh.clear_all_caches))
        self.assertTrue(callable(prefetch.prefetch))
        self.assertTrue(callable(prefetch.get_or_fetch))
        self.assertTrue(callable(prefetch.clear))


if __name__ == "__main__":
    unittest.main()
