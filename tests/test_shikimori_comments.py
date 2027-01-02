import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from anime_dlp.core import shikimori_comments


def _mock_response(json_data, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data
    resp.raise_for_status.return_value = None
    return resp


class ShikimoriCommentsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_dir = Path(self.tmp.name) / "cache"
        self.patches = [
            patch("anime_dlp.core.cache._META_DIR", self.cache_dir / "meta"),
            patch("anime_dlp.core.cache._IMAGES_DIR", self.cache_dir / "images"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_parse_comment_html_spoilers_smileys_quotes_video(self):
        html = (
            'Привет<img class="smiley" alt=":lol:" src="x.gif"><br>'
            '<div class="b-spoiler_block"><span class="label">спойлер</span>Секретный финал</div>'
            '<blockquote>Цитата строки</blockquote>'
            '<div class="b-video"><a class="video-link" href="https://youtu.be/abc">v</a></div>'
        )
        parsed = shikimori_comments.parse_comment_html(html)
        self.assertIn("Привет", parsed)
        self.assertIn(":lol:", parsed)
        self.assertIn("[Спойлер: Секретный финал]", parsed)
        self.assertIn("> Цитата строки", parsed)
        self.assertIn("[Видео: https://youtu.be/abc]", parsed)

    def test_comments_limit_plus_one_pagination_and_cache(self):
        fake_session = MagicMock()

        def fake_get(url, params=None, timeout=None, headers=None):
            self.assertIsNone((headers or {}).get("Referer"))
            if "/api/animes/" in url:
                return _mock_response({"id": 16498, "topic_id": 88387})
            if "/api/topics/" in url:
                return _mock_response({"id": 88387, "comments_count": 42})
            if "/api/comments" in url:
                # Возвращаем limit + 1 (3 при limit=2) -> has_next=True
                return _mock_response(
                    [
                        {
                            "id": 101,
                            "created_at": "2026-12-23T01:26:01+03:00",
                            "html_body": "Первый комментарий",
                            "is_offtopic": False,
                            "is_summary": False,
                            "user": {"nickname": "UserA", "image": {"x80": "https://img/a.png"}},
                        },
                        {
                            "id": 102,
                            "created_at": "2026-12-22T10:00:00+03:00",
                            "html_body": "Второй комментарий",
                            "is_offtopic": True,
                            "is_summary": False,
                            "user": {"nickname": "UserB", "avatar": "https://img/b.png"},
                        },
                        {
                            "id": 103,
                            "created_at": "2026-12-21T08:00:00+03:00",
                            "html_body": "Лишний для has_next",
                            "is_offtopic": False,
                            "is_summary": False,
                            "user": {"nickname": "UserC"},
                        },
                    ]
                )
            raise AssertionError(f"Unexpected URL: {url}")

        fake_session.get.side_effect = fake_get
        with patch("anime_dlp.core.shikimori_comments.get_session", return_value=fake_session):
            page1 = shikimori_comments.get_shikimori_comments("16498", page=1, limit=2)
            self.assertEqual(page1["topic_id"], 88387)
            self.assertEqual(page1["total_count"], 42)
            self.assertTrue(page1["has_next"])
            self.assertEqual(len(page1["comments"]), 2)
            self.assertEqual(page1["comments"][0]["author"], "UserA")
            self.assertEqual(page1["comments"][0]["created_at"], "23 дек 2026")
            self.assertTrue(page1["comments"][1]["is_offtopic"])

            calls_before = fake_session.get.call_count
            # Повторный вызов читается из кэша (0 новых запросов)
            page1_cached = shikimori_comments.get_shikimori_comments("16498", page=1, limit=2)
            self.assertEqual(fake_session.get.call_count, calls_before)
            self.assertEqual(len(page1_cached["comments"]), 2)

            # force_refresh обновляет кэш
            shikimori_comments.get_shikimori_comments("16498", page=1, limit=2, force_refresh=True)
            self.assertGreater(fake_session.get.call_count, calls_before)


if __name__ == "__main__":
    unittest.main()
