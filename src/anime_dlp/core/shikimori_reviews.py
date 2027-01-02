"""Получение и разбор отзывов Shikimori (без интерактивных действий сайта)."""

from __future__ import annotations

import copy
import re
import threading

from bs4 import BeautifulSoup, NavigableString, Tag

from anime_dlp.core import cache
from anime_dlp.core.http import get_session

REVIEW_OPINIONS = ("all", "positive", "neutral", "negative")

_OPINION_LABELS = {
    "positive": "Положительный",
    "neutral": "Нейтральный",
    "negative": "Отрицательный",
}

_STATUS_LABELS = {
    "completed": "Просмотрено",
    "watching": "Смотрю",
    "dropped": "Брошено",
    "planned": "Запланировано",
    "on_hold": "Отложено",
    "rewatching": "Пересматриваю",
}

_ANIME_ID_RE = re.compile(r"/animes/[a-zA-Z]?(\d+)")
_ANIME_SLUG_RE = re.compile(r"/animes/([a-zA-Z]?\d+(?:-[^/?#]+)?)")
_DIGITS_RE = re.compile(r"(\d+)")
_SCORE_CLASS_RE = re.compile(r"^score-(\d+)$")
_SHIKIMORI_REVIEWS_HOST = "https://shikimori.io"

_slug_lock = threading.Lock()
_resolved_slugs: dict[str, str] = {}


def clear_slug_cache() -> None:
    """Сбрасывает in-memory кэш канонических слагов аниме Shikimori."""
    with _slug_lock:
        _resolved_slugs.clear()


def _extract_anime_slug(url: str | None, clean_id: str) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    match = _ANIME_SLUG_RE.search(url)
    if not match:
        return None
    slug = match.group(1).strip()
    digits = _DIGITS_RE.search(slug)
    if not digits or digits.group(1) != clean_id:
        return None
    return slug


def _fetch_canonical_slug(clean_id: str) -> str | None:
    url = f"{_SHIKIMORI_REVIEWS_HOST}/api/animes/{clean_id}"
    try:
        resp = get_session().get(url, timeout=(8, 15), headers={"Referer": None})
        resp.raise_for_status()
        raw = resp.json()
        if isinstance(raw, dict):
            return _extract_anime_slug(raw.get("url"), clean_id)
    except Exception:
        return None
    return None


def _extract_numeric_id(
    shikimori_id: str | int | None, shikimori_url: str | None = None
) -> str | None:
    if shikimori_id is not None:
        raw = str(shikimori_id).strip()
        if raw:
            match = _DIGITS_RE.search(raw)
            if match:
                return match.group(1)
    if isinstance(shikimori_url, str) and shikimori_url.strip():
        match = _ANIME_ID_RE.search(shikimori_url)
        if match:
            return match.group(1)
    return None


def _normalize_opinion(opinion: str | None) -> str:
    if isinstance(opinion, str):
        val = opinion.strip().lower()
        if val in REVIEW_OPINIONS:
            return val
    return "all"


def _build_reviews_url(anime_ref: str, opinion: str, page: int) -> str:
    url = f"{_SHIKIMORI_REVIEWS_HOST}/animes/{anime_ref}/reviews"
    if opinion in ("positive", "neutral", "negative"):
        url += f"/{opinion}"
    if page > 1:
        url += f"/page/{page}"
    return url


def _safe_int(text: str | None, default: int = 0) -> int:
    if not text:
        return default
    match = _DIGITS_RE.search(text)
    return int(match.group(1)) if match else default


def _extract_avatar_url(article: Tag) -> str | None:
    img = article.select_one("header a.author-link img")
    if img is None:
        return None
    srcset = img.get("srcset")
    if isinstance(srcset, str) and srcset.strip():
        first = srcset.split(",")[0].strip().split(" ")[0].strip()
        if first:
            return first
    src = img.get("src")
    return src.strip() if isinstance(src, str) and src.strip() else None


def _extract_body_text(body_el: Tag | None) -> str:
    if body_el is None:
        return ""
    body_copy = copy.copy(body_el)

    for junk in body_copy.select(".b-replies, script, style, [hidden]"):
        junk.decompose()

    for spoiler in body_copy.select(".b-spoiler_block"):
        toggle = spoiler.find(["span", "label"], recursive=False)
        if toggle is not None:
            toggle.decompose()
        inner = spoiler.get_text(" ", strip=True)
        spoiler.replace_with(NavigableString(f"\n[Спойлер: {inner}]\n" if inner else ""))

    for br in body_copy.find_all("br"):
        br.replace_with("\n")

    for quote in body_copy.select("blockquote"):
        q_text = quote.get_text("\n", strip=True)
        if q_text:
            quoted_lines = "\n".join(f"> {line}" for line in q_text.splitlines() if line.strip())
            quote.replace_with(NavigableString(f"\n{quoted_lines}\n"))
        else:
            quote.decompose()

    for block in body_copy.find_all(["p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6"]):
        block.insert_before("\n")
        block.insert_after("\n")

    raw_text = body_copy.get_text()
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in raw_text.splitlines()]
    joined = "\n".join(lines)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip()


def _parse_review_article(article: Tag) -> dict | None:
    review_id = (article.get("id") or article.get("data-track_topic") or "").strip()
    if not review_id:
        data_url = str(article.get("data-url") or "").strip()
        review_id = data_url or str(abs(hash(article.get_text()[:64])))

    name_el = article.select_one("header .name")
    author = name_el.get_text(strip=True) if name_el else ""
    if not author:
        author = str(article.get("data-user_nickname") or "Аноним").strip()

    avatar_url = _extract_avatar_url(article)

    opinion = "neutral"
    opinion_el = article.select_one(".review-info .opinion") or article.select_one(".review-info .label")
    if opinion_el:
        classes = opinion_el.get("class") or []
        for candidate in ("positive", "neutral", "negative"):
            if candidate in classes:
                opinion = candidate
                break

    label_el = article.select_one(".review-info .label")
    opinion_label = label_el.get_text(strip=True) if label_el else ""
    if not opinion_label:
        opinion_label = _OPINION_LABELS.get(opinion, "Нейтральный")

    author_score: int | None = None
    score_el = article.select_one(".user-rate .stars.score")
    if score_el:
        for cls in score_el.get("class") or []:
            match = _SCORE_CLASS_RE.match(cls)
            if match:
                val = int(match.group(1))
                if val > 0:
                    author_score = val
                break

    author_status_key: str | None = None
    author_status: str | None = None
    list_el = article.select_one(".user-rate .b-add_to_list")
    if list_el:
        for cls in list_el.get("class") or []:
            if cls in _STATUS_LABELS:
                author_status_key = cls
                break
        status_name_el = list_el.select_one(".status-name")
        if status_name_el:
            raw_status = status_name_el.get("data-text") or status_name_el.get_text(strip=True)
            if isinstance(raw_status, str) and raw_status.strip():
                author_status = raw_status.strip()
        if not author_status and author_status_key:
            author_status = _STATUS_LABELS.get(author_status_key)

    votes_for = _safe_int(
        (article.select_one(".b-critique_votes .votes-for") or Tag(name="span")).get_text()
    )
    votes_against = _safe_int(
        (article.select_one(".b-critique_votes .votes-against") or Tag(name="span")).get_text()
    )
    comments_count = _safe_int(
        (article.select_one(".b-status-line .comments") or Tag(name="span")).get_text()
    )

    time_el = article.select_one(".b-status-line .created_at time")
    created_at = time_el.get_text(strip=True) if time_el else ""
    created_at_iso = ""
    if time_el and isinstance(time_el.get("datetime"), str):
        created_at_iso = time_el["datetime"].strip()

    body = _extract_body_text(article.select_one('.body[itemprop="text"]') or article.select_one(".body"))

    return {
        "id": review_id,
        "author": author,
        "avatar_url": avatar_url,
        "opinion": opinion,
        "opinion_label": opinion_label,
        "author_score": author_score,
        "author_status": author_status,
        "author_status_key": author_status_key,
        "votes_for": votes_for,
        "votes_against": votes_against,
        "comments_count": comments_count,
        "created_at": created_at,
        "created_at_iso": created_at_iso,
        "body": body,
    }


def parse_shikimori_reviews_html(
    html: str, *, opinion: str = "all", page: int = 1
) -> dict:
    """Разбирает HTML страницы отзывов Shikimori в единый JSON-совместимый словарь."""
    soup = BeautifulSoup(html, "html.parser")

    counts = {"all": 0, "positive": 0, "neutral": 0, "negative": 0}
    for node in soup.select(".navigation-node[data-opinion]"):
        raw_op = (node.get("data-opinion") or "").strip().lower()
        key = raw_op if raw_op in ("positive", "neutral", "negative") else "all"
        count_el = node.select_one(".count")
        if count_el:
            counts[key] = _safe_int(count_el.get_text())

    reviews: list[dict] = []
    seen_ids: set[str] = set()
    for article in soup.select("article.b-review-topic"):
        parsed = _parse_review_article(article)
        if parsed and parsed["id"] not in seen_ids:
            seen_ids.add(parsed["id"])
            reviews.append(parsed)

    has_next = soup.select_one("a.next") is not None

    return {
        "counts": counts,
        "opinion": _normalize_opinion(opinion),
        "page": max(1, int(page)),
        "has_next": has_next,
        "reviews": reviews,
    }


def get_shikimori_reviews(
    shikimori_id: str | int | None,
    shikimori_url: str | None = None,
    opinion: str = "all",
    page: int = 1,
) -> dict:
    """Загружает отзывы Shikimori с фильтрацией по тональности и пагинацией.
    Результат кэшируется в CACHE_DIR.
    """
    clean_id = _extract_numeric_id(shikimori_id, shikimori_url)
    if not clean_id:
        return {
            "counts": {"all": 0, "positive": 0, "neutral": 0, "negative": 0},
            "opinion": _normalize_opinion(opinion),
            "page": 1,
            "has_next": False,
            "reviews": [],
        }

    norm_opinion = _normalize_opinion(opinion)
    norm_page = max(1, int(page))
    cache_key = f"shiki_reviews:v1:{clean_id}:{norm_opinion}:{norm_page}"
    cached = cache.get_cached_json(cache_key)
    if cached is not None:
        return cached

    with _slug_lock:
        cached_slug = _resolved_slugs.get(clean_id)
    url_slug = _extract_anime_slug(shikimori_url, clean_id)
    primary_ref = cached_slug or url_slug or clean_id

    session = get_session()
    tried_refs: set[str] = set()
    used_ref = primary_ref

    def _fetch_for_ref(ref: str):
        tried_refs.add(ref)
        url = _build_reviews_url(ref, norm_opinion, norm_page)
        return session.get(url, timeout=(10, 20), headers={"Referer": None})

    response = _fetch_for_ref(primary_ref)

    if response.status_code == 404:
        z_ref = f"z{clean_id}"
        if z_ref not in tried_refs:
            used_ref = z_ref
            response = _fetch_for_ref(z_ref)

    if response.status_code == 404:
        canonical = _fetch_canonical_slug(clean_id)
        if canonical and canonical not in tried_refs:
            used_ref = canonical
            response = _fetch_for_ref(canonical)

    response.raise_for_status()

    resp_url = getattr(response, "url", None)
    resolved_slug = _extract_anime_slug(resp_url, clean_id) if isinstance(resp_url, str) else None
    if not resolved_slug and isinstance(used_ref, str) and used_ref != clean_id:
        resolved_slug = used_ref
    if resolved_slug:
        with _slug_lock:
            _resolved_slugs[clean_id] = resolved_slug

    result = parse_shikimori_reviews_html(
        response.text, opinion=norm_opinion, page=norm_page
    )
    cache.store_json(cache_key, result)
    return result
