# anime-dlp/core — Архитектура и инструкции

Этот репозиторий содержит общее чисто-Python ядро (`anime_dlp.core`) и CLI-оболочку (`anime-dlp`).
Графические клиенты вынесены в отдельные репозитории:
- `anime-dlp/anime-dlp-desktop` (GTK4 + libadwaita + libmpv)
- `anime-dlp/anime-dlp-apple` (SwiftUI + AVKit + PythonKit для macOS/iOS/iPadOS)

## Структура
```
core/
├── src/anime_dlp/
│   ├── __init__.py          # __version__ из importlib.metadata("anime-dlp")
│   ├── main.py              # Точка входа CLI (-d, --logging, -a, -V, --gui мост)
│   ├── about.py             # Сведения о программе (версия, ссылки, лицензия, библиотеки)
│   ├── config.py            # DATA_DIR, CACHE_DIR, DOWNLOAD_DIR, HEADERS, NUM_THREADS
│   ├── filenames.py         # Безопасные имена файлов
│   ├── labels.py            # Текстовые метки (типы тайтлов, статусы)
│   ├── logger.py            # Логирование консоли в файл (--logging)
│   ├── cli/                 # Интерфейс командной строки (rich)
│   └── core/                # Публичное ядро (ленивые реэкспорты в __init__.py)
│       ├── anime_service.py # Поиск, каталог, жанры, ссылки Kodik, доп. инфо Shikimori
│       ├── anime_info.py    # Разбор material_data
│       ├── cache.py         # Дисковый кэш обложек и метаданных
│       ├── downloader.py    # Многопоточное Range-скачивание, докачка, HLS через ffmpeg
│       ├── episodes.py      # Пакетное скачивание серий (общее для CLI и GUI)
│       ├── favorites.py     # Избранное (DATA_DIR/favorites.json)
│       ├── formatting.py    # Форматирование байтов/скорости/времени, итог скачивания
│       ├── genre_posters.py # Статичные 19 обложек жанров (core/assets/genre_posters/*.jpg)
│       ├── http.py          # Потоковые keep-alive HTTP-сессии с retry
│       ├── jsonstore.py     # Атомарное чтение/запись JSON
│       ├── playback.py      # Источник серий для онлайн-плеера
│       ├── prefetch.py      # Фоновая предзагрузка озвучек/серий
│       ├── refresh.py       # Полный сброс кэшей и токена
│       ├── settings.py      # Настройки и экспорт/импорт резервной копии
│       ├── token_manager.py # Хранение и получение Kodik-токена
│       ├── translations.py  # Сохранённые озвучки
│       └── watch_history.py # Просмотренные серии и позиции (CACHE_DIR/watched.json)
├── scripts/
│   ├── build_package.sh     # Сборка wheel + sdist в dist/
│   └── bump_version.py      # Инкремент patch-версии в pyproject.toml (вызывается в CI)
└── tests/                   # python -m unittest discover -s tests
```

## Правила совместимости API
- `anime_dlp.core` — стабильный контракт для `anime-dlp-desktop` и `anime-dlp-apple`. Не ломайте сигнатуры реэкспортов без синхронного обновления GUI-клиентов.
- Пакет `core` должен оставаться **100% pure-Python** (никаких нативных зависимостей вроде PyGObject/GTK/Qt), чтобы он без проблем упаковывался в iOS/macOS бандлы BeeWare Python 3.14 и запускался на серверах.
- Версию в `pyproject.toml` вручную не бампать — это делает `.github/workflows/release.yml`.
