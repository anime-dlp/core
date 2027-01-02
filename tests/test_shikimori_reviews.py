import unittest
from unittest.mock import MagicMock, patch

from anime_dlp import core
from anime_dlp.core.shikimori_reviews import (
    _build_reviews_url,
    _extract_numeric_id,
    clear_slug_cache,
    get_shikimori_reviews,
    parse_shikimori_reviews_html,
)

SAMPLE_REVIEWS_HTML = """
<html>
<body>
  <div class="navigation">
    <div class="navigation-node navigation-node-all is-active" data-opinion="">
      <div class="label"><span>Все отзывы</span></div>
      <div class="count">237</div>
    </div>
    <div class="navigation-node navigation-node-positive" data-opinion="positive">
      <div class="label"><span>Положительные</span></div>
      <div class="count">149</div>
    </div>
    <div class="navigation-node navigation-node-neutral" data-opinion="neutral">
      <div class="label"><span>Нейтральные</span></div>
      <div class="count">49</div>
    </div>
    <div class="navigation-node navigation-node-negative" data-opinion="negative">
      <div class="label"><span>Отрицательные</span></div>
      <div class="count">39</div>
    </div>
  </div>
  <div class="content-node is-active">
    <article id="653018" class="b-topic b-review-topic" data-user_nickname="Kadonnut">
      <header>
        <a class="author-link" href="/Kadonnut">
          <img src="https://img.shikiimg.com/system/users/x48/1767685.png"
               srcset="https://img.shikiimg.com/system/users/x80/1767685.png 2x" />
        </a>
        <div class="review-details">
          <a class="name" href="/Kadonnut">Kadonnut</a>
          <div class="b-status-line">
            <span class="b-critique_votes">
              <span class="votes-for">14</span><span>/</span><span class="votes-against">23</span>
            </span>
            <span class="comments">2</span>
            <div class="section created_at"><time datetime="2026-12-10T11:10:13+03:00">10 декабря 2026</time></div>
          </div>
          <div class="review-info">
            <div class="opinion negative"></div>
            <div class="label negative">Отрицательный</div>
            <div class="user-rate">
              <div class="b-rate"><div class="stars score score-2"></div></div>
              <div class="b-add_to_list dropped"><div class="status-name" data-text="Брошено"></div></div>
            </div>
          </div>
        </div>
      </header>
      <div class="body" itemprop="text">
        Первый абзац.<br><br>Второй абзац.
        <div class="b-spoiler_block"><span>Спойлер</span><div>Скрытый текст</div></div>
        <div class="b-replies"><a class="b-mention">@ user1</a></div>
      </div>
    </article>
    <article id="652393" class="b-topic b-review-topic">
      <header>
        <a class="author-link" href="/nikitochque">
          <img src="https://img.shikiimg.com/system/users/x48/1338952.png" />
        </a>
        <div class="review-details">
          <a class="name" href="/nikitochque">nikitochque</a>
          <div class="b-status-line">
            <span class="b-critique_votes">
              <span class="votes-for">7</span><span>/</span><span class="votes-against">9</span>
            </span>
            <span class="comments">7</span>
            <div class="section created_at"><time datetime="2026-12-05T00:45:04+03:00">5 декабря 2026</time></div>
          </div>
          <div class="review-info">
            <div class="opinion positive"></div>
            <div class="label positive">Положительный</div>
            <div class="user-rate">
              <div class="b-rate"><div class="stars score score-9"></div></div>
              <div class="b-add_to_list completed"><div class="status-name" data-text="Просмотрено"></div></div>
            </div>
          </div>
        </div>
      </header>
      <div class="body" itemprop="text">Отличное аниме!</div>
    </article>
  </div>
  <a class="next" href="/animes/52991/reviews/page/2">Вперёд →</a>
</body>
</html>
"""


class ShikimoriReviewsTests(unittest.TestCase):
    def setUp(self):
        clear_slug_cache()

    def tearDown(self):
        clear_slug_cache()

    def test_extract_numeric_id_and_build_url(self):
        self.assertEqual(_extract_numeric_id("z52991"), "52991")
        self.assertEqual(
            _extract_numeric_id(None, "https://shikimori.one/animes/z52991-frieren"),
            "52991",
        )
        self.assertEqual(
            _build_reviews_url("52991", "all", 1),
            "https://shikimori.io/animes/52991/reviews",
        )
        self.assertEqual(
            _build_reviews_url("52991", "positive", 2),
            "https://shikimori.io/animes/52991/reviews/positive/page/2",
        )

    def test_parse_shikimori_reviews_html(self):
        data = parse_shikimori_reviews_html(SAMPLE_REVIEWS_HTML, opinion="all", page=1)
        self.assertEqual(
            data["counts"],
            {"all": 237, "positive": 149, "neutral": 49, "negative": 39},
        )
        self.assertTrue(data["has_next"])
        self.assertEqual(len(data["reviews"]), 2)

        first = data["reviews"][0]
        self.assertEqual(first["id"], "653018")
        self.assertEqual(first["author"], "Kadonnut")
        self.assertEqual(
            first["avatar_url"],
            "https://img.shikiimg.com/system/users/x80/1767685.png",
        )
        self.assertEqual(first["opinion"], "negative")
        self.assertEqual(first["opinion_label"], "Отрицательный")
        self.assertEqual(first["author_score"], 2)
        self.assertEqual(first["author_status"], "Брошено")
        self.assertEqual(first["author_status_key"], "dropped")
        self.assertEqual(first["votes_for"], 14)
        self.assertEqual(first["votes_against"], 23)
        self.assertEqual(first["comments_count"], 2)
        self.assertEqual(first["created_at"], "10 декабря 2026")
        self.assertIn("Первый абзац.", first["body"])
        self.assertIn("Второй абзац.", first["body"])
        self.assertIn("[Спойлер: Скрытый текст]", first["body"])
        self.assertNotIn("@ user1", first["body"])

        second = data["reviews"][1]
        self.assertEqual(second["opinion"], "positive")
        self.assertEqual(second["author_score"], 9)
        self.assertEqual(second["author_status"], "Просмотрено")
        self.assertEqual(second["author_status_key"], "completed")

    @patch("anime_dlp.core.shikimori_reviews.cache.store_json")
    @patch("anime_dlp.core.shikimori_reviews.cache.get_cached_json")
    @patch("anime_dlp.core.shikimori_reviews.get_session")
    def test_get_shikimori_reviews_fetches_and_caches(
        self, mock_get_session, mock_get_cache, mock_store_cache
    ):
        mock_get_cache.return_value = None
        mock_resp = MagicMock()
        mock_resp.text = SAMPLE_REVIEWS_HTML
        mock_resp.raise_for_status.return_value = None
        mock_session = MagicMock()
        mock_session.get.return_value = mock_resp
        mock_get_session.return_value = mock_session

        result = core.get_shikimori_reviews("z52991", opinion="negative", page=2)
        mock_session.get.assert_called_once_with(
            "https://shikimori.io/animes/52991/reviews/negative/page/2",
            timeout=(10, 20),
            headers={"Referer": None},
        )
        self.assertEqual(len(result["reviews"]), 2)
        mock_store_cache.assert_called_once()

    @patch("anime_dlp.core.shikimori_reviews.cache.store_json")
    @patch("anime_dlp.core.shikimori_reviews.cache.get_cached_json", return_value=None)
    @patch("anime_dlp.core.shikimori_reviews.get_session")
    def test_get_shikimori_reviews_falls_back_to_z_prefix_and_caches_slug(
        self, mock_get_session, _mock_get_cache, _mock_store_cache
    ):
        resp_404 = MagicMock()
        resp_404.status_code = 404
        resp_404.url = "https://shikimori.io/animes/5114/reviews"

        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.url = "https://shikimori.io/animes/z5114-fullmetal-alchemist-brotherhood/reviews"
        resp_200.text = SAMPLE_REVIEWS_HTML
        resp_200.raise_for_status.return_value = None

        mock_session = MagicMock()
        mock_session.get.side_effect = [resp_404, resp_200, resp_200]
        mock_get_session.return_value = mock_session

        res1 = get_shikimori_reviews("5114", opinion="all", page=1)
        self.assertEqual(len(res1["reviews"]), 2)
        self.assertEqual(
            [c.args[0] for c in mock_session.get.call_args_list],
            [
                "https://shikimori.io/animes/5114/reviews",
                "https://shikimori.io/animes/z5114/reviews",
            ],
        )

        # Повторный запрос должен сразу использовать закэшированный канонический слаг
        res2 = get_shikimori_reviews("5114", opinion="positive", page=2)
        self.assertEqual(len(res2["reviews"]), 2)
        self.assertEqual(
            mock_session.get.call_args_list[-1].args[0],
            "https://shikimori.io/animes/z5114-fullmetal-alchemist-brotherhood/reviews/positive/page/2",
        )

    @patch("anime_dlp.core.shikimori_reviews.cache.store_json")
    @patch("anime_dlp.core.shikimori_reviews.cache.get_cached_json", return_value=None)
    @patch("anime_dlp.core.shikimori_reviews.get_session")
    def test_get_shikimori_reviews_falls_back_to_api_canonical_slug(
        self, mock_get_session, _mock_get_cache, _mock_store_cache
    ):
        resp_404 = MagicMock()
        resp_404.status_code = 404

        resp_api = MagicMock()
        resp_api.status_code = 200
        resp_api.raise_for_status.return_value = None
        resp_api.json.return_value = {"url": "/animes/x5114-fullmetal-alchemist-brotherhood"}

        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.url = "https://shikimori.io/animes/x5114-fullmetal-alchemist-brotherhood/reviews"
        resp_200.text = SAMPLE_REVIEWS_HTML
        resp_200.raise_for_status.return_value = None

        mock_session = MagicMock()
        mock_session.get.side_effect = [resp_404, resp_404, resp_api, resp_200]
        mock_get_session.return_value = mock_session

        res = get_shikimori_reviews("5114", opinion="all", page=1)
        self.assertEqual(len(res["reviews"]), 2)
        self.assertEqual(
            [c.args[0] for c in mock_session.get.call_args_list],
            [
                "https://shikimori.io/animes/5114/reviews",
                "https://shikimori.io/animes/z5114/reviews",
                "https://shikimori.io/api/animes/5114",
                "https://shikimori.io/animes/x5114-fullmetal-alchemist-brotherhood/reviews",
            ],
        )

    @patch("anime_dlp.core.shikimori_reviews.cache.store_json")
    @patch("anime_dlp.core.shikimori_reviews.cache.get_cached_json", return_value=None)
    @patch("anime_dlp.core.shikimori_reviews.get_session")
    def test_get_shikimori_reviews_uses_slug_from_shikimori_url_directly(
        self, mock_get_session, _mock_get_cache, _mock_store_cache
    ):
        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.url = "https://shikimori.io/animes/z5114-fullmetal-alchemist-brotherhood/reviews"
        resp_200.text = SAMPLE_REVIEWS_HTML
        resp_200.raise_for_status.return_value = None

        mock_session = MagicMock()
        mock_session.get.return_value = resp_200
        mock_get_session.return_value = mock_session

        res = get_shikimori_reviews(
            "5114",
            "https://shikimori.one/animes/z5114-fullmetal-alchemist-brotherhood",
        )
        self.assertEqual(len(res["reviews"]), 2)
        mock_session.get.assert_called_once_with(
            "https://shikimori.io/animes/z5114-fullmetal-alchemist-brotherhood/reviews",
            timeout=(10, 20),
            headers={"Referer": None},
        )


if __name__ == "__main__":
    unittest.main()
