from concurrent.futures import ThreadPoolExecutor
import json
import re
import threading

from anime_parsers_ru import KodikList, KodikParser, errors
from anime_parsers_ru.api_kodik import Api

from anime_dlp.core import cache
from anime_dlp.core.anime_info import extract_anime_info
from anime_dlp.core.token_manager import load_token, save_token


def _clean_surrogates(text: str) -> str:
    return "".join(c if not "\uD800" <= c <= "\uDFFF" else "?" for c in text)


def _dedupe_by_anime(items: list[dict]) -> list[dict]:
    """Kodik часто отдаёт несколько записей (разные переводы/источники) для
    одного и того же аниме — оставляем по одной записи на shikimori_id, либо
    (kinopoisk_id, title)/(imdb_id, title), чтобы разные сезоны одного тайтла
    с общим ID Кинопоиска/IMDb не склеивались между собой."""
    seen = {}
    for item in items:
        key = (
            item.get("shikimori_id")
            or ((item.get("kinopoisk_id"), item.get("title")) if item.get("kinopoisk_id") else None)
            or ((item.get("imdb_id"), item.get("title")) if item.get("imdb_id") else None)
            or item.get("title")
            or item.get("link")
        )
        if key not in seen:
            seen[key] = item
    return list(seen.values())


_parser: KodikParser | None = None
_parser_lock = threading.Lock()


def _get_parser() -> KodikParser:
    """Парсер кэшируется на уровне процесса: с validate_token=True каждое
    создание KodikParser делает 5 доп. запросов к Kodik, а фоновая
    предзагрузка (gui/prefetch.py) вызывает _get_parser() десятки раз подряд
    — пересоздание парсера на каждый вызов умножило бы число запросов."""
    global _parser
    with _parser_lock:
        if _parser is None:
            token = load_token()
            _parser = KodikParser(token=token, validate_token=token is not None)
            if _parser.TOKEN and _parser.TOKEN != token:
                save_token(_parser.TOKEN)
        return _parser


def reset_parser() -> None:
    """Сбрасывает закэшированный парсер — следующий вызов создаст новый и
    заново получит токен. Нужен кнопке «Обновить» в GUI, которая удаляет
    сохранённый токен вместе с кэшем."""
    global _parser
    with _parser_lock:
        _parser = None


def search_anime(title: str) -> list[dict]:
    title = _clean_surrogates(title)
    cache_key = f"search:v2:{title.strip().lower()}"
    cached = cache.get_cached_json(cache_key)
    if cached is not None:
        return cached

    parser = _get_parser()
    results = parser.search(
        title=title,
        limit=_POPULAR_PAGE_LIMIT,
        include_material_data=True,
        only_anime=True,
        strict=False,
    )
    deduped = _dedupe_by_anime(results)
    cache.store_json(cache_key, deduped)
    return deduped


def get_anime_info(shikimori_id: str) -> dict:
    cache_key = f"info:{shikimori_id}"
    cached = cache.get_cached_json(cache_key)
    if cached is not None:
        return cached

    parser = _get_parser()
    info = parser.get_info(id=shikimori_id, id_type="shikimori")
    cache.store_json(cache_key, info)
    return info


_POPULAR_PAGE_LIMIT = 100  # максимум, который отдаёт Kodik API за один запрос

# Жанры для раздела «Категории». Берём готовый список из библиотеки, чтобы
# ничего не хардкодить: это те же русские строки, что Kodik кладёт в
# material_data["anime_genres"] и что GUI показывает бейджами на странице
# аниме — значит, фильтр и отображение всегда согласованы.
GENRES: list[str] = Api.AnimeGenres.get_list()


def _list_anime(
    cache_prefix: str,
    genre: str | None,
    cursor: str | None,
    limit: int,
) -> tuple[list[dict], str | None]:
    """Возвращает (items, next_cursor). Чтобы получить следующую страницу
    ("Прогрузить ещё"), передайте next_cursor из предыдущего вызова обратно
    как cursor.

    Kodik отдаёт список отсортированным по рейтингу, но одному аниме может
    соответствовать много подряд идущих записей (разные переводы/источники),
    поэтому сырые страницы буферизуются и дедуплицируются, пока не наберётся
    нужное количество уникальных тайтлов — иначе "Прогрузить ещё" почти не
    добавляло бы новых обложек. cursor — непрозрачная JSON-строка с остатком
    буфера и ссылкой на следующую сырую страницу.
    """
    cache_key = f"{cache_prefix}:{cursor or 'first'}:{limit}"
    cached = cache.get_cached_json(cache_key)
    if cached is not None:
        return cached["items"], cached["next_cursor"]

    if cursor:
        state = json.loads(cursor)
        link: str | None = state.get("link")
        buffer: list[dict] = state.get("buffer", [])
        made_initial_request = True
    else:
        link = None
        buffer = []
        made_initial_request = False

    parser = _get_parser()
    unique = _dedupe_by_anime(buffer)
    while len(unique) < limit:
        # allow_warnings=False: при неизвестном жанре билдер печатает
        # предупреждение прямо в stdout, а мы вызываемся из фонового потока
        # GUI и из-под rich-прогрессбара в CLI.
        #
        # _args={} обязателен: у Api.__init__ в anime_parsers_ru этот параметр
        # объявлен изменяемым значением по умолчанию (_args: dict = {}), то
        # есть один и тот же словарь на весь процесс. Без явного пустого
        # словаря фильтр .anime_genres() из запроса по жанру протекал бы во
        # все последующие запросы — «Главное» показывало бы тайтлы последнего
        # открытого жанра.
        query = KodikList(token=parser.TOKEN, allow_warnings=False, _args={})
        if genre:
            query = query.anime_genres(genre)
        try:
            if link is not None:
                raw = query.api_request(link=link)
            elif not made_initial_request:
                raw = (
                    query.anime_status("released")
                    .sort(Api.Sort.shikimori_rating)
                    .order(Api.Order.desc)
                    .limit(_POPULAR_PAGE_LIMIT)
                    .with_material_data(True)
                    .execute(return_json=True)
                )
                made_initial_request = True
            else:
                break  # больше сырых страниц нет
        except errors.NoResults:
            # Kodik отвечает ошибкой, а не пустым списком, когда под фильтр
            # ничего не подошло (узкий жанр или конец пагинации).
            break
        buffer.extend(raw.get("results", []))
        unique = _dedupe_by_anime(buffer)
        link = raw.get("next_page")

    items = unique[:limit]
    leftover = unique[limit:]
    next_cursor = json.dumps({"link": link, "buffer": leftover}) if (leftover or link) else None

    cache.store_json(cache_key, {"items": items, "next_cursor": next_cursor})
    return items, next_cursor


def get_popular_anime(
    cursor: str | None = None, limit: int = 10
) -> tuple[list[dict], str | None]:
    """Популярное для раздела «Главное» — весь каталог по рейтингу."""
    return _list_anime("popular", None, cursor, limit)


def get_genre_anime(
    genre: str, cursor: str | None = None, limit: int = 10
) -> tuple[list[dict], str | None]:
    """То же самое, но с серверной фильтрацией по жанру (раздел «Категории»)."""
    return _list_anime(f"genre:{genre}", genre, cursor, limit)


def get_download_link(
    shikimori_id: str, episode: int, translation_id: str
) -> tuple[str, int, list]:
    parser = _get_parser()
    return parser.get_link(
        id=shikimori_id,
        id_type="shikimori",
        seria_num=episode,
        translation_id=translation_id,
    )


def get_anime_by_shikimori_id(shikimori_id: str | int) -> dict | None:
    """Ищет полную запись Kodik по shikimori_id."""
    if not shikimori_id:
        return None
    sid = str(shikimori_id).strip()
    cache_key = f"item:shikimori:{sid}"
    cached = cache.get_cached_json(cache_key)
    if cached is not None:
        return cached

    try:
        parser = _get_parser()
        res = parser.search_by_id(sid, "shikimori")
        if res and isinstance(res, list) and isinstance(res[0], dict):
            item = res[0]
            cache.store_json(cache_key, item)
            return item
    except Exception:
        pass
    return None


_SHIKIMORI_ANIME_ID_RE = re.compile(r"/animes/(?:z)?(\d+)")


def _extract_related_anime_id(entry: dict) -> str | None:
    url = entry.get("url")
    if not isinstance(url, str):
        return None
    match = _SHIKIMORI_ANIME_ID_RE.search(url)
    return match.group(1) if match else None


def get_shikimori_rating(
    shikimori_id: str | int | None, shikimori_url: str | None = None
) -> dict:
    """Получает собственный рейтинг и число голосов с Shikimori (/api/animes/<id>),
    а не MAL-рейтинг из material_data Kodik. Результат кэшируется в CACHE_DIR.
    """
    from anime_dlp.core.http import get_session
    from anime_dlp.core.shikimori_reviews import _extract_numeric_id

    clean_id = _extract_numeric_id(shikimori_id, shikimori_url)
    if not clean_id:
        return {}

    cache_key = f"shiki_rating:v1:{clean_id}"
    cached = cache.get_cached_json(cache_key)
    if cached is not None:
        return cached

    url = f"https://shikimori.io/api/animes/{clean_id}"
    try:
        response = get_session().get(url, timeout=(8, 15), headers={"Referer": None})
        response.raise_for_status()
        raw = response.json()
        if not isinstance(raw, dict):
            return {}

        score_raw = raw.get("score")
        try:
            score = float(score_raw) if score_raw not in (None, "", 0, "0", "0.0") else None
        except (TypeError, ValueError):
            score = None

        votes: int | None = None
        stats = raw.get("rates_scores_stats")
        if isinstance(stats, list):
            total_votes = sum(
                int(entry["value"])
                for entry in stats
                if isinstance(entry, dict) and isinstance(entry.get("value"), (int, float))
            )
            if total_votes > 0:
                votes = total_votes

        result = {"score": score, "votes": votes}
        if score is not None or votes is not None:
            cache.store_json(cache_key, result)
        return result
    except Exception:
        return {}


def _fetch_kodik_poster(shikimori_id: str) -> str | None:
    item = get_anime_by_shikimori_id(shikimori_id)
    if not isinstance(item, dict):
        return None
    return extract_anime_info(item).poster_url


def _enrich_related_posters(data: dict) -> None:
    """Подменяет уменьшенные миниатюры Shikimori (`mini_alt_2x` / `main_alt_2x`)
    в связанных аниме на тот же постер из Kodik, который используется при
    прямом переходе к тайтлу."""
    related = data.get("related")
    if not isinstance(related, list):
        return

    targets: list[tuple[dict, str]] = []
    unique_sids: list[str] = []
    seen_sids: set[str] = set()
    for entry in related:
        if not isinstance(entry, dict):
            continue
        rel_sid = _extract_related_anime_id(entry)
        if not rel_sid:
            continue
        targets.append((entry, rel_sid))
        if rel_sid not in seen_sids:
            seen_sids.add(rel_sid)
            unique_sids.append(rel_sid)

    if not targets:
        return

    if len(unique_sids) == 1:
        posters = {unique_sids[0]: _fetch_kodik_poster(unique_sids[0])}
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(unique_sids))) as executor:
            posters = dict(zip(unique_sids, executor.map(_fetch_kodik_poster, unique_sids)))

    for entry, rel_sid in targets:
        poster_url = posters.get(rel_sid)
        if poster_url:
            entry["picture"] = poster_url


def get_shikimori_additional_info(
    shikimori_id: str | int | None, shikimori_url: str | None = None
) -> dict:
    """Получает доп. информацию с Shikimori (связанные аниме, авторы, скриншоты)
    через parser.additional_anime_info(). Для связанных аниме постеры
    синхронизируются с Kodik, чтобы всегда отдавалась та же вариация постера,
    что и при прямом переходе к тайтлу. Результат кэшируется в CACHE_DIR.
    """
    if not shikimori_id and not shikimori_url:
        return {}

    sid = str(shikimori_id).strip() if shikimori_id else ""
    cache_key = f"shiki_add:v2:{sid or shikimori_url}"
    cached = cache.get_cached_json(cache_key)
    if cached is not None:
        return cached

    url = shikimori_url
    if not url and sid:
        url_sid = sid if sid.startswith("z") else f"z{sid}"
        url = f"https://shikimori.io/animes/{url_sid}"

    if not url:
        return {}

    try:
        from anime_parsers_ru import ShikimoriParser

        parser = ShikimoriParser()
        data = parser.additional_anime_info(url)
        if isinstance(data, dict):
            _enrich_related_posters(data)
            cache.store_json(cache_key, data)
            return data
    except Exception:
        pass

    return {}
