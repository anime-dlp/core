import unittest
from unittest.mock import MagicMock, patch

from anime_dlp.core.anime_service import _dedupe_by_anime, search_anime


class AnimeServiceTests(unittest.TestCase):
    def test_dedupe_keeps_distinct_seasons_with_shikimori(self):
        items = [
            {"title": "Записки аптекаря [ТВ-1]", "shikimori_id": "54492", "link": "//link1"},
            {"title": "Записки аптекаря [ТВ-1]", "shikimori_id": "54492", "link": "//link2"},
            {"title": "Записки аптекаря [ТВ-2]", "shikimori_id": "58514", "link": "//link3"},
            {"title": "Записки аптекаря [ТВ-3, часть 1]", "shikimori_id": "61987", "link": "//link4"},
        ]
        deduped = _dedupe_by_anime(items)
        self.assertEqual(len(deduped), 3)
        self.assertEqual(
            [d["shikimori_id"] for d in deduped],
            ["54492", "58514", "61987"],
        )

    def test_dedupe_keeps_distinct_seasons_without_shikimori_sharing_kinopoisk_id(self):
        # Если shikimori_id нет, но есть общий kinopoisk_id, разные сезоны не должны склеиваться
        items = [
            {"title": "Шоу [ТВ-1]", "kinopoisk_id": "123", "link": "//link1"},
            {"title": "Шоу [ТВ-1]", "kinopoisk_id": "123", "link": "//link2"},
            {"title": "Шоу [ТВ-2]", "kinopoisk_id": "123", "link": "//link3"},
        ]
        deduped = _dedupe_by_anime(items)
        self.assertEqual(len(deduped), 2)
        self.assertEqual(
            [d["title"] for d in deduped],
            ["Шоу [ТВ-1]", "Шоу [ТВ-2]"],
        )

    @patch("anime_dlp.core.anime_service.cache.get_cached_json")
    @patch("anime_dlp.core.anime_service.cache.store_json")
    @patch("anime_dlp.core.anime_service._get_parser")
    def test_search_anime_passes_popular_page_limit(
        self, mock_get_parser, mock_store_json, mock_get_cache
    ):
        mock_get_cache.return_value = None
        mock_parser = MagicMock()
        mock_parser.search.return_value = [
            {"title": "Записки аптекаря [ТВ-3, часть 1]", "shikimori_id": "61987", "link": "//l1"}
        ]
        mock_get_parser.return_value = mock_parser

        results = search_anime("Записки аптекаря")
        self.assertEqual(len(results), 1)
        mock_parser.search.assert_called_once_with(
            title="Записки аптекаря",
            limit=100,
            include_material_data=True,
            only_anime=True,
            strict=False,
        )

    @patch("anime_dlp.core.anime_service.cache.get_cached_json")
    @patch("anime_dlp.core.anime_service.cache.store_json")
    @patch("anime_dlp.core.anime_service._get_parser")
    def test_get_anime_by_shikimori_id(self, mock_get_parser, mock_store_json, mock_get_cache):
        from anime_dlp.core.anime_service import get_anime_by_shikimori_id

        mock_get_cache.return_value = None
        mock_parser = MagicMock()
        mock_parser.search_by_id.return_value = [
            {"title": "Fullmetal Alchemist", "shikimori_id": "5114"}
        ]
        mock_get_parser.return_value = mock_parser

        item = get_anime_by_shikimori_id("5114")
        self.assertIsNotNone(item)
        self.assertEqual(item["title"], "Fullmetal Alchemist")
        mock_parser.search_by_id.assert_called_once_with("5114", "shikimori")
        mock_store_json.assert_called_once_with("item:shikimori:5114", item)

    @patch("anime_dlp.core.anime_service.get_anime_by_shikimori_id")
    @patch("anime_dlp.core.anime_service.cache.get_cached_json")
    @patch("anime_dlp.core.anime_service.cache.store_json")
    @patch("anime_parsers_ru.ShikimoriParser")
    def test_get_shikimori_additional_info(
        self, mock_shiki_parser_cls, mock_store_json, mock_get_cache, mock_get_by_id
    ):
        from anime_dlp.core.anime_service import get_shikimori_additional_info

        mock_get_cache.return_value = None
        mock_instance = MagicMock()
        mock_instance.additional_anime_info.return_value = {
            "related": [
                {
                    "name": "Season 2",
                    "url": "/animes/58514-kusuriya",
                    "picture": "https://img.shikiimg.com/uploads/poster/animes/58514/mini_alt_2x-abc.jpeg",
                },
                {
                    "name": "Light Novel",
                    "url": "/ranobe/86769-kusuriya",
                    "picture": "https://img.shikiimg.com/uploads/poster/mangas/86769/mini_alt_2x-def.jpeg",
                },
            ]
        }
        mock_shiki_parser_cls.return_value = mock_instance
        mock_get_by_id.return_value = {
            "title": "Season 2",
            "shikimori_id": "58514",
            "material_data": {
                "anime_poster_url": "https://shikimori.io/uploads/poster/animes/58514/full.jpeg",
                "poster_url": "https://st.kp.yandex.net/images/film_big/5258557.jpg",
            },
        }

        res = get_shikimori_additional_info("54492")
        self.assertIn("related", res)
        self.assertEqual(len(res["related"]), 2)
        self.assertEqual(
            res["related"][0]["picture"],
            "https://shikimori.io/uploads/poster/animes/58514/full.jpeg",
        )
        self.assertEqual(
            res["related"][1]["picture"],
            "https://img.shikiimg.com/uploads/poster/mangas/86769/mini_alt_2x-def.jpeg",
        )
        mock_get_by_id.assert_called_once_with("58514")
        mock_instance.additional_anime_info.assert_called_once_with("https://shikimori.io/animes/z54492")
        mock_store_json.assert_called_once_with("shiki_add:v2:54492", res)

    @patch("anime_dlp.core.anime_service.get_anime_by_shikimori_id")
    @patch("anime_dlp.core.anime_service.cache.get_cached_json")
    @patch("anime_dlp.core.anime_service.cache.store_json")
    @patch("anime_parsers_ru.ShikimoriParser")
    def test_get_shikimori_additional_info_falls_back_when_missing_in_kodik(
        self, mock_shiki_parser_cls, mock_store_json, mock_get_cache, mock_get_by_id
    ):
        from anime_dlp.core.anime_service import get_shikimori_additional_info

        mock_get_cache.return_value = None
        mock_instance = MagicMock()
        mock_instance.additional_anime_info.return_value = {
            "related": [
                {
                    "name": "Special",
                    "url": "/animes/z56975-ona",
                    "picture": "https://img.shikiimg.com/uploads/poster/animes/56975/main_alt_2x-111.jpeg",
                },
                {
                    "name": "Upcoming",
                    "url": "/animes/99999-upcoming",
                    "picture": "https://img.shikiimg.com/uploads/poster/animes/99999/mini_alt_2x-222.jpeg",
                },
                {
                    "name": "Special Duplicate",
                    "url": "/animes/56975-ona",
                    "picture": "https://img.shikiimg.com/uploads/poster/animes/56975/mini_alt_2x-333.jpeg",
                },
            ]
        }
        mock_shiki_parser_cls.return_value = mock_instance
        mock_get_by_id.side_effect = lambda sid: (
            {
                "shikimori_id": "56975",
                "material_data": {"poster_url": "https://shikimori.io/uploads/poster/animes/56975/full.jpeg"},
            }
            if sid == "56975"
            else None
        )

        res = get_shikimori_additional_info("54492")
        self.assertEqual(
            res["related"][0]["picture"],
            "https://shikimori.io/uploads/poster/animes/56975/full.jpeg",
        )
        self.assertEqual(
            res["related"][1]["picture"],
            "https://img.shikiimg.com/uploads/poster/animes/99999/mini_alt_2x-222.jpeg",
        )
        self.assertEqual(
            res["related"][2]["picture"],
            "https://shikimori.io/uploads/poster/animes/56975/full.jpeg",
        )
        self.assertEqual(sorted(c.args[0] for c in mock_get_by_id.call_args_list), ["56975", "99999"])
        mock_store_json.assert_called_once_with("shiki_add:v2:54492", res)

    @patch("anime_dlp.core.anime_service.cache.store_json")
    @patch("anime_dlp.core.anime_service.cache.get_cached_json")
    @patch("anime_dlp.core.http.get_session")
    def test_get_shikimori_rating_parses_api_score_and_votes(
        self, mock_get_session, mock_get_cache, mock_store_cache
    ):
        from anime_dlp import core

        mock_get_cache.return_value = None
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "id": 52991,
            "score": "8.85",
            "rates_scores_stats": [
                {"name": 10, "value": 34423},
                {"name": 9, "value": 17216},
            ],
        }
        mock_session = MagicMock()
        mock_session.get.return_value = mock_resp
        mock_get_session.return_value = mock_session

        res = core.get_shikimori_rating("z52991")
        mock_session.get.assert_called_once_with(
            "https://shikimori.io/api/animes/52991",
            timeout=(8, 15),
            headers={"Referer": None},
        )
        self.assertAlmostEqual(res["score"], 8.85)
        self.assertEqual(res["votes"], 51639)
        mock_store_cache.assert_called_once_with("shiki_rating:v1:52991", res)


if __name__ == "__main__":
    unittest.main()
