"""Dialoge und Kontextmenüs anzeigen und danach wieder freigeben."""
from shiboken6 import isValid


def run_modal(window, *args):
    """Wie `window.exec(*args)`, gibt das Fenster danach aber frei.

    Ein geschlossener Dialog mit Elternfenster bliebe sonst bis zum Beenden im Speicher, samt Bildern und Rückrufen.
    Qt löscht erst, wenn die aufrufende Funktion fertig ist: Felder des Dialogs lassen sich danach in ihr also noch lesen."""
    try:
        return window.exec(*args)
    finally:
        if isValid(window):
            window.deleteLater()
