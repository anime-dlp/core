# Запуск anime-dlp CLI на Windows

Инструкция для запуска консольной версии `anime-dlp` на Windows через обычный Python.
> Для графического интерфейса (GTK4 + libadwaita) на Windows через MSYS2 смотрите документацию репозитория [`anime-dlp/anime-dlp-desktop`](https://github.com/anime-dlp/anime-dlp-desktop).

## 1. Установите Python 3.10+

Скачайте установщик с [python.org/downloads](https://www.python.org/downloads/) и **поставьте галочку "Add python.exe to PATH"**.

```powershell
python --version
```

## 2. Установите anime-dlp

Из готового релиза (Git):

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install "git+https://github.com/anime-dlp/core.git"
```

Или из исходников:

```powershell
git clone https://github.com/anime-dlp/core.git
cd core
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
pip install .
```

## 3. Запустите

```powershell
anime-dlp -d "$HOME\Videos\Anime"
```

## 4. (Опционально) Установите ffmpeg для HLS-серий

```powershell
winget install ffmpeg
```

## 5. (Опционально) Сборка автономного `.exe` через PyInstaller

```powershell
pip install pyinstaller
pyinstaller --onefile --name anime-dlp packaging/pyinstaller/pyinstaller_entry.py
```

## Хранение данных на Windows

- Загрузки по умолчанию: `~\Downloads`
- Данные и токен Kodik: `%APPDATA%\anime-dlp`
- Кэш: `%LOCALAPPDATA%\anime-dlp`
