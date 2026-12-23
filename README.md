<div align="center">

# 🎬 anime-dlp (Core & CLI)

**Ядро и CLI-утилита для поиска, просмотра и скачивания аниме с плеера Kodik**

[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE.txt)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![Rich](https://img.shields.io/badge/UI-rich-cyan.svg)](https://github.com/Textualize/rich)

Общее чисто-Python ядро (`anime_dlp.core`) и терминальный интерфейс (`anime-dlp`)
для всей экосистемы **anime-dlp**.

</div>

---

## 🧩 Экосистема anime-dlp

| Репозиторий | Назначение |
|-------------|------------|
| **[anime-dlp/core](https://github.com/anime-dlp/core)** *(этот репозиторий)* | Общее Python-ядро (`anime_dlp.core`), обложки жанров и CLI (`anime-dlp`) |
| **[anime-dlp/anime-dlp-desktop](https://github.com/anime-dlp/anime-dlp-desktop)** | Desktop GUI на **GTK4 + libadwaita + libmpv** (Flatpak для Linux, `.dmg` для macOS, MSYS2 для Windows) |
| **[anime-dlp/anime-dlp-apple](https://github.com/anime-dlp/anime-dlp-apple)** | Нативный Apple GUI на **SwiftUI (Liquid Glass) + AVKit** для macOS, iOS и iPadOS (`.dmg` + `.ipa`) |
| **[anime-dlp/homebrew-tap](https://github.com/anime-dlp/homebrew-tap)** | Официальный Homebrew tap (`brew tap anime-dlp/tap`) |

---

## ✨ Возможности

- 🔎 **Поиск аниме** по названию (включая кириллицу) через [anime-parsers-ru](https://github.com/YaNesyTortiK/AnimeParsers)
- 🎙️ **Выбор озвучки / субтитров** с количеством доступных серий
- 📺 **Скачивание одной серии, всего сезона или фильма** в интерактивном режиме
- ⚡ **Многопоточная HTTP Range-загрузка** с докачкой с места обрыва (`.part` + `.part.json`) и фоновой предзагрузкой ссылки на следующую серию
- 🎞️ **Автоматический fallback на HLS** через `ffmpeg`, если Kodik не отдаёт прямую MP4-ссылку
- 📊 **Терминальный интерфейс** на базе [rich](https://github.com/Textualize/rich) (таблицы, карточки, прогресс-бары)
- 📝 **Логирование сессии** в `anime-dlp.log` через `--logging` (удобно для домашнего сервера)
- 🧱 **Стабильное публичное API ядра (`anime_dlp.core`)** — каталог, жанры, избранное, история просмотра, настройки/бэкап, кэш, пробинг потоков для плеера, 19 встроенных обложек жанров

---

## 🚀 Установка

### macOS (Homebrew)

Устанавливает `anime-dlp` вместе с `ffmpeg`:

```bash
brew tap anime-dlp/tap
brew install anime-dlp/tap/anime-dlp-cli
```

### Из готового Python-пакета (GitHub Releases)

На каждый релиз в [Releases](https://github.com/anime-dlp/core/releases) автоматически собираются `.whl` и `.tar.gz`:

```bash
pip install https://github.com/anime-dlp/core/releases/latest/download/anime_dlp-<VERSION>-py3-none-any.whl
# или напрямую по тегу из Git:
pip install "git+https://github.com/anime-dlp/core.git"
```

### Из исходников

Требования: **Python 3.10+** (и опционально `ffmpeg` в `PATH` для HLS-серий).

```bash
git clone https://github.com/anime-dlp/core.git
cd core

python3 -m venv .venv
source .venv/bin/activate      # Windows PowerShell: .venv\Scripts\activate

pip install -r requirements.txt
pip install -e .
```

> Подробная инструкция для Windows — в [docs/WINDOWS.md](docs/WINDOWS.md).

---

## 🕹 Использование CLI

```bash
anime-dlp                       # скачивание в ~/Downloads
anime-dlp -d ~/Videos/Anime     # указать свою папку загрузки
anime-dlp -d ~/Videos/Anime --logging
anime-dlp --about               # версия, ссылки, лицензия, библиотеки
anime-dlp --version
```

| Флаг | Описание |
|------|----------|
| `-d`, `--dir` | Директория для скачивания аниме (по умолчанию `~/Downloads`) |
| `--logging` | Дублировать весь вывод консоли в `anime-dlp.log` внутри папки загрузки |
| `-a`, `--about` | Показать информацию о программе и выйти |
| `-V`, `--version` | Показать установленную версию `anime-dlp` |
| `--gui` | Запустить GTK GUI, если в этом же окружении установлен пакет `anime-dlp-desktop` |

### Где хранятся данные и кэш

- **Данные** (`DATA_DIR`: `.kodik_token`, `favorites.json`, `settings.json`, `translations.json`):
  - Linux: `$XDG_DATA_HOME/anime-dlp` (обычно `~/.local/share/anime-dlp`)
  - macOS / iOS: `~/Library/Application Support/anime-dlp`
  - Windows: `%APPDATA%\anime-dlp`
- **Кэш** (`CACHE_DIR`: обложки, метаданные, `watched.json`):
  - Linux: `$XDG_CACHE_HOME/anime-dlp` (обычно `~/.cache/anime-dlp`)
  - macOS / iOS: `~/Library/Caches/anime-dlp`
  - Windows: `%LOCALAPPDATA%\anime-dlp`

---

## 💻 Совместная разработка ядра и GUI

Рекомендуемая структура каталогов на машине разработчика:

```text
anime-dlp-org/
├── core/                 # этот репозиторий
├── anime-dlp-desktop/    # GTK4 GUI (использует pip install -e ../core)
├── anime-dlp-apple/      # SwiftUI GUI (автоматически подхватывает ../core)
└── homebrew-tap/
```

При такой структуре любые изменения в `core/src/anime_dlp/` сразу видны:
- в **`anime-dlp-desktop`** — мгновенно через editable-установку (`./scripts/dev_setup.sh`);
- в **`anime-dlp-apple`** — автоматически при запуске `./scripts/prepare_python_runtime.sh` или `./scripts/open_xcode.sh`.

---

## 📦 Сборка и тестирование

```bash
# Юнит-тесты
python -m unittest discover -s tests -v

# Локальная сборка wheel + sdist в dist/
./scripts/build_package.sh
```

> Версия в `pyproject.toml` увеличивается автоматически в CI (`.github/workflows/release.yml` → `scripts/bump_version.py`) при пуше в `main`. Локальные скрипты версию не трогают.

---

## 📄 Лицензия

Проект распространяется под лицензией [MIT](LICENSE.txt).
