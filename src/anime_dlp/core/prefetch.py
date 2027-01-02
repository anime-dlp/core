"""Фоновая предзагрузка доп. информации об аниме (озвучки/серии).
Как только тайтл появляется в сетке каталога или в
результатах поиска, запускается фоновый запрос get_anime_info — к моменту,
когда пользователь откроет DetailsPage, результат обычно уже готов."""

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

from anime_dlp.core.anime_service import get_anime_info

_MAX_WORKERS = 3  # ограничиваем параллелизм запросов к Kodik
_executor = ThreadPoolExecutor(max_workers=_MAX_WORKERS, thread_name_prefix="info-prefetch")
_lock = threading.Lock()
_idle_event = threading.Event()
_idle_event.set()
_last_activity: float = 0.0
_cache: dict[str, dict] = {}
_futures: dict[str, Future] = {}
_generation = 0  # растёт при clear(), см. _do_fetch


def prefetch(shikimori_id: str | None) -> None:
    """Запускает фоновую загрузку доп. инфы, если она ещё не запущена и не
    закэширована. Безопасно вызывать многократно для одного и того же id."""
    global _last_activity
    if not shikimori_id:
        return
    with _lock:
        if shikimori_id in _cache or shikimori_id in _futures:
            return
        _idle_event.clear()
        _last_activity = time.monotonic()
        _futures[shikimori_id] = _executor.submit(_do_fetch, shikimori_id)


def _do_fetch(shikimori_id: str) -> dict:
    global _last_activity
    with _lock:
        generation = _generation
    try:
        info = get_anime_info(shikimori_id)
    except Exception:
        with _lock:
            _futures.pop(shikimori_id, None)
            _last_activity = time.monotonic()
            if not _futures:
                _idle_event.set()
        raise
    with _lock:
        # Если кэш успели очистить, пока запрос был в полёте, результат
        # относится к прошлой «эпохе» — вернуть его вызывающему можно, а
        # класть обратно в только что очищенный кэш нельзя.
        if generation == _generation:
            _cache[shikimori_id] = info
        _futures.pop(shikimori_id, None)
        _last_activity = time.monotonic()
        if not _futures:
            _idle_event.set()
    return info


def clear() -> None:
    """Сбрасывает кэш предзагруженной информации об аниме (кнопка
    «Обновить» в GUI)."""
    global _generation, _last_activity
    with _lock:
        _generation += 1
        _cache.clear()
        _last_activity = time.monotonic()


def pending_count() -> int:
    """Возвращает количество активных фоновых задач предзагрузки карточек."""
    with _lock:
        return len(_futures)


def is_idle() -> bool:
    """True, если нет незавершённых задач предзагрузки карточек аниме."""
    with _lock:
        return not _futures


def last_activity_time() -> float:
    """Монотонная метка времени последней активности предзагрузки карточек."""
    with _lock:
        return _last_activity


def wait_until_idle(timeout: float | None = None, quiet_seconds: float = 0.0) -> bool:
    """Ждёт завершения всех задач предзагрузки карточек и тихого окна `quiet_seconds`.

    Возвращает True, если предзагрузка свободна и выдержана пауза, иначе False по таймауту."""
    deadline = None if timeout is None else (time.monotonic() + max(0.0, float(timeout)))
    quiet = max(0.0, float(quiet_seconds))
    while True:
        remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
        if not _idle_event.wait(timeout=remaining):
            return False
        with _lock:
            if _futures:
                continue
            elapsed = time.monotonic() - _last_activity
        if elapsed >= quiet:
            return True
        wait_for = quiet - elapsed
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0:
                return False
            wait_for = min(wait_for, rem)
        time.sleep(wait_for)


def get_or_fetch(shikimori_id: str) -> dict:
    """Блокирующий вызов — безопасен из фонового потока. Отдаёт
    готовый кэш, дожидается уже запущенной предзагрузки или запускает новую."""
    with _lock:
        cached = _cache.get(shikimori_id)
        future = _futures.get(shikimori_id)
    if cached is not None:
        return cached
    if future is not None:
        return future.result()
    return _do_fetch(shikimori_id)
