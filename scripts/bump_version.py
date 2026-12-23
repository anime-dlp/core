#!/usr/bin/env python3
"""Увеличивает patch-версию пакета anime-dlp в pyproject.toml на 1.

Вызывается автоматически из .github/workflows/release.yml при каждом пуше в main.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = ROOT / "pyproject.toml"
VERSION_RE = re.compile(r'^version = "(\d+)\.(\d+)\.(\d+)"$', re.MULTILINE)


def bump_pyproject() -> tuple[str, str]:
    text = PYPROJECT.read_text(encoding="utf-8")
    match = VERSION_RE.search(text)
    if not match:
        sys.exit(f'Не найдена строка version = "X.Y.Z" в {PYPROJECT}')

    major, minor, patch = (int(part) for part in match.groups())
    old_version = f"{major}.{minor}.{patch}"
    new_version = f"{major}.{minor}.{patch + 1}"

    text = text[: match.start()] + f'version = "{new_version}"' + text[match.end() :]
    PYPROJECT.write_text(text, encoding="utf-8")
    return old_version, new_version


def main() -> None:
    old_version, new_version = bump_pyproject()
    print(f"Версия: {old_version} -> {new_version}")


if __name__ == "__main__":
    main()
