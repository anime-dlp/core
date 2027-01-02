"""Полная очистка кэша по кнопке «Обновить».

Кэшей у программы три (дисковый, in-memory предзагрузка и singleton
KodikParser) плюс сохранённый токен Kodik; кнопка «Обновить» должна сбросить
всё сразу, иначе часть данных продолжит отдаваться из памяти. Избранное
(DATA_DIR/favorites.json) кэшем не является и не трогается.
"""

from anime_dlp.core import anime_service, cache, prefetch, shikimori_reviews, shorts, token_manager


def clear_all_caches() -> None:
    cache.clear_all()
    token_manager.delete_token()
    anime_service.reset_parser()
    prefetch.clear()
    shorts.clear_pool_cache()
    shorts.clear_prefetch_cache()
    shikimori_reviews.clear_slug_cache()
