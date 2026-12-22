"""Eigene Zwischenordner im Temp-Verzeichnis wieder wegräumen."""
import os
import shutil
import tempfile
import time
from pathlib import Path

# Nie „screenkaffee-video-*“: Das sind Aufnahmedaten zur Wiederherstellung.
PREFIXES = ("screenkaffee-extern-", "screenkaffee-web-")


def remove_folder(folder, attempts=20, pause=.25):
    """Löschen und bei gesperrten Dateien kurz warten (beendete Browser geben ihr Profil erst verzögert frei)."""
    for attempt in range(attempts):
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.exists(folder):
            return True
        if attempt + 1 < attempts:
            time.sleep(pause)
    return False


def remove_old_folders(max_age_hours=24, root=None, now=None):
    """Reste früherer Läufe löschen. Jüngere Ordner bleiben: Das Bild kann noch in einem anderen Programm offen sein."""
    limit = (time.time() if now is None else now) - max_age_hours * 3600
    removed = []
    try:
        folders = [path for path in Path(root or tempfile.gettempdir()).iterdir() if path.name.startswith(PREFIXES)]
    except OSError:
        return removed
    for folder in folders:
        try:
            if folder.is_symlink() or not folder.is_dir():
                continue
            newest = max([folder.stat().st_mtime] + [path.stat().st_mtime for path in folder.iterdir()])
        except OSError:
            continue
        if newest < limit and remove_folder(folder, attempts=1):
            removed.append(folder)
    return removed
