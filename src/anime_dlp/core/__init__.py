"""Ядро anime-dlp: поиск и каталог Kodik, скачивание, онлайн-плеер,
пользовательские данные (избранное, история, настройки, озвучки) и общие
клиентские утилиты (форматирование, предзагрузка, сброс кэшей, обложки жанров).

Это стабильная публичная поверхность для клиентов (CLI, anime-dlp-desktop,
anime-dlp-apple): пользуйтесь реэкспортами отсюда. Реэкспорты ленивые
(PEP 562), чтобы `import anime_dlp.core` не тянул тяжёлые зависимости
(anime_parsers_ru, requests) до первого реального обращения.
"""

import importlib
from typing import TYPE_CHECKING

_API = {
    # anime_service
    "search_anime": "anime_service",
    "get_anime_info": "anime_service",
    "get_popular_anime": "anime_service",
    "get_genre_anime": "anime_service",
    "get_anime_by_shikimori_id": "anime_service",
    "get_shikimori_additional_info": "anime_service",
    "get_shikimori_rating": "anime_service",
    "get_shikimori_reviews": "shikimori_reviews",
    "REVIEW_OPINIONS": "shikimori_reviews",
    "get_shikimori_comments": "shikimori_comments",
    "get_shikimori_topic_info": "shikimori_comments",
    # shorts
    "ShortsFeedSession": "shorts",
    "compute_clip_window": "shorts",
    "get_download_link": "anime_service",
    "reset_parser": "anime_service",
    "GENRES": "anime_service",
    # anime_info
    "extract_anime_info": "anime_info",
    "has_any_info": "anime_info",
    "build_detail_rows": "anime_info",
    "AnimeInfo": "anime_info",
    # downloader
    "download_episode": "downloader",
    "DownloadCancelled": "downloader",
    # episodes
    "download_episodes": "episodes",
    "DownloadEvents": "episodes",
    "EpisodeJob": "episodes",
    "BatchResult": "episodes",
    "plan_jobs": "episodes",
    "episode_filename": "episodes",
    "cancel_all": "episodes",
    # playback
    "PlaybackSource": "playback",
    "EpisodeSource": "playback",
    "episode_range": "playback",
    "QUALITIES": "playback",
    "DEFAULT_QUALITY": "playback",
    # client helpers
    "get_genre_poster": "genre_posters",
    "clear_all_caches": "refresh",
}

_SUBMODULES = {
    "cache",
    "http",
    "favorites",
    "watch_history",
    "settings",
    "translations",
    "token_manager",
    "jsonstore",
    "formatting",
    "prefetch",
    "refresh",
    "genre_posters",
    "shikimori_reviews",
    "shikimori_comments",
    "shorts",
}

__all__ = sorted([*_API, *_SUBMODULES])


def __getattr__(name: str):
    if name in _SUBMODULES:
        return importlib.import_module(f"anime_dlp.core.{name}")
    module = _API.get(name)
    if module is not None:
        value = getattr(importlib.import_module(f"anime_dlp.core.{module}"), name)
        globals()[name] = value  # кэшируем, чтобы не проходить __getattr__ повторно
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if TYPE_CHECKING:  # подсказки IDE/анализаторам без реального импорта
    from anime_dlp.core.anime_info import (
        AnimeInfo,
        build_detail_rows,
        extract_anime_info,
        has_any_info,
    )
    from anime_dlp.core.anime_service import (
        GENRES,
        get_anime_by_shikimori_id,
        get_anime_info,
        get_download_link,
        get_genre_anime,
        get_popular_anime,
        get_shikimori_additional_info,
        get_shikimori_rating,
        reset_parser,
        search_anime,
    )
    from anime_dlp.core.downloader import DownloadCancelled, download_episode
    from anime_dlp.core.episodes import (
        BatchResult,
        DownloadEvents,
        EpisodeJob,
        cancel_all,
        download_episodes,
        episode_filename,
        plan_jobs,
    )
    from anime_dlp.core.genre_posters import get_genre_poster
    from anime_dlp.core.playback import (
        DEFAULT_QUALITY,
        QUALITIES,
        EpisodeSource,
        PlaybackSource,
        episode_range,
    )
    from anime_dlp.core.refresh import clear_all_caches
    from anime_dlp.core.shikimori_comments import (
        get_shikimori_comments,
        get_shikimori_topic_info,
    )
    from anime_dlp.core.shikimori_reviews import (
        REVIEW_OPINIONS,
        get_shikimori_reviews,
    )
    from anime_dlp.core.shorts import (
        ShortsFeedSession,
        compute_clip_window,
    )
