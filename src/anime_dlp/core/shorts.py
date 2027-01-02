"""Рекомендательный движок и лента коротких отрывков («Клипы») 1–3 мин.

100% pure-Python модуль без привязки к GUI:
- Загружает пул популярных аниме с Shikimori GraphQL (с fallback на REST).
- Строит многофакторную оценку по рейтингу, статистике оценок/статусов,
  жанрам/темам, студиям, году, формату/числу серий, продолжительности,
  количеству связанных тайтлов, статусу (released/ongoing) и возрастному рейтингу.
- Хранит профиль предпочтений пользователя в `DATA_DIR/shorts_profile.json`
  (отдельно от `watched.json`, мягко инициализируется из `favorites` и
  `watch_history` на холодном старте).
- Выбирает случайное 1–3 минутное окно строго за пределами первых и последних
  3 минут серии (и по возможности в обход OP/ED `skip_segments`).
- Поддерживает фоновую предзагрузку буфера клипов через `ThreadPoolExecutor`
  и пересчёт хвоста очереди после лайка/дизлайка.
"""

from __future__ import annotations

import copy
import json
import math
import random
import threading
import time
import uuid
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from anime_dlp.config import DATA_DIR, SHORTS_PROFILE_FILE
from anime_dlp.core import cache, favorites, prefetch, settings, translations, watch_history
from anime_dlp.core.anime_info import extract_anime_info
from anime_dlp.core.anime_service import get_download_link
from anime_dlp.core.http import TIMEOUT, get_session
from anime_dlp.core.jsonstore import load_json_file, save_json_file
from anime_dlp.core.playback import DEFAULT_QUALITY, QUALITIES, EpisodeSource, episode_range

EDGE_MARGIN_SECONDS = 180
MIN_CLIP_SECONDS = 60
MAX_CLIP_SECONDS = 180
MIN_EPISODE_DURATION_SECONDS = 480  # 8 минут минимум для отбора кандидатов

_SHIKIMORI_HOST = "https://shikimori.io"
_SHIKIMORI_GQL_URL = f"{_SHIKIMORI_HOST}/api/graphql"
_SHIKIMORI_HEADERS = {
    "Referer": None,
    "User-Agent": "anime-dlp",
    "Content-Type": "application/json",
}
_SHIKIMORI_REST_HEADERS = {"Referer": None, "User-Agent": "anime-dlp"}

_EXCLUDED_KINDS = frozenset({"music", "cm", "pv"})
_POOL_PAGE_SIZE = 50
_MAX_POOL_PAGES = 10
_POOL_TTL_SECONDS = 24 * 3600
_UNAVAIL_TTL_SECONDS = 24 * 3600
_WEIGHT_MIN = -3.0
_WEIGHT_MAX = 3.0
_WEIGHT_DECAY = 0.985
_RECENT_LIMIT = 120
_NO_REPEAT_SIDS = 25
_NO_REPEAT_FRANCHISE = 5

_WEIGHT_AXES = (
    "genre_weights",
    "studio_weights",
    "era_weights",
    "status_weights",
    "format_weights",
    "duration_weights",
    "related_weights",
    "rating_weights",
)

_GQL_QUERY = """
query PopularClipsPool($page: Int!, $limit: Int!) {
  animes(order: popularity, status: "released,ongoing", limit: $limit, page: $page, censored: true) {
    id
    name
    russian
    kind
    score
    status
    episodes
    episodesAired
    duration
    airedOn { year date }
    rating
    franchise
    studios { id name }
    genres { id name russian kind }
    related { relationKind anime { id } }
    scoresStats { score count }
    statusesStats { status count }
    poster { originalUrl mainUrl }
    url
  }
}
"""

# --- In-memory кэш пула Shikimori (очищается из refresh.clear_all_caches) ----
_pool_lock = threading.Lock()
_pool_pages_mem: dict[int, list[dict]] = {}
_last_gql_request_at = 0.0
_gql_rate_lock = threading.Lock()

# --- Счётчик активных интерактивных (не-scoped) сессий клипов ---------------
_active_sessions_lock = threading.Lock()
_active_sessions_count = 0

# --- Низкоприоритетная фоновая предзагрузка клипов ---------------------------
_BG_PREFETCH_TARGET = 4
_bg_lock = threading.Lock()
_bg_generation = 0
_bg_stop_event = threading.Event()
_bg_ready_queue: deque[dict] = deque()
_bg_queued_sids: set[str] = set()
_bg_thread: threading.Thread | None = None

# --- Профиль пользователя ----------------------------------------------------
_profile_lock = threading.Lock()
_profile_data: dict | None = None


def _profile_path() -> Path:
    return DATA_DIR / SHORTS_PROFILE_FILE


def _empty_profile() -> dict:
    data: dict[str, Any] = {
        "version": 1,
        "feedback_count": 0,
        "score_pref": {"sum": 0.0, "count": 0},
        "liked_ids": [],
        "disliked_ids": [],
        "recent_clips": [],
    }
    for axis in _WEIGHT_AXES:
        data[axis] = {}
    return data


def _normalize_profile(raw: Any) -> dict:
    profile = _empty_profile()
    if not isinstance(raw, dict):
        return profile
    for axis in _WEIGHT_AXES:
        src = raw.get(axis)
        if isinstance(src, dict):
            cleaned: dict[str, float] = {}
            for k, v in src.items():
                try:
                    fv = float(v)
                    if math.isfinite(fv) and abs(fv) > 1e-6:
                        cleaned[str(k)] = max(_WEIGHT_MIN, min(_WEIGHT_MAX, fv))
                except (TypeError, ValueError):
                    continue
            profile[axis] = cleaned

    sp = raw.get("score_pref")
    if isinstance(sp, dict):
        try:
            profile["score_pref"] = {
                "sum": float(sp.get("sum", 0.0) or 0.0),
                "count": max(0, int(sp.get("count", 0) or 0)),
            }
        except (TypeError, ValueError):
            pass

    for key in ("liked_ids", "disliked_ids"):
        val = raw.get(key)
        if isinstance(val, list):
            seen: set[str] = set()
            out: list[str] = []
            for entry in val:
                s = str(entry).strip()
                if s and s not in seen:
                    seen.add(s)
                    out.append(s)
            profile[key] = out

    recent = raw.get("recent_clips")
    if isinstance(recent, list):
        profile["recent_clips"] = [
            entry for entry in recent[-_RECENT_LIMIT:] if isinstance(entry, dict)
        ]

    try:
        profile["feedback_count"] = max(0, int(raw.get("feedback_count", 0) or 0))
    except (TypeError, ValueError):
        profile["feedback_count"] = 0

    return profile


def _load_profile_locked() -> dict:
    global _profile_data
    if _profile_data is None:
        raw = load_json_file(_profile_path(), None)
        _profile_data = _normalize_profile(raw)
    return _profile_data


def _save_profile_locked() -> None:
    save_json_file(_profile_path(), _profile_data, indent=2)


def load_profile() -> dict:
    with _profile_lock:
        return copy.deepcopy(_load_profile_locked())


def replace_profile(data: dict) -> None:
    global _profile_data
    with _profile_lock:
        _profile_data = _normalize_profile(data)
        _save_profile_locked()


def reset_profile_cache() -> None:
    global _profile_data
    with _profile_lock:
        _profile_data = None


def clear_pool_cache() -> None:
    """Сбрасывает in-memory кэш пула Shikimori и очередь фоновой предзагрузки
    клипов (не затрагивает профиль пользователя)."""
    with _pool_lock:
        _pool_pages_mem.clear()
    clear_prefetch_cache()


def _has_active_interactive_session() -> bool:
    with _active_sessions_lock:
        return _active_sessions_count > 0


def _is_bg_cancelled(gen: int) -> bool:
    if _bg_stop_event.is_set():
        return True
    with _bg_lock:
        if gen != _bg_generation:
            return True
    if _has_active_interactive_session():
        return True
    if not settings.get_setting("clips_prefetch", True):
        return True
    return False


def _wait_for_low_priority_slot(gen: int, quiet_seconds: float) -> bool:
    while True:
        if _is_bg_cancelled(gen):
            return False
        if prefetch.wait_until_idle(timeout=0.5, quiet_seconds=quiet_seconds):
            return not _is_bg_cancelled(gen)


def _bg_resolve_one_clip(
    pool_candidates: list[AnimeCandidate],
    recommender: ShortsRecommender,
    rng: random.Random,
    preferred_quality: int,
    exclude_sids: set[str],
    queued_sids: list[str],
    queued_franchises: list[str],
    last_genres: list[str],
) -> tuple[dict, AnimeCandidate] | None:
    profile = load_profile()
    recent_clips = profile.get("recent_clips") or []
    recent_sids = [str(r.get("sid") or "") for r in recent_clips if r.get("sid")]
    recent_fr = [str(r.get("franchise") or "") for r in recent_clips if r.get("franchise")]
    shown_pairs = {
        (str(r.get("sid")), int(r.get("ep", -1)))
        for r in recent_clips
    }

    local_exclude = set(exclude_sids)
    for _ in range(6):
        cand = recommender.pick_next_candidate(
            pool_candidates,
            profile,
            exclude_sids=local_exclude,
            recent_sids_order=recent_sids + queued_sids,
            recent_franchises=recent_fr + queued_franchises,
            prev_genres=last_genres,
        )
        if cand is None:
            return None
        sid = cand.shikimori_id
        local_exclude.add(sid)

        if cache.get_cached_json(f"shorts_unavail:v1:{sid}", max_age=_UNAVAIL_TTL_SECONDS):
            continue
        try:
            info_res = prefetch.get_or_fetch(sid)
        except Exception:
            try:
                cache.store_json(f"shorts_unavail:v1:{sid}", True)
            except Exception:
                pass
            continue
        translations_raw = (info_res or {}).get("translations") or []
        if not translations_raw:
            try:
                cache.store_json(f"shorts_unavail:v1:{sid}", True)
            except Exception:
                pass
            continue
        series_count = (info_res or {}).get("series_count")
        tr = _pick_translation(translations_raw, sid)
        if tr is None or not tr.get("id"):
            continue
        eps = episode_range(series_count, tr) or [0]
        unseen_eps = [ep for ep in eps if (sid, ep) not in shown_pairs]
        chosen_ep = rng.choice(unseen_eps or eps)
        try:
            link, max_quality, skip = get_download_link(sid, chosen_ep, str(tr["id"]))
        except Exception:
            continue
        if not link:
            continue
        skip_segments = tuple((int(a), int(b)) for a, b in (skip or []) if b > a)
        est_dur = cand.est_episode_duration_sec
        if est_dur < MIN_EPISODE_DURATION_SECONDS:
            est_dur = 24 * 60
        window = compute_clip_window(est_dur, skip_segments=skip_segments, rng=rng)
        if window is None:
            continue
        start_sec, end_sec = window
        max_q = int(max_quality)
        supports_mp4 = _probe_mp4(link, max_q)
        ep_src = EpisodeSource(
            episode=chosen_ep,
            link=link,
            max_quality=max_q,
            skip_segments=skip_segments,
            supports_mp4=supports_mp4,
        )
        picked_q = ep_src.pick_quality(preferred_quality)
        raw_item = _build_raw_item(cand)
        clip = {
            "clip_id": uuid.uuid4().hex[:12],
            "shikimori_id": sid,
            "title": cand.title,
            "title_orig": cand.title_orig,
            "year": cand.year,
            "score": cand.score if cand.score > 0 else None,
            "status": cand.status,
            "kind": cand.kind,
            "genres": list(cand.genres),
            "studios": list(cand.studios),
            "related_count": cand.related_count,
            "poster_url": cand.poster_url,
            "shikimori_url": cand.shikimori_url,
            "episode": int(chosen_ep),
            "series_count": int(series_count) if series_count is not None else 0,
            "translation_id": str(tr["id"]),
            "translation_name": str(tr.get("name") or ""),
            "translation_type": str(tr.get("type") or ""),
            "translation_raw_json": json.dumps(tr, ensure_ascii=False),
            "qualities": list(ep_src.qualities),
            "picked_quality": picked_q,
            "stream_url": ep_src.stream_url(picked_q),
            "hls_url": ep_src.hls_url(picked_q),
            "supports_mp4": bool(ep_src.supports_mp4),
            "stream_urls": {str(q): ep_src.stream_url(q) for q in ep_src.qualities},
            "hls_urls": {str(q): ep_src.hls_url(q) for q in ep_src.qualities},
            "start_sec": int(start_sec),
            "end_sec": int(end_sec),
            "clip_duration": int(end_sec - start_sec),
            "est_episode_duration": int(est_dur),
            "skip_segments": [[int(a), int(b)] for a, b in skip_segments],
            "reaction": None,
            "is_favorite": favorites.is_favorite(sid),
            "raw_item_json": json.dumps(raw_item, ensure_ascii=False),
            "_features": cand.features_dict(),
        }
        return clip, cand
    return None


def _bg_prefetch_worker(
    gen: int,
    target_count: int,
    preferred_quality: int,
    quiet_seconds: float,
) -> None:
    global _bg_thread
    try:
        recommender = ShortsRecommender()
        rng = random.Random()
        pool_candidates: list[AnimeCandidate] = []
        seen_pool: set[str] = set()
        queued_sids: list[str] = []
        queued_franchises: list[str] = []
        last_genres: list[str] = []

        if not _wait_for_low_priority_slot(gen, quiet_seconds):
            return

        for page in (1, 2):
            if not _wait_for_low_priority_slot(gen, quiet_seconds):
                return
            try:
                raw_page = fetch_shikimori_popular_pool_page(page, _POOL_PAGE_SIZE)
            except Exception:
                break
            if not raw_page:
                break
            for entry in raw_page:
                cand = AnimeCandidate.from_cache_dict(entry)
                if cand.shikimori_id and cand.shikimori_id not in seen_pool:
                    pool_candidates.append(cand)
                    seen_pool.add(cand.shikimori_id)

        if not pool_candidates:
            return

        while True:
            if not _wait_for_low_priority_slot(gen, quiet_seconds):
                return
            with _bg_lock:
                if gen != _bg_generation or len(_bg_ready_queue) >= target_count:
                    return
                exclude = set(_bg_queued_sids)
            resolved = _bg_resolve_one_clip(
                pool_candidates,
                recommender,
                rng,
                preferred_quality,
                exclude,
                queued_sids,
                queued_franchises,
                last_genres,
            )
            if resolved is None:
                return
            clip, cand = resolved
            with _bg_lock:
                if gen != _bg_generation or _bg_stop_event.is_set():
                    return
                if cand.shikimori_id not in _bg_queued_sids:
                    _bg_ready_queue.append(clip)
                    _bg_queued_sids.add(cand.shikimori_id)
                    queued_sids.append(cand.shikimori_id)
                    if cand.franchise:
                        queued_franchises.append(cand.franchise)
                    last_genres = list(cand.genres)
                if len(_bg_ready_queue) >= target_count:
                    return
            # Вежливая пауза между фоновыми клипами, чтобы не мешать UI/сети
            if _bg_stop_event.wait(0.35):
                return
    finally:
        with _bg_lock:
            if _bg_thread is threading.current_thread():
                _bg_thread = None


def start_background_prefetch(
    target_count: int = _BG_PREFETCH_TARGET,
    preferred_quality: int = DEFAULT_QUALITY,
    quiet_seconds: float = 1.5,
) -> bool:
    """Запускает низкоприоритетную фоновую предзагрузку клипов в одном потоке.

    Не стартует, если опция `clips_prefetch` выключена или уже открыта активная
    интерактивная лента клипов. Возвращает True, если предзагрузка активна или буфер уже полон."""
    global _bg_thread, _bg_generation
    target = max(1, min(10, int(target_count)))
    if not settings.get_setting("clips_prefetch", True):
        return False
    if _has_active_interactive_session():
        return False

    with _bg_lock:
        if len(_bg_ready_queue) >= target:
            return True
        if _bg_thread is not None and _bg_thread.is_alive():
            return True
        _bg_generation += 1
        gen = _bg_generation
        _bg_stop_event.clear()
        worker = threading.Thread(
            target=_bg_prefetch_worker,
            args=(gen, target, int(preferred_quality or DEFAULT_QUALITY), max(0.0, float(quiet_seconds))),
            name="shorts-bg-prefetch",
            daemon=True,
        )
        _bg_thread = worker
        worker.start()
        return True


def cancel_background_prefetch(*, clear_queue: bool = False) -> None:
    """Останавливает фоновую предзагрузку клипов; при `clear_queue=True` очищает буфер."""
    global _bg_generation
    with _bg_lock:
        _bg_generation += 1
        _bg_stop_event.set()
        if clear_queue:
            _bg_ready_queue.clear()
            _bg_queued_sids.clear()


def clear_prefetch_cache() -> None:
    """Полностью останавливает и очищает буфер фоновой предзагрузки клипов."""
    cancel_background_prefetch(clear_queue=True)


def prefetched_clips_count() -> int:
    """Количество готовых клипов в фоновом предзагруженном буфере."""
    with _bg_lock:
        return len(_bg_ready_queue)


def consume_prefetched_clips(max_count: int | None = None) -> list[dict]:
    """Останавливает фоновую предзагрузку и забирает накопленные клипы."""
    global _bg_generation
    with _bg_lock:
        _bg_generation += 1
        _bg_stop_event.set()
        out: list[dict] = []
        limit = len(_bg_ready_queue) if max_count is None else max(0, int(max_count))
        while _bg_ready_queue and len(out) < limit:
            clip = _bg_ready_queue.popleft()
            sid = str(clip.get("shikimori_id") or "")
            _bg_queued_sids.discard(sid)
            out.append(clip)
        if not _bg_ready_queue:
            _bg_queued_sids.clear()
        return out


# --- Классификация признаков -------------------------------------------------


def _bucket_era(year: int | None) -> str:
    if not year or year <= 0:
        return "era_unknown"
    if year < 2005:
        return "classic_pre2005"
    if year <= 2014:
        return "era_2005_2014"
    if year <= 2020:
        return "era_2015_2020"
    return "modern_2021plus"


def _bucket_format(kind: str, episodes_count: int) -> str:
    if kind == "movie":
        return "movie"
    if episodes_count <= 13:
        return "short_12"
    if episodes_count <= 26:
        return "mid_24"
    if episodes_count <= 64:
        return "long_64"
    return "mega_65plus"


def _bucket_duration(duration_minutes: int) -> str:
    if duration_minutes <= 17:
        return "medium_12"
    if duration_minutes <= 32:
        return "standard_24"
    if duration_minutes <= 60:
        return "extended_45"
    return "feature_film"


def _bucket_related(related_count: int) -> str:
    if related_count <= 1:
        return "standalone"
    if related_count <= 5:
        return "series"
    return "big_franchise"


@dataclass
class AnimeCandidate:
    shikimori_id: str
    title: str
    title_orig: str | None
    kind: str
    score: float
    votes: int
    status: str
    episodes: int
    episodes_aired: int
    duration_minutes: int
    year: int | None
    aired_date: str | None
    rating: str
    franchise: str
    studios: list[str] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)
    related_count: int = 0
    completion_ratio: float = 0.5
    watching_hype: float = 0.0
    poster_url: str | None = None
    shikimori_url: str | None = None

    @property
    def era(self) -> str:
        return _bucket_era(self.year)

    @property
    def format_bucket(self) -> str:
        return _bucket_format(self.kind, self.episodes_aired or self.episodes or 1)

    @property
    def duration_bucket(self) -> str:
        return _bucket_duration(self.duration_minutes)

    @property
    def related_bucket(self) -> str:
        return _bucket_related(self.related_count)

    @property
    def est_episode_duration_sec(self) -> int:
        return max(0, int(self.duration_minutes) * 60)

    def features_dict(self) -> dict[str, Any]:
        return {
            "shikimori_id": self.shikimori_id,
            "score": self.score,
            "genres": list(self.genres),
            "studios": list(self.studios),
            "era": self.era,
            "status": self.status,
            "format_bucket": self.format_bucket,
            "duration_bucket": self.duration_bucket,
            "related_bucket": self.related_bucket,
            "rating": self.rating,
            "franchise": self.franchise,
        }

    def to_cache_dict(self) -> dict[str, Any]:
        return {
            "shikimori_id": self.shikimori_id,
            "title": self.title,
            "title_orig": self.title_orig,
            "kind": self.kind,
            "score": self.score,
            "votes": self.votes,
            "status": self.status,
            "episodes": self.episodes,
            "episodes_aired": self.episodes_aired,
            "duration_minutes": self.duration_minutes,
            "year": self.year,
            "aired_date": self.aired_date,
            "rating": self.rating,
            "franchise": self.franchise,
            "studios": self.studios,
            "genres": self.genres,
            "related_count": self.related_count,
            "completion_ratio": self.completion_ratio,
            "watching_hype": self.watching_hype,
            "poster_url": self.poster_url,
            "shikimori_url": self.shikimori_url,
        }

    @classmethod
    def from_cache_dict(cls, data: dict[str, Any]) -> "AnimeCandidate":
        return cls(
            shikimori_id=str(data.get("shikimori_id") or ""),
            title=str(data.get("title") or "Anime"),
            title_orig=data.get("title_orig"),
            kind=str(data.get("kind") or "tv"),
            score=float(data.get("score") or 0.0),
            votes=int(data.get("votes") or 0),
            status=str(data.get("status") or "released"),
            episodes=int(data.get("episodes") or 0),
            episodes_aired=int(data.get("episodes_aired") or 0),
            duration_minutes=int(data.get("duration_minutes") or 24),
            year=int(data["year"]) if data.get("year") else None,
            aired_date=data.get("aired_date"),
            rating=str(data.get("rating") or "unknown"),
            franchise=str(data.get("franchise") or ""),
            studios=list(data.get("studios") or []),
            genres=list(data.get("genres") or []),
            related_count=int(data.get("related_count") or 0),
            completion_ratio=float(data.get("completion_ratio") or 0.5),
            watching_hype=float(data.get("watching_hype") or 0.0),
            poster_url=data.get("poster_url"),
            shikimori_url=data.get("shikimori_url"),
        )


def _normalize_url(url: str | None) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    val = url.strip()
    if val.startswith("//"):
        return f"https:{val}"
    if val.startswith("/"):
        return f"{_SHIKIMORI_HOST}{val}"
    return val


def normalize_shikimori_entry(raw: dict[str, Any]) -> AnimeCandidate | None:
    """Преобразует сырой объект Shikimori GraphQL/REST в `AnimeCandidate` с фильтрацией."""
    if not isinstance(raw, dict):
        return None
    sid = str(raw.get("id") or "").strip()
    if not sid:
        return None

    kind = str(raw.get("kind") or "tv").strip().lower()
    if kind in _EXCLUDED_KINDS:
        return None

    status = str(raw.get("status") or "released").strip().lower()
    if status not in ("released", "ongoing"):
        return None

    episodes = int(raw.get("episodes") or 0)
    episodes_aired = int(raw.get("episodesAired") or raw.get("episodes_aired") or 0)
    if episodes_aired <= 0 and status == "released":
        episodes_aired = episodes if episodes > 0 else (1 if kind == "movie" else 0)
    if status == "ongoing" and episodes_aired <= 0:
        return None

    raw_dur = int(raw.get("duration") or 0)
    if raw_dur > 0:
        if raw_dur * 60 < MIN_EPISODE_DURATION_SECONDS:
            return None
        duration_minutes = raw_dur
    else:
        duration_minutes = 90 if kind == "movie" else 24

    try:
        score = float(raw.get("score") or 0.0)
    except (TypeError, ValueError):
        score = 0.0

    # Статистика оценок и статусов
    votes = 0
    scores_stats = raw.get("scoresStats") or raw.get("rates_scores_stats") or []
    if isinstance(scores_stats, list):
        for entry in scores_stats:
            if isinstance(entry, dict):
                val = entry.get("count") if "count" in entry else entry.get("value")
                try:
                    votes += max(0, int(val or 0))
                except (TypeError, ValueError):
                    continue

    completed = dropped = watching = total_statuses = 0
    status_stats = raw.get("statusesStats") or raw.get("rates_statuses_stats") or []
    if isinstance(status_stats, list):
        for entry in status_stats:
            if not isinstance(entry, dict):
                continue
            st_key = str(entry.get("status") or entry.get("name") or "").strip().lower()
            val = entry.get("count") if "count" in entry else entry.get("value")
            try:
                cnt = max(0, int(val or 0))
            except (TypeError, ValueError):
                continue
            total_statuses += cnt
            if "completed" in st_key or st_key == "просмотрено":
                completed += cnt
            elif "dropped" in st_key or st_key == "брошено":
                dropped += cnt
            elif "watching" in st_key or st_key == "смотрю":
                watching += cnt

    completion_ratio = (
        completed / float(completed + dropped) if (completed + dropped) > 0 else 0.5
    )
    watching_hype = watching / float(total_statuses) if total_statuses > 0 else 0.0

    genres: list[str] = []
    for g in raw.get("genres") or []:
        if isinstance(g, dict):
            name = str(g.get("russian") or g.get("name") or "").strip()
            if name and name not in genres:
                genres.append(name)

    studios: list[str] = []
    for s in raw.get("studios") or []:
        if isinstance(s, dict):
            name = str(s.get("name") or "").strip()
            if name and name not in studios:
                studios.append(name)

    related_raw = raw.get("related")
    related_count = 0
    if isinstance(related_raw, list):
        related_count = sum(1 for r in related_raw if isinstance(r, dict) and r.get("anime"))

    aired_on = raw.get("airedOn") or raw.get("aired_on")
    year: int | None = None
    aired_date: str | None = None
    if isinstance(aired_on, dict):
        try:
            year = int(aired_on["year"]) if aired_on.get("year") else None
        except (TypeError, ValueError):
            year = None
        if isinstance(aired_on.get("date"), str):
            aired_date = aired_on["date"]
    elif isinstance(aired_on, str) and len(aired_on) >= 4:
        aired_date = aired_on
        try:
            year = int(aired_on[:4])
        except ValueError:
            year = None

    poster_raw = raw.get("poster")
    poster_url: str | None = None
    if isinstance(poster_raw, dict):
        poster_url = _normalize_url(poster_raw.get("originalUrl") or poster_raw.get("mainUrl"))
    elif isinstance(raw.get("image"), dict):
        img = raw["image"]
        poster_url = _normalize_url(img.get("original") or img.get("preview"))

    shiki_url = _normalize_url(raw.get("url"))
    if not shiki_url:
        shiki_url = f"{_SHIKIMORI_HOST}/animes/z{sid}"

    title_ru = str(raw.get("russian") or "").strip()
    title_orig_raw = str(raw.get("name") or "").strip()
    title = title_ru or title_orig_raw or f"Anime #{sid}"
    title_orig = title_orig_raw if (title_orig_raw and title_orig_raw != title) else None

    return AnimeCandidate(
        shikimori_id=sid,
        title=title,
        title_orig=title_orig,
        kind=kind,
        score=score,
        votes=votes,
        status=status,
        episodes=episodes,
        episodes_aired=episodes_aired,
        duration_minutes=duration_minutes,
        year=year,
        aired_date=aired_date,
        rating=str(raw.get("rating") or "unknown").strip().lower(),
        franchise=str(raw.get("franchise") or "").strip(),
        studios=studios,
        genres=genres,
        related_count=related_count,
        completion_ratio=completion_ratio,
        watching_hype=watching_hype,
        poster_url=poster_url,
        shikimori_url=shiki_url,
    )


def _respect_gql_rate_limit(min_interval: float = 0.35) -> None:
    global _last_gql_request_at
    with _gql_rate_lock:
        now = time.monotonic()
        wait = min_interval - (now - _last_gql_request_at)
        if wait > 0:
            time.sleep(wait)
        _last_gql_request_at = time.monotonic()


def fetch_shikimori_popular_pool_page(page: int = 1, limit: int = _POOL_PAGE_SIZE) -> list[dict]:
    """Загружает страницу популярных аниме с Shikimori GraphQL (с fallback на REST).
    Возвращает список сериализованных словарей `AnimeCandidate.to_cache_dict()`."""
    norm_page = max(1, int(page))
    norm_limit = max(1, min(50, int(limit)))

    with _pool_lock:
        if norm_page in _pool_pages_mem and norm_limit == _POOL_PAGE_SIZE:
            return list(_pool_pages_mem[norm_page])

    cache_key = f"shorts_gql_pool:v1:p{norm_page}:l{norm_limit}"
    cached = cache.get_cached_json(cache_key, max_age=_POOL_TTL_SECONDS)
    if isinstance(cached, list) and cached:
        if norm_limit == _POOL_PAGE_SIZE:
            with _pool_lock:
                _pool_pages_mem[norm_page] = cached
        return cached

    raw_items: list[dict] | None = None

    # 1. Основной источник — Shikimori GraphQL (12+ полей за один запрос)
    for attempt in range(3):
        try:
            _respect_gql_rate_limit()
            resp = get_session().post(
                _SHIKIMORI_GQL_URL,
                json={
                    "query": _GQL_QUERY,
                    "variables": {"page": norm_page, "limit": norm_limit},
                },
                headers=_SHIKIMORI_HEADERS,
                timeout=(10, 20),
            )
            if resp.status_code in (429, 500, 502, 503, 504):
                time.sleep(0.5 * (2**attempt))
                continue
            resp.raise_for_status()
            payload = resp.json()
            if isinstance(payload, dict) and not payload.get("errors"):
                animes = (payload.get("data") or {}).get("animes")
                if isinstance(animes, list):
                    raw_items = animes
                    break
        except Exception:
            if attempt < 2:
                time.sleep(0.4 * (2**attempt))

    # 2. Fallback — REST /api/animes?order=popularity
    if raw_items is None:
        resp = get_session().get(
            f"{_SHIKIMORI_HOST}/api/animes",
            params={
                "order": "popularity",
                "status": "released,ongoing",
                "limit": norm_limit,
                "page": norm_page,
                "censored": "true",
            },
            headers=_SHIKIMORI_REST_HEADERS,
            timeout=(10, 20),
        )
        resp.raise_for_status()
        data = resp.json()
        raw_items = data if isinstance(data, list) else []

    normalized: list[dict] = []
    seen_sids: set[str] = set()
    for entry in raw_items:
        cand = normalize_shikimori_entry(entry)
        if cand is not None and cand.shikimori_id not in seen_sids:
            seen_sids.add(cand.shikimori_id)
            normalized.append(cand.to_cache_dict())

    if normalized:
        cache.store_json(cache_key, normalized)
        if norm_limit == _POOL_PAGE_SIZE:
            with _pool_lock:
                _pool_pages_mem[norm_page] = normalized
    return normalized


# --- Окно отрывка (1–3 минуты без первых и последних 3 минут) ----------------


def _subtract_intervals(
    base_start: int,
    base_end: int,
    exclusions: Sequence[tuple[int, int]],
) -> list[tuple[int, int]]:
    if base_end <= base_start:
        return []
    merged: list[tuple[int, int]] = []
    for raw_a, raw_b in sorted(exclusions, key=lambda x: x[0]):
        a = max(base_start, int(raw_a))
        b = min(base_end, int(raw_b))
        if b <= a:
            continue
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))

    result: list[tuple[int, int]] = []
    cursor = base_start
    for a, b in merged:
        if a > cursor:
            result.append((cursor, a))
        cursor = max(cursor, b)
    if cursor < base_end:
        result.append((cursor, base_end))
    return result


def compute_clip_window(
    duration_seconds: float,
    skip_segments: Sequence[tuple[int, int]] = (),
    rng: random.Random | None = None,
) -> tuple[int, int] | None:
    """Выбирает случайное окно `[start_sec, end_sec]` длиной 1–3 минуты,
    строго исключая первые 3 минуты и последние 3 минуты серии.

    Если переданы `skip_segments` (OP/ED), старается выбрать чистый участок
    вне заставок. Возвращает `None`, если серия слишком коротка."""
    gen = rng if rng is not None else random
    safe_start = EDGE_MARGIN_SECONDS
    safe_end = int(duration_seconds) - EDGE_MARGIN_SECONDS
    available = safe_end - safe_start
    if available < MIN_CLIP_SECONDS:
        return None

    max_len = min(MAX_CLIP_SECONDS, available)
    clip_len = gen.randint(MIN_CLIP_SECONDS, max_len)

    if skip_segments:
        clean_intervals = _subtract_intervals(safe_start, safe_end, skip_segments)
        fitting = [(a, b) for a, b in clean_intervals if (b - a) >= clip_len]
        if not fitting:
            fitting_min = [(a, b) for a, b in clean_intervals if (b - a) >= MIN_CLIP_SECONDS]
            if fitting_min:
                longest = max(b - a for a, b in fitting_min)
                clip_len = gen.randint(MIN_CLIP_SECONDS, min(max_len, longest))
                fitting = [(a, b) for a, b in fitting_min if (b - a) >= clip_len]
        if fitting:
            weights = [max(1, (b - a) - clip_len + 1) for a, b in fitting]
            chosen_a, chosen_b = gen.choices(fitting, weights=weights, k=1)[0]
            start = gen.randint(chosen_a, chosen_b - clip_len)
            return start, start + clip_len

    start = gen.randint(safe_start, safe_end - clip_len)
    return start, start + clip_len


# --- Обновление профиля предпочтений -----------------------------------------


def _clamp_weight(value: float) -> float:
    return max(_WEIGHT_MIN, min(_WEIGHT_MAX, value))


def _apply_feature_delta(profile: dict, features: dict, delta: float, *, decay: bool = False) -> None:
    if decay:
        for axis in _WEIGHT_AXES:
            axis_map = profile[axis]
            for k in list(axis_map.keys()):
                nv = axis_map[k] * _WEIGHT_DECAY
                if abs(nv) < 1e-4:
                    del axis_map[k]
                else:
                    axis_map[k] = nv

    for g in features.get("genres") or []:
        if g:
            profile["genre_weights"][g] = _clamp_weight(
                profile["genre_weights"].get(g, 0.0) + delta
            )
    for st in features.get("studios") or []:
        if st:
            profile["studio_weights"][st] = _clamp_weight(
                profile["studio_weights"].get(st, 0.0) + delta
            )

    scalar_axes = (
        ("era_weights", "era"),
        ("status_weights", "status"),
        ("format_weights", "format_bucket"),
        ("duration_weights", "duration_bucket"),
        ("related_weights", "related_bucket"),
        ("rating_weights", "rating"),
    )
    for axis_name, feat_key in scalar_axes:
        key = str(features.get(feat_key) or "").strip()
        if key:
            profile[axis_name][key] = _clamp_weight(
                profile[axis_name].get(key, 0.0) + delta
            )


def _adjust_score_pref(profile: dict, score: float | None, sign: float) -> None:
    if not score or score <= 0:
        return
    sp = profile["score_pref"]
    if sign > 0:
        sp["sum"] = float(sp.get("sum", 0.0)) + float(score)
        sp["count"] = int(sp.get("count", 0)) + 1
    elif sign < 0 and int(sp.get("count", 0)) > 0:
        sp["sum"] = max(0.0, float(sp.get("sum", 0.0)) - float(score))
        sp["count"] = max(0, int(sp.get("count", 0)) - 1)


def record_feedback(
    features: dict[str, Any],
    event: str,
    *,
    episode: int | None = None,
    watch_seconds: float = 0.0,
    clip_duration: float = 0.0,
) -> str | None:
    """Применяет пользовательское событие к профилю и сохраняет `shorts_profile.json`.

    Возвращает актуальную реакцию тайтла (`"like"`, `"dislike"` или `None`)."""
    sid = str(features.get("shikimori_id") or "").strip()
    if not sid:
        return None
    score = features.get("score")
    ev = str(event or "").strip().lower()

    with _profile_lock:
        profile = _load_profile_locked()
        liked: list[str] = profile["liked_ids"]
        disliked: list[str] = profile["disliked_ids"]

        if ev == "like":
            if sid in disliked:
                disliked.remove(sid)
                _apply_feature_delta(profile, features, +1.4)
            if sid not in liked:
                liked.append(sid)
                _apply_feature_delta(profile, features, +1.0, decay=True)
                _adjust_score_pref(profile, score, +1)
                profile["feedback_count"] += 1
        elif ev == "unlike":
            if sid in liked:
                liked.remove(sid)
                _apply_feature_delta(profile, features, -1.0)
                _adjust_score_pref(profile, score, -1)
        elif ev == "dislike":
            if sid in liked:
                liked.remove(sid)
                _apply_feature_delta(profile, features, -1.0)
                _adjust_score_pref(profile, score, -1)
            if sid not in disliked:
                disliked.append(sid)
                _apply_feature_delta(profile, features, -1.4, decay=True)
                profile["feedback_count"] += 1
        elif ev == "undislike":
            if sid in disliked:
                disliked.remove(sid)
                _apply_feature_delta(profile, features, +1.4)
        elif ev == "open_anime":
            _apply_feature_delta(profile, features, +0.45)
            profile["feedback_count"] += 1
        elif ev == "watch_complete":
            _apply_feature_delta(profile, features, +0.25)
            profile["feedback_count"] += 1
        elif ev == "quick_skip":
            _apply_feature_delta(profile, features, -0.12)

        _save_profile_locked()
        if sid in liked:
            return "like"
        if sid in disliked:
            return "dislike"
        return None


def record_clip_shown(shikimori_id: str, episode: int, franchise: str = "") -> None:
    sid = str(shikimori_id).strip()
    if not sid:
        return
    with _profile_lock:
        profile = _load_profile_locked()
        profile["recent_clips"].append(
            {
                "sid": sid,
                "ep": int(episode),
                "franchise": str(franchise or ""),
                "ts": time.time(),
            }
        )
        if len(profile["recent_clips"]) > _RECENT_LIMIT:
            profile["recent_clips"] = profile["recent_clips"][-_RECENT_LIMIT:]
        _save_profile_locked()


def _bootstrap_cold_start_weights(profile: dict) -> dict:
    """На холодном старте (когда ещё нет явных реакций) мягко учитывает
    избранное и историю просмотров с весом 0.35, не изменяя файл профиля."""
    if profile.get("feedback_count", 0) > 0:
        return profile
    effective = copy.deepcopy(profile)
    try:
        fav_items = favorites.load()
    except Exception:
        fav_items = []
    if not fav_items:
        return effective

    weight = 0.35
    for item in fav_items[:40]:
        if not isinstance(item, dict):
            continue
        md = item.get("material_data") or {}
        for g in md.get("anime_genres") or md.get("genres") or []:
            if g:
                effective["genre_weights"][str(g)] = _clamp_weight(
                    effective["genre_weights"].get(str(g), 0.0) + weight
                )
        for st in md.get("anime_studios") or []:
            if st:
                effective["studio_weights"][str(st)] = _clamp_weight(
                    effective["studio_weights"].get(str(st), 0.0) + weight
                )
        year_val = item.get("year") or md.get("year")
        try:
            era = _bucket_era(int(year_val)) if year_val else None
        except (TypeError, ValueError):
            era = None
        if era:
            effective["era_weights"][era] = _clamp_weight(
                effective["era_weights"].get(era, 0.0) + weight
            )
    return effective


# --- Многофакторный рекомендательный алгоритм ------------------------------


def _jaccard(a: Sequence[str], b: Sequence[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / float(len(sa | sb))


def _mean_weight(weight_map: dict[str, float], keys: Sequence[str]) -> float:
    if not keys:
        return 0.0
    vals = [weight_map.get(k, 0.0) for k in keys if k]
    if not vals:
        return 0.0
    return sum(vals) / float(len(vals))


class ShortsRecommender:
    """Ранжирование и выбор кандидатов с учётом качества, персонализации,
    анти-повтора, exploration (15%) и MMR-диверсификации по жанрам."""

    def __init__(self, rng: random.Random | None = None):
        self._rng = rng if rng is not None else random.Random()

    def base_score(self, cand: AnimeCandidate) -> float:
        # Байесовский рейтинг (приор C=7.4, вес m=5000 голосов)
        r = cand.score if cand.score > 0 else 7.0
        v = max(0, cand.votes)
        bayes = (v * r + 5000.0 * 7.4) / (v + 5000.0)
        rating_norm = max(0.0, min(1.0, (bayes - 5.5) / 3.8))

        comp = max(0.0, min(1.0, cand.completion_ratio))
        hype = max(0.0, min(1.0, cand.watching_hype * 2.5))
        if cand.status == "ongoing":
            hype = min(1.0, hype + 0.22)

        eps_count = max(1, cand.episodes_aired or cand.episodes or 1)
        ep_variety = min(1.0, math.log1p(eps_count) / math.log1p(50.0))

        return 0.50 * rating_norm + 0.22 * comp + 0.15 * hype + 0.13 * ep_variety

    def affinity_score(self, cand: AnimeCandidate, profile: dict) -> float:
        genre_w = _mean_weight(profile["genre_weights"], cand.genres)
        studio_w = _mean_weight(profile["studio_weights"], cand.studios)
        era_w = profile["era_weights"].get(cand.era, 0.0)
        status_w = profile["status_weights"].get(cand.status, 0.0)
        format_w = profile["format_weights"].get(cand.format_bucket, 0.0)
        dur_w = profile["duration_weights"].get(cand.duration_bucket, 0.0)
        rel_w = profile["related_weights"].get(cand.related_bucket, 0.0)
        rating_w = profile["rating_weights"].get(cand.rating, 0.0)

        sp = profile.get("score_pref") or {}
        sp_cnt = int(sp.get("count", 0) or 0)
        score_prox = 0.0
        if sp_cnt > 0 and cand.score > 0:
            pref = float(sp.get("sum", 0.0)) / sp_cnt
            score_prox = max(-0.8, 0.8 - abs(cand.score - pref) * 0.6)

        combined = (
            0.38 * genre_w
            + 0.14 * studio_w
            + 0.11 * era_w
            + 0.10 * format_w
            + 0.07 * dur_w
            + 0.07 * status_w
            + 0.07 * rel_w
            + 0.06 * (0.6 * rating_w + 0.4 * score_prox)
        )
        return math.tanh(combined)

    def score_candidate(
        self,
        cand: AnimeCandidate,
        profile: dict,
        recent_sids_order: Sequence[str] = (),
        recent_franchises: Sequence[str] = (),
        prev_genres: Sequence[str] = (),
    ) -> float:
        disliked = set(profile.get("disliked_ids") or ())
        if cand.shikimori_id in disliked:
            return -10.0

        s_base = self.base_score(cand)
        s_aff = self.affinity_score(cand, profile)
        fb_count = int(profile.get("feedback_count", 0) or 0)
        alpha = min(0.72, 0.25 + 0.045 * fb_count)

        score = (1.0 - alpha) * s_base + alpha * s_aff

        # Анти-повтор недавно показанных тайтлов
        if recent_sids_order:
            for idx_from_end, sid in enumerate(reversed(recent_sids_order[-_NO_REPEAT_SIDS:])):
                if sid == cand.shikimori_id:
                    score -= 4.0 * (1.0 - idx_from_end / float(_NO_REPEAT_SIDS))
                    break

        # Анти-повтор франшизы подряд
        if cand.franchise and recent_franchises:
            if cand.franchise in recent_franchises[-_NO_REPEAT_FRANCHISE:]:
                score -= 1.8

        # MMR-диверсификация жанров относительно предыдущего клипа
        if prev_genres and cand.genres:
            score -= 0.35 * _jaccard(cand.genres, prev_genres)

        return score

    def pick_next_candidate(
        self,
        candidates: Sequence[AnimeCandidate],
        profile: dict,
        *,
        exclude_sids: set[str] | None = None,
        recent_sids_order: Sequence[str] = (),
        recent_franchises: Sequence[str] = (),
        prev_genres: Sequence[str] = (),
        allow_exploration: bool = True,
    ) -> AnimeCandidate | None:
        excluded = exclude_sids or set()
        disliked = set(profile.get("disliked_ids") or ())
        pool = [c for c in candidates if c.shikimori_id not in excluded and c.shikimori_id not in disliked]
        if not pool:
            return None

        eff_profile = _bootstrap_cold_start_weights(profile)

        # 15% exploration-слотов: качественные тайтлы из малоисследованных жанров
        if allow_exploration and len(pool) > 8 and self._rng.random() < 0.15:
            gw = eff_profile.get("genre_weights") or {}
            novel = sorted(
                pool,
                key=lambda c: (
                    sum(abs(gw.get(g, 0.0)) for g in c.genres) / max(1, len(c.genres)),
                    -self.base_score(c),
                ),
            )[:16]
            novel_scores = [self.base_score(c) for c in novel]
            return self._softmax_choice(novel, novel_scores, temperature=0.35)

        scored = [
            (
                self.score_candidate(
                    c,
                    eff_profile,
                    recent_sids_order=recent_sids_order,
                    recent_franchises=recent_franchises,
                    prev_genres=prev_genres,
                ),
                c,
            )
            for c in pool
        ]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        top = scored[: min(24, len(scored))]
        return self._softmax_choice([c for _, c in top], [s for s, _ in top], temperature=0.45)

    def _softmax_choice(
        self, items: Sequence[AnimeCandidate], scores: Sequence[float], temperature: float
    ) -> AnimeCandidate:
        if len(items) == 1:
            return items[0]
        max_s = max(scores)
        tau = max(0.05, float(temperature))
        weights = [math.exp((s - max_s) / tau) for s in scores]
        return self._rng.choices(list(items), weights=weights, k=1)[0]


# --- Сессия ленты с фоновой предзагрузкой -----------------------------------


def _probe_mp4(link: str, max_quality: int) -> bool:
    test_url = f"https:{link}{max_quality}.mp4"
    for attempt in range(2):
        try:
            resp = get_session().get(
                test_url, headers={"Range": "bytes=0-0"}, stream=True, timeout=TIMEOUT
            )
            ok = resp.status_code < 400
            resp.close()
            if ok:
                return True
        except Exception:
            pass
        if attempt == 0:
            time.sleep(0.25)
    return False


def _pick_translation(translations_raw: list[dict], shikimori_id: str) -> dict | None:
    if not translations_raw:
        return None
    matched = translations.find_matching_translation_index(translations_raw, shikimori_id)
    if matched is not None and 0 <= matched < len(translations_raw):
        return translations_raw[matched]

    def _ep_span(tr: dict) -> int:
        sr = tr.get("series_range")
        if isinstance(sr, (list, tuple)) and len(sr) == 2:
            try:
                return max(0, int(sr[1]) - int(sr[0]) + 1)
            except (TypeError, ValueError):
                return 0
        return 0

    voice_trs = [
        tr for tr in translations_raw if "озвуч" in str(tr.get("type") or "").lower()
    ]
    if voice_trs:
        voice_trs.sort(key=_ep_span, reverse=True)
        return voice_trs[0]
    return translations_raw[0]


def _build_raw_item(cand: AnimeCandidate) -> dict[str, Any]:
    raw_type = "anime" if cand.kind == "movie" else "anime-serial"
    return {
        "title": cand.title,
        "title_orig": cand.title_orig,
        "shikimori_id": cand.shikimori_id,
        "year": cand.year,
        "type": raw_type,
        "material_data": {
            "title": cand.title,
            "anime_title": cand.title,
            "anime_poster_url": cand.poster_url,
            "poster_url": cand.poster_url,
            "anime_genres": cand.genres,
            "anime_studios": cand.studios,
            "anime_kind": cand.kind,
            "anime_status": cand.status,
            "shikimori_rating": cand.score if cand.score > 0 else None,
            "shikimori_votes": cand.votes if cand.votes > 0 else None,
            "shikimori_url": cand.shikimori_url,
            "episodes_total": cand.episodes or None,
            "episodes_aired": cand.episodes_aired or None,
            "duration": cand.duration_minutes or None,
            "aired_at": cand.aired_date,
        },
    }


_LINK_CACHE_TTL_SECONDS = 30 * 60


def candidate_from_raw_item(item: dict[str, Any]) -> AnimeCandidate:
    """Строит `AnimeCandidate` из сырого элемента каталога/деталей (Kodik/Shikimori)
    для режима бесконечной ленты клипов по конкретному аниме."""
    info = extract_anime_info(item)
    md = item.get("material_data") or {}
    sid = str(item.get("shikimori_id") or "").strip()

    raw_kind = str(md.get("anime_kind") or "").strip().lower()
    if not raw_kind:
        raw_kind = "movie" if str(item.get("type") or "").strip().lower() == "anime" else "tv"

    raw_status = str(md.get("anime_status") or "").strip().lower()
    if raw_status not in ("released", "ongoing"):
        ru_status = str(info.status or "").strip().lower()
        raw_status = "ongoing" if "онгоинг" in ru_status else "released"

    dur = int(info.duration or 0)
    if dur <= 0:
        dur = 90 if raw_kind == "movie" else 24

    eps_total = int(info.episodes_total or 0)
    eps_aired = int(info.episodes_aired or eps_total or (1 if raw_kind == "movie" else 0))

    shiki_url = str(md.get("shikimori_url") or "").strip() or None
    if not shiki_url and sid:
        slug = sid if sid.startswith("z") else f"z{sid}"
        shiki_url = f"{_SHIKIMORI_HOST}/animes/{slug}"

    title = str(item.get("title") or md.get("anime_title") or md.get("title") or "Anime").strip()

    return AnimeCandidate(
        shikimori_id=sid,
        title=title,
        title_orig=info.title_orig,
        kind=raw_kind,
        score=float(info.score or 0.0),
        votes=int(info.votes or 0),
        status=raw_status,
        episodes=eps_total,
        episodes_aired=eps_aired,
        duration_minutes=dur,
        year=info.year,
        aired_date=str(md.get("aired_at") or "").strip() or None,
        rating=str(info.age_rating or "unknown").strip().lower(),
        franchise=str(md.get("franchise") or "").strip(),
        studios=list(info.studios or []),
        genres=list(info.genres or []),
        related_count=0,
        completion_ratio=0.5,
        watching_hype=0.0,
        poster_url=info.poster_url,
        shikimori_url=shiki_url,
    )


class ShortsFeedSession:
    """Управляет бесконечной лентой клипов с фоновым буфером предзагрузки.

    Если передан `anime_item`, работает в режиме моно-ленты: бесконечно подбирает
    непересекающиеся 1–3 минутные отрывки из серий (или фильма) этого аниме."""

    def __init__(
        self,
        preferred_quality: int = DEFAULT_QUALITY,
        buffer_target: int = 6,
        *,
        anime_item: dict | None = None,
        translation: dict | None = None,
    ):
        self.preferred_quality = int(preferred_quality or DEFAULT_QUALITY)
        self.buffer_target = max(2, int(buffer_target))
        self._recommender = ShortsRecommender()
        self._rng = random.Random()
        self._lock = threading.Lock()
        self._closed = False
        self._generation = 0

        self._scoped_candidate: AnimeCandidate | None = (
            candidate_from_raw_item(anime_item) if isinstance(anime_item, dict) else None
        )
        self._scoped_raw_item: dict | None = (
            dict(anime_item) if isinstance(anime_item, dict) else None
        )
        self._scoped_translation: dict | None = (
            dict(translation) if isinstance(translation, dict) and translation.get("id") else None
        )
        self._scoped_info_cache: dict | None = None
        self._scoped_info_lock = threading.Lock()
        self._episode_bag: list[int] = []
        self._ep_link_cache: dict[int, tuple[float, EpisodeSource]] = {}
        self._ep_recent_windows: dict[int, list[tuple[int, int]]] = {}

        self._pool_candidates: list[AnimeCandidate] = []
        self._loaded_pages: set[int] = set()
        self._pool_exhausted = False
        self._pool_load_lock = threading.Lock()

        self._ready_queue: deque[dict] = deque()
        self._inflight: list[Future] = []
        self._inflight_sids: set[str] = set()
        self._served_clips: dict[str, dict] = {}
        self._queued_sids_history: list[str] = []
        self._queued_franchises_history: list[str] = []
        self._last_genres: list[str] = []
        self._unavailable_sids: set[str] = set()

        self._executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="shorts-prefetch")

        self._counted_active = False
        if self._scoped_candidate is None:
            global _active_sessions_count
            with _active_sessions_lock:
                _active_sessions_count += 1
                self._counted_active = True
            # Перехватываем заранее предзагруженные в фоне клипы для мгновенного старта
            preloaded = consume_prefetched_clips()
            for clip in preloaded:
                sid = str(clip.get("shikimori_id") or "")
                self._ready_queue.append(clip)
                if sid:
                    self._queued_sids_history.append(sid)
                feats = clip.get("_features") or {}
                fr = str(feats.get("franchise") or "").strip()
                if fr:
                    self._queued_franchises_history.append(fr)
                genres = clip.get("genres") or []
                if genres:
                    self._last_genres = list(genres)

    def warm_up(self) -> None:
        """Запускает фоновую предзагрузку клипов сразу после создания сессии."""
        self._schedule_refill()

    def _ensure_pool_pages(self, min_pages: int = 2) -> None:
        with self._pool_load_lock:
            if self._pool_exhausted:
                return
            next_page = max(self._loaded_pages, default=0) + 1
            target_count = min_pages if not self._loaded_pages else len(self._loaded_pages) + 1
            while len(self._loaded_pages) < target_count and next_page <= _MAX_POOL_PAGES:
                try:
                    raw_page = fetch_shikimori_popular_pool_page(next_page, _POOL_PAGE_SIZE)
                except Exception:
                    break
                if not raw_page:
                    self._pool_exhausted = True
                    break
                existing = {c.shikimori_id for c in self._pool_candidates}
                for entry in raw_page:
                    cand = AnimeCandidate.from_cache_dict(entry)
                    if cand.shikimori_id and cand.shikimori_id not in existing:
                        self._pool_candidates.append(cand)
                        existing.add(cand.shikimori_id)
                self._loaded_pages.add(next_page)
                next_page += 1

    def _is_unavailable(self, sid: str) -> bool:
        if sid in self._unavailable_sids:
            return True
        cached = cache.get_cached_json(f"shorts_unavail:v1:{sid}", max_age=_UNAVAIL_TTL_SECONDS)
        if cached:
            self._unavailable_sids.add(sid)
            return True
        return False

    def _mark_unavailable(self, sid: str) -> None:
        self._unavailable_sids.add(sid)
        try:
            cache.store_json(f"shorts_unavail:v1:{sid}", True)
        except Exception:
            pass

    def _select_candidate(self) -> AnimeCandidate | None:
        self._ensure_pool_pages(min_pages=2)
        profile = load_profile()
        recent_clips = profile.get("recent_clips") or []
        recent_sids = [str(r.get("sid") or "") for r in recent_clips if r.get("sid")]
        recent_fr = [str(r.get("franchise") or "") for r in recent_clips if r.get("franchise")]

        with self._lock:
            combined_sids = recent_sids + self._queued_sids_history
            combined_fr = recent_fr + self._queued_franchises_history
            exclude = set(self._unavailable_sids) | set(self._inflight_sids)
            for item in self._ready_queue:
                exclude.add(item["shikimori_id"])
            prev_genres = list(self._last_genres)
            pool_snapshot = list(self._pool_candidates)

        # Если доступных тайтлов осталось мало — догружаем следующую страницу пула
        remaining = sum(
            1 for c in pool_snapshot if c.shikimori_id not in exclude
            and c.shikimori_id not in set(profile.get("disliked_ids") or ())
        )
        if remaining < 15 and not self._pool_exhausted:
            self._ensure_pool_pages(min_pages=len(self._loaded_pages) + 1)
            with self._lock:
                pool_snapshot = list(self._pool_candidates)

        return self._recommender.pick_next_candidate(
            pool_snapshot,
            profile,
            exclude_sids=exclude,
            recent_sids_order=combined_sids,
            recent_franchises=combined_fr,
            prev_genres=prev_genres,
        )

    def _resolve_candidate_to_clip(self, cand: AnimeCandidate) -> dict | None:
        sid = cand.shikimori_id
        if self._is_unavailable(sid):
            return None

        try:
            info_res = prefetch.get_or_fetch(sid)
        except Exception:
            self._mark_unavailable(sid)
            return None

        translations_raw = (info_res or {}).get("translations") or []
        if not translations_raw:
            self._mark_unavailable(sid)
            return None

        series_count = (info_res or {}).get("series_count")
        tr = _pick_translation(translations_raw, sid)
        if tr is None or not tr.get("id"):
            self._mark_unavailable(sid)
            return None

        eps = episode_range(series_count, tr)
        if not eps:
            eps = [0]

        profile = load_profile()
        shown_pairs = {
            (str(r.get("sid")), int(r.get("ep", -1)))
            for r in (profile.get("recent_clips") or [])
        }
        unseen_eps = [ep for ep in eps if (sid, ep) not in shown_pairs]
        chosen_ep = self._rng.choice(unseen_eps or eps)

        try:
            link, max_quality, skip = get_download_link(sid, chosen_ep, str(tr["id"]))
        except Exception:
            return None

        if not link:
            return None

        skip_segments = tuple((int(a), int(b)) for a, b in (skip or []) if b > a)
        est_dur = cand.est_episode_duration_sec
        if est_dur < MIN_EPISODE_DURATION_SECONDS:
            est_dur = 24 * 60

        window = compute_clip_window(est_dur, skip_segments=skip_segments, rng=self._rng)
        if window is None:
            self._mark_unavailable(sid)
            return None
        start_sec, end_sec = window

        max_q = int(max_quality)
        supports_mp4 = _probe_mp4(link, max_q)
        ep_src = EpisodeSource(
            episode=chosen_ep,
            link=link,
            max_quality=max_q,
            skip_segments=skip_segments,
            supports_mp4=supports_mp4,
        )
        picked_q = ep_src.pick_quality(self.preferred_quality)
        raw_item = _build_raw_item(cand)

        return {
            "clip_id": uuid.uuid4().hex[:12],
            "shikimori_id": sid,
            "title": cand.title,
            "title_orig": cand.title_orig,
            "year": cand.year,
            "score": cand.score if cand.score > 0 else None,
            "status": cand.status,
            "kind": cand.kind,
            "genres": list(cand.genres),
            "studios": list(cand.studios),
            "related_count": cand.related_count,
            "poster_url": cand.poster_url,
            "shikimori_url": cand.shikimori_url,
            "episode": int(chosen_ep),
            "series_count": int(series_count) if series_count is not None else 0,
            "translation_id": str(tr["id"]),
            "translation_name": str(tr.get("name") or ""),
            "translation_type": str(tr.get("type") or ""),
            "translation_raw_json": json.dumps(tr, ensure_ascii=False),
            "qualities": list(ep_src.qualities),
            "picked_quality": picked_q,
            "stream_url": ep_src.stream_url(picked_q),
            "hls_url": ep_src.hls_url(picked_q),
            "supports_mp4": bool(ep_src.supports_mp4),
            "stream_urls": {str(q): ep_src.stream_url(q) for q in ep_src.qualities},
            "hls_urls": {str(q): ep_src.hls_url(q) for q in ep_src.qualities},
            "start_sec": int(start_sec),
            "end_sec": int(end_sec),
            "clip_duration": int(end_sec - start_sec),
            "est_episode_duration": int(est_dur),
            "skip_segments": [[int(a), int(b)] for a, b in skip_segments],
            "reaction": self._current_reaction(sid),
            "is_favorite": favorites.is_favorite(sid),
            "raw_item_json": json.dumps(raw_item, ensure_ascii=False),
            "_features": cand.features_dict(),
        }

    def _current_reaction(self, sid: str) -> str | None:
        profile = load_profile()
        if sid in (profile.get("liked_ids") or ()):
            return "like"
        if sid in (profile.get("disliked_ids") or ()):
            return "dislike"
        return None

    def _get_scoped_info(self, sid: str) -> dict | None:
        with self._scoped_info_lock:
            if self._scoped_info_cache is not None:
                return self._scoped_info_cache
            try:
                info_res = prefetch.get_or_fetch(sid)
            except Exception:
                return None
            if isinstance(info_res, dict):
                self._scoped_info_cache = info_res
            return self._scoped_info_cache

    def _draw_scoped_episode(self, eps: list[int]) -> int:
        pool = eps or [0]
        with self._lock:
            if not self._episode_bag:
                bag = list(pool)
                self._rng.shuffle(bag)
                self._episode_bag = bag
            return self._episode_bag.pop()

    def _get_scoped_episode_source(self, sid: str, episode: int, tr_id: str) -> EpisodeSource | None:
        now = time.monotonic()
        with self._lock:
            cached = self._ep_link_cache.get(episode)
            if cached and (now - cached[0]) < _LINK_CACHE_TTL_SECONDS:
                return cached[1]
        try:
            link, max_quality, skip = get_download_link(sid, episode, tr_id)
        except Exception:
            return None
        if not link:
            return None
        skip_segments = tuple((int(a), int(b)) for a, b in (skip or []) if b > a)
        max_q = int(max_quality)
        supports_mp4 = _probe_mp4(link, max_q)
        ep_src = EpisodeSource(
            episode=episode,
            link=link,
            max_quality=max_q,
            skip_segments=skip_segments,
            supports_mp4=supports_mp4,
        )
        with self._lock:
            self._ep_link_cache[episode] = (time.monotonic(), ep_src)
        return ep_src

    def _resolve_scoped_clip(self) -> dict | None:
        cand = self._scoped_candidate
        if cand is None or not cand.shikimori_id:
            return None
        sid = cand.shikimori_id

        info_res = self._get_scoped_info(sid)
        translations_raw = (info_res or {}).get("translations") or []
        series_count = (info_res or {}).get("series_count")

        tr = self._scoped_translation or _pick_translation(translations_raw, sid)
        if tr is None or not tr.get("id"):
            return None

        eps = episode_range(series_count, tr)
        if not eps:
            eps = [0]

        chosen_ep = self._draw_scoped_episode(eps)
        ep_src = self._get_scoped_episode_source(sid, chosen_ep, str(tr["id"]))
        if ep_src is None:
            return None

        est_dur = cand.est_episode_duration_sec
        if est_dur < MIN_EPISODE_DURATION_SECONDS:
            est_dur = (90 * 60) if cand.kind == "movie" else (24 * 60)

        with self._lock:
            recent_wins = list(self._ep_recent_windows.get(chosen_ep, ()))

        window = compute_clip_window(
            est_dur,
            skip_segments=tuple(ep_src.skip_segments) + tuple(recent_wins),
            rng=self._rng,
        )
        if window is None:
            with self._lock:
                self._ep_recent_windows[chosen_ep] = []
            window = compute_clip_window(
                est_dur, skip_segments=ep_src.skip_segments, rng=self._rng
            )
        if window is None:
            return None

        start_sec, end_sec = window
        with self._lock:
            hist = self._ep_recent_windows.setdefault(chosen_ep, [])
            hist.append((int(start_sec), int(end_sec)))
            if len(hist) > 12:
                self._ep_recent_windows[chosen_ep] = hist[-12:]

        picked_q = ep_src.pick_quality(self.preferred_quality)
        raw_item = self._scoped_raw_item if self._scoped_raw_item is not None else _build_raw_item(cand)

        return {
            "clip_id": uuid.uuid4().hex[:12],
            "shikimori_id": sid,
            "title": cand.title,
            "title_orig": cand.title_orig,
            "year": cand.year,
            "score": cand.score if cand.score > 0 else None,
            "status": cand.status,
            "kind": cand.kind,
            "genres": list(cand.genres),
            "studios": list(cand.studios),
            "related_count": cand.related_count,
            "poster_url": cand.poster_url,
            "shikimori_url": cand.shikimori_url,
            "episode": int(chosen_ep),
            "series_count": int(series_count) if series_count is not None else 0,
            "translation_id": str(tr["id"]),
            "translation_name": str(tr.get("name") or ""),
            "translation_type": str(tr.get("type") or ""),
            "translation_raw_json": json.dumps(tr, ensure_ascii=False),
            "qualities": list(ep_src.qualities),
            "picked_quality": picked_q,
            "stream_url": ep_src.stream_url(picked_q),
            "hls_url": ep_src.hls_url(picked_q),
            "supports_mp4": bool(ep_src.supports_mp4),
            "stream_urls": {str(q): ep_src.stream_url(q) for q in ep_src.qualities},
            "hls_urls": {str(q): ep_src.hls_url(q) for q in ep_src.qualities},
            "start_sec": int(start_sec),
            "end_sec": int(end_sec),
            "clip_duration": int(end_sec - start_sec),
            "est_episode_duration": int(est_dur),
            "skip_segments": [[int(a), int(b)] for a, b in ep_src.skip_segments],
            "reaction": self._current_reaction(sid),
            "is_favorite": favorites.is_favorite(sid),
            "raw_item_json": json.dumps(raw_item, ensure_ascii=False),
            "_features": cand.features_dict(),
        }

    def _prefetch_one(self, generation: int) -> dict | None:
        if self._scoped_candidate is not None:
            for _ in range(4):
                if self._closed:
                    return None
                with self._lock:
                    if generation != self._generation:
                        return None
                clip = self._resolve_scoped_clip()
                if clip is not None:
                    with self._lock:
                        if generation == self._generation and not self._closed:
                            self._ready_queue.append(clip)
                            return clip
                    return None
            return None

        for _ in range(6):
            if self._closed:
                return None
            with self._lock:
                if generation != self._generation:
                    return None
            cand = self._select_candidate()
            if cand is None:
                return None
            with self._lock:
                self._inflight_sids.add(cand.shikimori_id)
            try:
                clip = self._resolve_candidate_to_clip(cand)
            finally:
                with self._lock:
                    self._inflight_sids.discard(cand.shikimori_id)
            if clip is not None:
                with self._lock:
                    if generation == self._generation and not self._closed:
                        self._ready_queue.append(clip)
                        self._queued_sids_history.append(cand.shikimori_id)
                        if cand.franchise:
                            self._queued_franchises_history.append(cand.franchise)
                        self._last_genres = list(cand.genres)
                        return clip
                return None
        return None

    def _prune_inflight_locked(self) -> None:
        self._inflight = [f for f in self._inflight if not f.done()]

    def _schedule_refill(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._prune_inflight_locked()
            needed = self.buffer_target - (len(self._ready_queue) + len(self._inflight))
            gen = self._generation
            for _ in range(max(0, needed)):
                fut = self._executor.submit(self._prefetch_one, gen)
                fut.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
                self._inflight.append(fut)

    def _strip_internal(self, clip: dict) -> dict:
        return {k: v for k, v in clip.items() if not k.startswith("_")}

    def _apply_preferred_quality(self, clip: dict, preferred_quality: int | None) -> None:
        if preferred_quality is None:
            return
        qualities = sorted(int(q) for q in (clip.get("qualities") or []) if q)
        if not qualities:
            return
        pref = int(preferred_quality)
        candidates = [q for q in qualities if q <= pref]
        picked = max(candidates) if candidates else min(qualities)
        clip["picked_quality"] = picked
        stream_urls = clip.get("stream_urls") or {}
        hls_urls = clip.get("hls_urls") or {}
        if str(picked) in stream_urls:
            clip["stream_url"] = stream_urls[str(picked)]
        if str(picked) in hls_urls:
            clip["hls_url"] = hls_urls[str(picked)]

    def next_batch(self, count: int = 1, preferred_quality: int | None = None) -> list[dict]:
        """Возвращает до `count` готовых клипов и дозаполняет фоновый буфер.

        Если передан `preferred_quality` (например `360` в ускоренном режиме),
        подставляет соответствующий URL из уже разрешённых `stream_urls`/`hls_urls`,
        сохраняя остальные качества для последующего фонового апгрейда."""
        target = max(1, min(10, int(count)))
        result: list[dict] = []

        # Забираем уже готовые из буфера
        with self._lock:
            while self._ready_queue and len(result) < target:
                clip = self._ready_queue.popleft()
                result.append(clip)

        # Запускаем предзагрузку, если не хватило
        self._schedule_refill()

        # Дожидаемся любого первого завершившегося воркера (FIRST_COMPLETED)
        attempts = 0
        while len(result) < target and attempts < target * 4 and not self._closed:
            attempts += 1
            with self._lock:
                if self._ready_queue:
                    result.append(self._ready_queue.popleft())
                    continue
                self._prune_inflight_locked()
                pending = list(self._inflight)
            if pending:
                wait(pending, timeout=20.0, return_when=FIRST_COMPLETED)
                with self._lock:
                    while self._ready_queue and len(result) < target:
                        result.append(self._ready_queue.popleft())
            else:
                clip = self._prefetch_one(self._generation)
                if clip is not None:
                    with self._lock:
                        try:
                            self._ready_queue.remove(clip)
                        except ValueError:
                            pass
                    result.append(clip)
                else:
                    break

        public_batch: list[dict] = []
        for clip in result:
            sid = clip["shikimori_id"]
            with self._lock:
                self._served_clips[clip["clip_id"]] = clip
                if len(self._served_clips) > 150:
                    oldest_key = next(iter(self._served_clips))
                    self._served_clips.pop(oldest_key, None)
            record_clip_shown(sid, clip["episode"], (clip.get("_features") or {}).get("franchise", ""))
            # Обновляем динамические поля (избранное/реакция/качество)
            clip["is_favorite"] = favorites.is_favorite(sid)
            clip["reaction"] = self._current_reaction(sid)
            self._apply_preferred_quality(clip, preferred_quality)
            public_batch.append(self._strip_internal(clip))

        self._schedule_refill()
        return public_batch

    def record_feedback(
        self,
        clip_id: str,
        event: str,
        watch_seconds: float = 0.0,
        clip_duration: float = 0.0,
    ) -> dict:
        with self._lock:
            clip = self._served_clips.get(str(clip_id))
        if clip is None:
            return {"ok": False, "reaction": None}

        features = clip.get("_features") or {
            "shikimori_id": clip.get("shikimori_id"),
            "score": clip.get("score"),
            "genres": clip.get("genres") or [],
            "studios": clip.get("studios") or [],
            "era": _bucket_era(clip.get("year")),
            "status": clip.get("status") or "released",
            "format_bucket": _bucket_format(clip.get("kind") or "tv", clip.get("series_count") or 1),
            "duration_bucket": _bucket_duration((clip.get("est_episode_duration") or 1440) // 60),
            "related_bucket": _bucket_related(clip.get("related_count") or 0),
            "rating": "unknown",
        }
        new_reaction = record_feedback(
            features,
            event,
            episode=clip.get("episode"),
            watch_seconds=watch_seconds,
            clip_duration=clip_duration,
        )
        clip["reaction"] = new_reaction

        # При явной реакции (like/dislike) пересчитываем ещё не выданный хвост буфера
        # (в моно-ленте одного аниме буфер не сбрасываем)
        if self._scoped_candidate is None and str(event).strip().lower() in ("like", "dislike"):
            with self._lock:
                self._generation += 1
                self._ready_queue.clear()
                self._queued_sids_history.clear()
                self._queued_franchises_history.clear()
            self._schedule_refill()

        return {"ok": True, "reaction": new_reaction}

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._ready_queue.clear()
            counted = self._counted_active
            self._counted_active = False
        if counted:
            global _active_sessions_count
            with _active_sessions_lock:
                _active_sessions_count = max(0, _active_sessions_count - 1)
        self._executor.shutdown(wait=False, cancel_futures=True)
