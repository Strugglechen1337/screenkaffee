"""Hintergrundarbeit: Eine Funktion läuft in einem eigenen Thread, ihr Ergebnis kommt im Fenster-Thread an."""
from PySide6.QtCore import Qt, QThread, Signal, Slot


class Job(QThread):
    """Führt `operation` im Hintergrund aus und meldet `result(Ergebnis)` oder `failure(Fehlertext)`.

    Das Objekt gehört dem Fenster-Thread und wird auch dort gelöscht (`finished` → `deleteLater`). Nie ein Hilfsobjekt in den
    Hintergrund-Thread verschieben (`moveToThread`) und dort löschen lassen: Qt hält beim Löschen eine Sperre und wartet auf
    Python, während der Fenster-Thread Python festhält und beim Anlegen eines Fensters auf dieselbe Sperre wartet. Dann
    warten beide für immer und die App steht.
    """
    result = Signal(object)
    failure = Signal(str)

    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation = operation

    def run(self):
        try:
            self.result.emit(self.operation())
        except Exception as exc:
            self.failure.emit(str(exc))


class Task(Job):
    """Aufgabe des Hauptfensters: steht in `window.tasks`, bis sie fertig ist, und ruft `done(Ergebnis)` oder `window.fail`."""

    def __init__(self, operation, done, window):
        super().__init__(operation, window)
        self.window, self.done = window, done
        self.result.connect(self.deliver, Qt.ConnectionType.QueuedConnection)
        self.failure.connect(self.report, Qt.ConnectionType.QueuedConnection)
        self.finished.connect(self.remove, Qt.ConnectionType.QueuedConnection)
        window.tasks.append(self)

    @Slot(object)
    def deliver(self, result):
        self.done(result)

    @Slot(str)
    def report(self, message):
        self.window.fail(message)

    @Slot()
    def remove(self):
        self.window.tasks.remove(self)
        self.deleteLater()


def prepare_for_threads(thing):
    """Für Objekte, an die Qt eigene Threads anschließt (der Ton eines Videos); gibt `thing` zurück.

    Löst sich ein solcher Thread, fragt PySide unter derselben Sperre wie bei `Job` in Python nach, ob `disconnectNotify`
    überschrieben ist, und die App kann genauso stehen bleiben. Gefragt wird je Objekt nur beim ersten Mal: Einmal verbinden
    und trennen erledigt das gleich hier.
    """
    thing.objectNameChanged.connect(thing.deleteLater)
    thing.objectNameChanged.disconnect(thing.deleteLater)
    return thing
