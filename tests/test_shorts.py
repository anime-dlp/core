import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from anime_dlp.core import favorites, settings as app_settings, shorts


def _make_candidate(
    sid: str,
    *,
    title: str = "Test",
    kind: str = "tv",
    score: float = 8.0,
    votes: int = 20000,
    status: str = "released",
    episodes: int = 24,
    duration_minutes: int = 24,
    year: int = 2022,
    genres: list[str] | None = None,
    studios: list[str] | None = None,
    related_count: int = 2,
    franchise: str = "",
) -> shorts.AnimeCandidate:
    return shorts.AnimeCandidate(
        shikimori_id=sid,
        title=title,
        title_orig=None,
        kind=kind,
        score=score,
        votes=votes,
        status=status,
        episodes=episodes,
        episodes_aired=episodes,
        duration_minutes=duration_minutes,
        year=year,
        aired_date=f"{year}-04-01",
        rating="r",
        franchise=franchise,
        studios=studios or ["Madhouse"],
        genres=genres or ["Экшен", "Драма"],
        related_count=related_count,
        completion_ratio=0.85,
        watching_hype=0.1,
        poster_url="https://shikimori.io/poster.jpg",
        shikimori_url=f"https://shikimori.io/animes/z{sid}",
    )


class ShortsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.data_dir = self.tmp_path / "data"
        self.cache_dir = self.tmp_path / "cache"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        self.patches = [
            patch("anime_dlp.core.shorts.DATA_DIR", self.data_dir),
            patch("anime_dlp.core.settings.DATA_DIR", self.data_dir),
            patch("anime_dlp.core.favorites.DATA_DIR", self.data_dir),
            patch("anime_dlp.core.cache._META_DIR", self.cache_dir / "meta"),
            patch("anime_dlp.core.cache._IMAGES_DIR", self.cache_dir / "images"),
        ]
        for p in self.patches:
            p.start()

        shorts.reset_profile_cache()
        shorts.clear_pool_cache()
        app_settings._settings_data = None
        favorites._items = None

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shorts.reset_profile_cache()
        shorts.clear_pool_cache()
        self.tmp.cleanup()

    def test_compute_clip_window_respects_three_minute_margins(self):
        rng = random.Random(42)
        for dur in (420, 600, 1440, 5400):
            for _ in range(40):
                window = shorts.compute_clip_window(dur, rng=rng)
                self.assertIsNotNone(window)
                start, end = window
                self.assertGreaterEqual(start, 180)
                self.assertLessEqual(end, dur - 180)
                self.assertGreaterEqual(end - start, 60)
                self.assertLessEqual(end - start, 180)

        # Слишком короткие серии отклоняются
        self.assertIsNone(shorts.compute_clip_window(360, rng=rng))
        self.assertIsNone(shorts.compute_clip_window(419, rng=rng))

    def test_compute_clip_window_avoids_skip_segments(self):
        rng = random.Random(7)
        # Единственный чистый интервал внутри [180, 1260] — [400, 600]
        skips = [(180, 400), (600, 1260)]
        for _ in range(25):
            window = shorts.compute_clip_window(1440, skip_segments=skips, rng=rng)
            self.assertIsNotNone(window)
            start, end = window
            self.assertGreaterEqual(start, 400)
            self.assertLessEqual(end, 600)

    def test_normalize_filters_unsuitable_entries(self):
        # Music / CM / PV отбрасываются
        self.assertIsNone(
            shorts.normalize_shikimori_entry({"id": "1", "kind": "music", "status": "released", "duration": 24, "episodes": 1})
        )
        # Короткометражки < 8 мин отбрасываются
        self.assertIsNone(
            shorts.normalize_shikimori_entry({"id": "2", "kind": "tv", "status": "released", "duration": 5, "episodes": 12})
        )
        # Онгоинг без вышедших серий отбрасывается
        self.assertIsNone(
            shorts.normalize_shikimori_entry({"id": "3", "kind": "tv", "status": "ongoing", "duration": 24, "episodes": 12, "episodesAired": 0})
        )
        # Валидный тайтл проходит и извлекает статистику
        cand = shorts.normalize_shikimori_entry(
            {
                "id": "16498",
                "name": "Shingeki no Kyojin",
                "russian": "Атака титанов",
                "kind": "tv",
                "score": 8.6,
                "status": "released",
                "episodes": 25,
                "episodesAired": 25,
                "duration": 24,
                "airedOn": {"year": 2013, "date": "2013-04-07"},
                "rating": "r",
                "franchise": "aot",
                "studios": [{"id": "858", "name": "Wit Studio"}],
                "genres": [{"russian": "Экшен"}, {"russian": "Драма"}],
                "related": [{"anime": {"id": "2"}}, {"anime": {"id": "3"}}],
                "scoresStats": [{"score": 9, "count": 10000}],
                "statusesStats": [{"status": "completed", "count": 800}, {"status": "dropped", "count": 200}],
                "poster": {"originalUrl": "https://shikimori.io/p.jpg"},
                "url": "/animes/16498",
            }
        )
        self.assertIsNotNone(cand)
        self.assertEqual(cand.title, "Атака титанов")
        self.assertEqual(cand.votes, 10000)
        self.assertAlmostEqual(cand.completion_ratio, 0.8)
        self.assertEqual(cand.related_count, 2)
        self.assertEqual(cand.poster_url, "https://shikimori.io/p.jpg")

    def test_recommender_learns_from_likes_and_dislikes(self):
        rec = shorts.ShortsRecommender(rng=random.Random(1))
        action_a = _make_candidate("10", genres=["Экшен", "Сёнен"], studios=["MAPPA"], franchise="f1")
        action_b = _make_candidate("11", genres=["Экшен", "Сёнен"], studios=["MAPPA"], franchise="f2")
        slice_of_life = _make_candidate("20", genres=["Повседневность", "Комедия"], studios=["KyoAni"], year=2010, franchise="f3")

        shorts.record_feedback(action_a.features_dict(), "like")
        shorts.record_feedback(slice_of_life.features_dict(), "dislike")

        profile = shorts.load_profile()
        score_like_match = rec.score_candidate(action_b, profile)
        score_disliked_id = rec.score_candidate(slice_of_life, profile)
        self.assertLess(score_disliked_id, -5.0)

        # Тайтл с похожими признаками на лайк выигрывает у похожего на дизлайк
        slice_similar = _make_candidate("21", genres=["Повседневность", "Комедия"], studios=["KyoAni"], year=2010, franchise="f4")
        score_dislike_match = rec.score_candidate(slice_similar, profile)
        self.assertGreater(score_like_match, score_dislike_match)

        # Анти-повтор франшизы штрафует продолжение той же франшизы
        same_fr = _make_candidate("12", genres=["Экшен", "Сёнен"], studios=["MAPPA"], franchise="f1")
        score_same_fr = rec.score_candidate(same_fr, profile, recent_franchises=["f1"])
        self.assertLess(score_same_fr, score_like_match)

    def test_profile_and_clips_auto_advance_backup_roundtrip(self):
        c = _make_candidate("777", genres=["Фантастика"])
        shorts.record_feedback(c.features_dict(), "like")
        app_settings.set_setting("clips_auto_advance", False)

        backup = self.tmp_path / "backup.json"
        app_settings.export_all_data_to_file(backup)

        # Сброс
        shorts.reset_profile_cache()
        (self.data_dir / "shorts_profile.json").unlink(missing_ok=True)
        app_settings._settings_data = None
        (self.data_dir / app_settings.SETTINGS_FILE).unlink(missing_ok=True)

        self.assertEqual(shorts.load_profile()["liked_ids"], [])
        self.assertTrue(app_settings.get_setting("clips_auto_advance"))

        # Импорт
        self.assertTrue(app_settings.import_all_data_from_file(backup))
        self.assertIn("777", shorts.load_profile()["liked_ids"])
        self.assertFalse(app_settings.get_setting("clips_auto_advance"))

    def test_feed_session_buffers_and_refills_on_like(self):
        fake_pool = [
            _make_candidate(str(100 + i), title=f"Anime {i}", franchise=f"fr_{i}").to_cache_dict()
            for i in range(10)
        ]

        def fake_info(sid: str):
            return {
                "series_count": 12,
                "translations": [{"id": "610", "name": "AniLibria", "type": "Озвучка", "series_range": [1, 12]}],
            }

        def fake_link(sid: str, ep: int, tr_id: str):
            return f"//cdn.example/{sid}/{ep}/", 720, [(0, 90), (1320, 1410)]

        with patch("anime_dlp.core.shorts.fetch_shikimori_popular_pool_page", return_value=fake_pool), \
             patch("anime_dlp.core.prefetch.get_or_fetch", side_effect=fake_info), \
             patch("anime_dlp.core.shorts.get_download_link", side_effect=fake_link), \
             patch("anime_dlp.core.shorts._probe_mp4", return_value=True):
            session = shorts.ShortsFeedSession(preferred_quality=720, buffer_target=3)
            try:
                batch = session.next_batch(count=2)
                self.assertEqual(len(batch), 2)
                for clip in batch:
                    self.assertGreaterEqual(clip["start_sec"], 180)
                    self.assertLessEqual(clip["end_sec"], clip["est_episode_duration"] - 180)
                    self.assertGreaterEqual(clip["clip_duration"], 60)
                    self.assertLessEqual(clip["clip_duration"], 180)
                    self.assertIn("raw_item_json", clip)

                old_gen = session._generation
                fb = session.record_feedback(batch[0]["clip_id"], "like")
                self.assertTrue(fb["ok"])
                self.assertEqual(fb["reaction"], "like")
                self.assertGreater(session._generation, old_gen)
            finally:
                session.close()

    def test_next_batch_single_prefers_first_completed_and_supports_quality_override(self):
        import time

        fake_pool = [
            _make_candidate(str(200 + i), title=f"StreamAnime {i}", franchise=f"sf_{i}").to_cache_dict()
            for i in range(6)
        ]

        def fake_info(sid: str):
            return {
                "series_count": 12,
                "translations": [{"id": "610", "name": "AniLibria", "type": "Озвучка", "series_range": [1, 12]}],
            }

        def fake_link(sid: str, ep: int, tr_id: str):
            # Первый вызов искусственно задерживаем, чтобы проверить FIRST_COMPLETED
            if sid == "200":
                time.sleep(0.35)
            return f"//cdn.example/{sid}/{ep}/", 720, []

        with patch("anime_dlp.core.shorts.fetch_shikimori_popular_pool_page", return_value=fake_pool), \
             patch("anime_dlp.core.prefetch.get_or_fetch", side_effect=fake_info), \
             patch("anime_dlp.core.shorts.get_download_link", side_effect=fake_link), \
             patch("anime_dlp.core.shorts._probe_mp4", return_value=True):
            session = shorts.ShortsFeedSession(preferred_quality=720, buffer_target=4)
            try:
                session.warm_up()
                # Запрашиваем 1 клип в ускоренном качестве 360p
                fast_batch = session.next_batch(count=1, preferred_quality=360)
                self.assertEqual(len(fast_batch), 1)
                fast_clip = fast_batch[0]
                self.assertEqual(fast_clip["picked_quality"], 360)
                self.assertIn("360.mp4", fast_clip["stream_url"])
                # Все качества сохранены для последующего фонового апгрейда
                self.assertIn("720", fast_clip["stream_urls"])
                self.assertIn("720", fast_clip["hls_urls"])

                # Следующий запрос в обычном качестве возвращает 720p
                hq_batch = session.next_batch(count=1, preferred_quality=720)
                self.assertEqual(len(hq_batch), 1)
                self.assertEqual(hq_batch[0]["picked_quality"], 720)
                self.assertIn("720.mp4", hq_batch[0]["stream_url"])
            finally:
                session.close()

    def test_scoped_anime_session_generates_infinite_non_overlapping_clips_and_caches_links(self):
        raw_item = {
            "title": "Стальной алхимик: Братство",
            "shikimori_id": "5114",
            "year": 2009,
            "type": "anime-serial",
            "material_data": {
                "anime_kind": "tv",
                "anime_status": "released",
                "anime_genres": ["Сёнен", "Экшен"],
                "anime_studios": ["Bones"],
                "shikimori_rating": 9.1,
                "episodes_total": 3,
                "duration": 24,
            },
        }
        tr = {"id": "610", "name": "AniLibria", "type": "Озвучка", "series_range": [1, 3]}

        link_calls: list[int] = []

        def fake_link(sid: str, ep: int, tr_id: str):
            self.assertEqual(sid, "5114")
            self.assertEqual(tr_id, "610")
            link_calls.append(ep)
            return f"//cdn.example/5114/{ep}/", 720, [(0, 90), (1320, 1410)]

        with patch("anime_dlp.core.prefetch.get_or_fetch", return_value={"series_count": 3, "translations": [tr]}), \
             patch("anime_dlp.core.shorts.get_download_link", side_effect=fake_link), \
             patch("anime_dlp.core.shorts._probe_mp4", return_value=True):
            session = shorts.ShortsFeedSession(preferred_quality=720, buffer_target=3, anime_item=raw_item, translation=tr)
            try:
                # 6 клипов = 2 полных круга по 3 сериям
                clips = [session.next_batch(count=1)[0] for _ in range(6)]
                self.assertEqual(len(clips), 6)
                for c in clips:
                    self.assertEqual(c["shikimori_id"], "5114")
                    self.assertEqual(c["translation_id"], "610")
                    self.assertGreaterEqual(c["start_sec"], 180)
                    self.assertLessEqual(c["end_sec"], 1440 - 180)

                # Все 3 серии должны быть выбраны в первом круге, без повторных запросов к Kodik
                self.assertEqual(set(link_calls), {1, 2, 3})
                self.assertEqual(len(link_calls), 3)

                # Лайк не должен сбрасывать буфер моно-ленты
                old_gen = session._generation
                fb = session.record_feedback(clips[0]["clip_id"], "like")
                self.assertTrue(fb["ok"])
                self.assertEqual(session._generation, old_gen)
            finally:
                session.close()

    def test_prefetch_idle_tracking_clears_on_exception(self):
        import threading
        from anime_dlp.core import prefetch

        prefetch.clear()
        self.assertTrue(prefetch.is_idle())
        self.assertEqual(prefetch.pending_count(), 0)

        started = threading.Event()
        release = threading.Event()

        def slow_fail(sid: str):
            started.set()
            release.wait(timeout=2.0)
            raise RuntimeError("boom")

        with patch("anime_dlp.core.prefetch.get_anime_info", side_effect=slow_fail):
            prefetch.prefetch("900001")
            self.assertTrue(started.wait(timeout=1.0))
            self.assertFalse(prefetch.is_idle())
            self.assertEqual(prefetch.pending_count(), 1)
            self.assertFalse(prefetch.wait_until_idle(timeout=0.05))
            release.set()
            self.assertTrue(prefetch.wait_until_idle(timeout=2.0, quiet_seconds=0.0))
            self.assertTrue(prefetch.is_idle())
            self.assertEqual(prefetch.pending_count(), 0)

    def test_background_prefetch_respects_setting_and_waits_for_card_prefetch(self):
        import threading
        import time
        from anime_dlp.core import prefetch, refresh

        fake_pool = [
            _make_candidate(str(300 + i), title=f"BgAnime {i}", franchise=f"bf_{i}").to_cache_dict()
            for i in range(6)
        ]

        # 1. При выключенной опции ничего не запускается
        app_settings.set_setting("clips_prefetch", False)
        self.assertFalse(shorts.start_background_prefetch(target_count=2, quiet_seconds=0.0))
        self.assertEqual(shorts.prefetched_clips_count(), 0)

        # 2. При включённой опции фоновый предзагрузчик ждёт завершения prefetch.prefetch()
        app_settings.set_setting("clips_prefetch", True)
        gate_started = threading.Event()
        gate_release = threading.Event()
        resolve_times: list[float] = []
        info_finished_at = {"t": 0.0}

        def slow_card_info(sid: str):
            gate_started.set()
            gate_release.wait(timeout=2.0)
            info_finished_at["t"] = time.monotonic()
            return {"series_count": 12, "translations": []}

        def fake_info(sid: str):
            return {
                "series_count": 12,
                "translations": [{"id": "610", "name": "AniLibria", "type": "Озвучка", "series_range": [1, 12]}],
            }

        def fake_link(sid: str, ep: int, tr_id: str):
            resolve_times.append(time.monotonic())
            return f"//cdn.example/{sid}/{ep}/", 720, []

        with patch("anime_dlp.core.prefetch.get_anime_info", side_effect=slow_card_info), \
             patch("anime_dlp.core.shorts.fetch_shikimori_popular_pool_page", return_value=fake_pool), \
             patch("anime_dlp.core.prefetch.get_or_fetch", side_effect=fake_info), \
             patch("anime_dlp.core.shorts.get_download_link", side_effect=fake_link), \
             patch("anime_dlp.core.shorts._probe_mp4", return_value=True):
            prefetch.clear()
            prefetch.prefetch("900002")
            self.assertTrue(gate_started.wait(timeout=1.0))

            self.assertTrue(shorts.start_background_prefetch(target_count=2, quiet_seconds=0.0))
            time.sleep(0.12)
            # Пока карточка ещё грузится, клипы не начали резолвиться
            self.assertEqual(resolve_times, [])

            gate_release.set()
            deadline = time.monotonic() + 4.0
            while shorts.prefetched_clips_count() < 2 and time.monotonic() < deadline:
                time.sleep(0.05)

            self.assertEqual(shorts.prefetched_clips_count(), 2)
            self.assertGreaterEqual(resolve_times[0], info_finished_at["t"])
            # История просмотренных не засоряется фоновой предзагрузкой
            self.assertEqual(shorts.load_profile()["recent_clips"], [])

            # refresh.clear_all_caches() сбрасывает и пул, и очередь предзагрузки клипов
            refresh.clear_all_caches()
            self.assertEqual(shorts.prefetched_clips_count(), 0)

    def test_session_consumes_prefetched_clips_on_start(self):
        fake_pool = [
            _make_candidate(str(400 + i), title=f"PreAnime {i}", franchise=f"pf_{i}").to_cache_dict()
            for i in range(4)
        ]
        preloaded_clip = {
            "clip_id": "pre1",
            "shikimori_id": "400",
            "title": "PreAnime 0",
            "genres": ["Экшен"],
            "episode": 3,
            "est_episode_duration": 1440,
            "start_sec": 300,
            "end_sec": 420,
            "clip_duration": 120,
            "qualities": [360, 720],
            "picked_quality": 720,
            "stream_url": "https://cdn.example/720.mp4",
            "hls_url": "https://cdn.example/720.m3u8",
            "stream_urls": {"360": "https://cdn.example/360.mp4", "720": "https://cdn.example/720.mp4"},
            "hls_urls": {"360": "https://cdn.example/360.m3u8", "720": "https://cdn.example/720.m3u8"},
            "_features": _make_candidate("400", franchise="pf_0").features_dict(),
        }
        shorts.clear_prefetch_cache()
        with shorts._bg_lock:
            shorts._bg_ready_queue.append(preloaded_clip)
            shorts._bg_queued_sids.add("400")

        self.assertEqual(shorts.prefetched_clips_count(), 1)
        with patch("anime_dlp.core.shorts.fetch_shikimori_popular_pool_page", return_value=fake_pool):
            session = shorts.ShortsFeedSession(preferred_quality=720, buffer_target=2)
            try:
                self.assertEqual(shorts.prefetched_clips_count(), 0)
                batch = session.next_batch(count=1)
                self.assertEqual(len(batch), 1)
                self.assertEqual(batch[0]["clip_id"], "pre1")
                self.assertIn("400", session._queued_sids_history)
            finally:
                session.close()


if __name__ == "__main__":
    unittest.main()
