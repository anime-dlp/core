"""Получение и разбор комментариев обсуждения аниме на Shikimori (топик тайтла).

В отличие от `shikimori_reviews.py` (рецензии с оценками), этот модуль работает
с официальным REST API обсуждений: `/api/animes/<id>` -> `topic_id`,
`/api/topics/<topic_id>` -> `comments_count` и
`/api/comments?commentable_id=<topic_id>&commentable_type=Topic`.
"""

from __future__ import annotations

import re
from datetime import datetime

from bs4 import BeautifulSoup, NavigableString

from anime_dlp.core import cache
from anime_dlp.core.http import get_session
from anime_dlp.core.shikimori_reviews import _extract_numeric_id

_SHIKIMORI_HOST = "https://shikimori.io"
_SHIKIMORI_HEADERS = {"Referer": None, "User-Agent": "anime-dlp"}
_TOPIC_ID_TTL_SECONDS = 24 * 3600
_COMMENTS_TTL_SECONDS = 5 * 60

_RU_MONTHS_SHORT = {
    1: "янв",
    2: "фев",
    3: "мар",
    4: "апр",
    5: "май",
    6: "июн",
    7: "июл",
    8: "авг",
    9: "сен",
    10: "окт",
    11: "ноя",
    12: "дек",
}


def _format_russian_date(iso_str: str | None) -> str:
    if not isinstance(iso_str, str) or not iso_str.strip():
        return ""
    raw = iso_str.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        month = _RU_MONTHS_SHORT.get(dt.month, "")
        return f"{dt.day} {month} {dt.year}".strip()
    except ValueError:
        return raw[:10]


def _extract_spoiler_text(spoiler_el) -> str:
    # На Shikimori у блока спойлера первый label/span часто является кнопкой «спойлер»
    toggle = spoiler_el.find(["span", "label"], recursive=False)
    if toggle is not None:
        classes = toggle.get("class") or []
        label_txt = toggle.get_text(strip=True).lower()
        if "b-spoiler_block" not in classes and (
            label_txt in ("спойлер", "spoiler", "скрытый текст")
            or "label" in " ".join(classes)
            or toggle.name == "label"
        ):
            toggle.decompose()
    inner_html = spoiler_el.decode_contents()
    inner = parse_comment_html(inner_html) if inner_html else spoiler_el.get_text(" ", strip=True)
    inner = inner.strip()
    return f"[Спойлер: {inner}]" if inner else ""


def parse_comment_html(html: str | None) -> str:
    """Разбирает `html_body` комментария Shikimori в читаемый текст
    с маркерами `[Спойлер: ...]` и `[Видео: <url>]`."""
    if not isinstance(html, str) or not html.strip():
        return ""

    soup = BeautifulSoup(html, "html.parser")

    for junk in soup.select("script, style, [hidden]"):
        junk.decompose()

    # Смайлы -> текстовый alt
    for smiley in soup.select("img.smiley"):
        alt = str(smiley.get("alt") or smiley.get("title") or "").strip()
        smiley.replace_with(NavigableString(f" {alt} " if alt else " "))

    # Встроенные видео -> [Видео: <url>]
    for video in soup.select(".b-video"):
        link = video.select_one("a.video-link") or video.select_one("a[href]")
        href = str(link.get("href") or "").strip() if link else ""
        if href.startswith("//"):
            href = "https:" + href
        video.replace_with(NavigableString(f"\n[Видео: {href}]\n" if href else "\n[Видео]\n"))

    # Спойлеры обрабатываем изнутри наружу, чтобы вложенные спойлеры не ломались
    for spoiler in reversed(soup.select(".b-spoiler_block, .b-spoiler_inline")):
        if spoiler.parent is None:
            continue
        is_block = "b-spoiler_block" in (spoiler.get("class") or [])
        marker = _extract_spoiler_text(spoiler)
        if is_block and marker:
            spoiler.replace_with(NavigableString(f"\n{marker}\n"))
        else:
            spoiler.replace_with(NavigableString(marker))

    # Цитаты
    for quote in soup.select("blockquote, .b-quote"):
        q_content = quote.select_one(".quoteable")
        if q_content is not None:
            q_text = q_content.get_text("\n", strip=True)
        else:
            q_text = quote.get_text("\n", strip=True)
        if q_text:
            quoted_lines = "\n".join(f"> {line}" for line in q_text.splitlines() if line.strip())
            quote.replace_with(NavigableString(f"\n{quoted_lines}\n"))
        else:
            quote.decompose()

    for br in soup.find_all("br"):
        br.replace_with("\n")

    for block in soup.find_all(["p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6"]):
        block.insert_before("\n")
        block.insert_after("\n")

    raw_text = soup.get_text()
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in raw_text.splitlines()]
    joined = "\n".join(lines)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip()


def _resolve_avatar_url(user: dict | None) -> str | None:
    if not isinstance(user, dict):
        return None
    image = user.get("image")
    if isinstance(image, dict):
        for key in ("x80", "x64", "x148", "x160", "x48"):
            val = image.get(key)
            if isinstance(val, str) and val.strip():
                url = val.strip()
                return f"{_SHIKIMORI_HOST}{url}" if url.startswith("/") else url
    avatar = user.get("avatar")
    if isinstance(avatar, str) and avatar.strip():
        url = avatar.strip()
        return f"{_SHIKIMORI_HOST}{url}" if url.startswith("/") else url
    return None


def _get_topic_id(clean_id: str) -> int | None:
    cache_key = f"shiki_topic_id:v1:{clean_id}"
    cached = cache.get_cached_json(cache_key, max_age=_TOPIC_ID_TTL_SECONDS)
    if isinstance(cached, dict) and cached.get("topic_id") is not None:
        return int(cached["topic_id"]) if cached["topic_id"] else None

    url = f"{_SHIKIMORI_HOST}/api/animes/{clean_id}"
    response = get_session().get(url, timeout=(8, 15), headers=_SHIKIMORI_HEADERS)
    response.raise_for_status()
    raw = response.json()
    if not isinstance(raw, dict):
        return None
    tid = raw.get("topic_id")
    topic_id = int(tid) if isinstance(tid, int) or (isinstance(tid, str) and tid.isdigit()) else None
    cache.store_json(cache_key, {"topic_id": topic_id or 0})
    return topic_id


def _get_topic_comments_count(topic_id: int, *, force_refresh: bool = False) -> int | None:
    cache_key = f"shiki_topic_meta:v1:{topic_id}"
    if not force_refresh:
        cached = cache.get_cached_json(cache_key, max_age=_COMMENTS_TTL_SECONDS)
        if isinstance(cached, dict) and "comments_count" in cached:
            val = cached["comments_count"]
            return int(val) if isinstance(val, (int, float)) else None

    url = f"{_SHIKIMORI_HOST}/api/topics/{topic_id}"
    try:
        response = get_session().get(url, timeout=(8, 15), headers=_SHIKIMORI_HEADERS)
        response.raise_for_status()
        raw = response.json()
        if isinstance(raw, dict):
            count_raw = raw.get("comments_count")
            count = int(count_raw) if isinstance(count_raw, (int, float)) else None
            cache.store_json(cache_key, {"comments_count": count})
            return count
    except Exception:
        pass
    return None


def get_shikimori_topic_info(
    shikimori_id: str | int | None,
    shikimori_url: str | None = None,
    *,
    include_count: bool = True,
    force_refresh: bool = False,
) -> dict:
    """Возвращает `{"topic_id": int | None, "comments_count": int | None}` для аниме."""
    clean_id = _extract_numeric_id(shikimori_id, shikimori_url)
    if not clean_id:
        return {"topic_id": None, "comments_count": None}

    try:
        topic_id = _get_topic_id(clean_id)
    except Exception:
        return {"topic_id": None, "comments_count": None}

    if not topic_id:
        return {"topic_id": None, "comments_count": 0}

    comments_count = (
        _get_topic_comments_count(topic_id, force_refresh=force_refresh)
        if include_count
        else None
    )
    return {"topic_id": topic_id, "comments_count": comments_count}


def _normalize_comment(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    cid = raw.get("id")
    if cid is None:
        return None

    user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
    author = str(user.get("nickname") or "Аноним").strip() or "Аноним"
    avatar_url = _resolve_avatar_url(user)
    created_iso = str(raw.get("created_at") or "").strip()

    html_body = raw.get("html_body")
    body = parse_comment_html(html_body) if isinstance(html_body, str) and html_body.strip() else ""
    if not body:
        plain = raw.get("body")
        body = plain.strip() if isinstance(plain, str) else ""

    return {
        "id": str(cid),
        "author": author,
        "avatar_url": avatar_url,
        "created_at": _format_russian_date(created_iso),
        "created_at_iso": created_iso,
        "body": body,
        "is_offtopic": bool(raw.get("is_offtopic")),
        "is_summary": bool(raw.get("is_summary")),
    }


def get_shikimori_comments(
    shikimori_id: str | int | None,
    shikimori_url: str | None = None,
    *,
    page: int = 1,
    limit: int = 20,
    force_refresh: bool = False,
) -> dict:
    """Загружает страницу комментариев обсуждения аниме на Shikimori.

    Shikimori возвращает до `limit + 1` записей, чтобы клиент мог определить
    наличие следующей страницы (`has_next`).
    """
    norm_page = max(1, int(page))
    norm_limit = max(1, min(50, int(limit)))

    topic_info = get_shikimori_topic_info(
        shikimori_id,
        shikimori_url,
        include_count=True,
        force_refresh=force_refresh,
    )
    topic_id = topic_info.get("topic_id")
    total_count = topic_info.get("comments_count")

    if not topic_id:
        return {
            "topic_id": None,
            "total_count": 0,
            "page": 1,
            "has_next": False,
            "comments": [],
        }

    cache_key = f"shiki_comments:v1:{topic_id}:{norm_page}:{norm_limit}"
    if not force_refresh:
        cached = cache.get_cached_json(cache_key, max_age=_COMMENTS_TTL_SECONDS)
        if isinstance(cached, dict):
            result = dict(cached)
            if total_count is not None:
                result["total_count"] = total_count
            return result

    url = f"{_SHIKIMORI_HOST}/api/comments"
    params = {
        "commentable_id": topic_id,
        "commentable_type": "Topic",
        "limit": norm_limit,
        "page": norm_page,
        "desc": 1,
    }
    response = get_session().get(
        url, params=params, timeout=(10, 20), headers=_SHIKIMORI_HEADERS
    )
    response.raise_for_status()
    raw_list = response.json()
    if not isinstance(raw_list, list):
        raw_list = []

    has_next = len(raw_list) > norm_limit
    sliced = raw_list[:norm_limit]

    comments: list[dict] = []
    seen_ids: set[str] = set()
    for entry in sliced:
        parsed = _normalize_comment(entry)
        if parsed and parsed["id"] not in seen_ids:
            seen_ids.add(parsed["id"])
            comments.append(parsed)

    result = {
        "topic_id": topic_id,
        "total_count": total_count if total_count is not None else len(comments),
        "page": norm_page,
        "has_next": has_next,
        "comments": comments,
    }
    cache.store_json(cache_key, result)
    return result
