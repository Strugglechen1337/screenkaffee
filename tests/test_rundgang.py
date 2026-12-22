"""Rundgang: jede Menüaktion und jeder Knopf in Hauptfenster und Editor wird einmal benutzt.

Gesucht werden Ausnahmen, technische Meldungen („SQLite objects created in a thread …“), Hänger, Fenster und Menüs, die nach
dem Schließen im Speicher bleiben, und im Editor Schritte, die sich nicht vollständig rückgängig machen lassen. Neue Menüpunkte sind automatisch dabei. Alles mit Außenwirkung
(Bildschirm, Drucker, Netz, Browser, Explorer, Autostart, fremde Programme) ist abgeklemmt.
"""
from collections import Counter
import gc
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
import webbrowser

from PIL import Image, ImageDraw
import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QContextMenuEvent, QDesktopServices, QFont, QShortcut
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtPrintSupport import QPrintDialog
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QAbstractButton, QApplication, QColorDialog, QDialog, QFileDialog, QFontDialog, QInputDialog, QMenu,
                               QMenuBar, QMessageBox, QPushButton, QToolBar, QToolButton)
from shiboken6 import isValid

from screenkaffee import app as app_module, autostart, capture, updater, webpage
from screenkaffee.editor import EditorWindow
from screenkaffee.workspace import Workspace

TECHNICAL = re.compile(r"SQLite|NoneType|Traceback|Errno|codec can|has no attribute|out of range|subscriptable|unexpected keyword"
                       r"|positional argument|cannot identify|already deleted|Internal C\+\+|KeyError|JSONDecode|Expecting value"
                       r"|[Uu]nsupported |wrong argument|expected |must be |not supported|invalid ")
SKIP = ("Beenden", "Aufs Handy senden")              # beendet den Testlauf bzw. öffnet einen Port im Heimnetz


def pump(milliseconds):
    """Statt QTest.qWait: Das hält in PySide 6.12 die Python-Sperre fest, Hintergrundaufgaben kämen nie zum Ende."""
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


def picture(width=240, height=150, color="#336699"):
    image = Image.new("RGB", (width, height), color)
    draw = ImageDraw.Draw(image)
    for y in range(10, height - 10, 18):
        draw.rectangle((10, y, width - 60 + y % 7, y + 6), fill="white")
    return image


def leaves(menu, path=""):
    menu.aboutToShow.emit()
    for action in list(menu.actions()):
        if action.menu():
            yield from leaves(action.menu(), path + action.text() + " > ")
        elif not action.isSeparator() and action.isEnabled():
            yield path + action.text(), action


def children(window, kind):
    """findChildren ohne Pythons Speicherbereinigung: Löscht die mitten in PySides Schleife einen Dialog, stürzt der Test ab."""
    gc.disable()
    try:
        return window.findChildren(kind)
    finally:
        gc.enable()


def top_menus(window, owners=()):
    """Vorab als Liste: „aboutToShow“ baut Untermenüs neu auf, eine Suche nebenher fände gelöschte."""
    return [menu for menu in children(window, QMenu) if menu.parent() is window or isinstance(menu.parent(), owners)]


def windows(owner):
    """Dialoge und Menüs, die am Fenster hängen, nach Art gezählt."""
    return Counter(type(child).__name__ for kind in (QDialog, QMenu) for child in children(owner, kind))


class Walk:
    """Löst Aktionen aus, beantwortet Dialoge und sammelt Auffälligkeiten."""
    def __init__(self, accept):
        self.accept, self.place, self.problems, self.used = accept, "", [], 0
        self.timer = QTimer()
        self.timer.timeout.connect(self.answer)
        self.timer.start(4)

    def report(self, text):
        self.problems.append(f"{self.place}: {text}")

    def failed(self, kind, value, tb):
        self.report("".join(traceback.format_exception(kind, value, tb)[-3:]).strip())

    def answer(self):
        popup, dialog = QApplication.activePopupWidget(), QApplication.activeModalWidget()
        if popup is not None:
            popup.close()
        elif isinstance(dialog, QMessageBox):
            if TECHNICAL.search(dialog.text()):
                self.report("unverständliche Meldung: " + dialog.text()[:200])
            role = QMessageBox.ButtonRole
            wanted = (role.YesRole, role.AcceptRole, role.ActionRole) if self.accept else (role.NoRole, role.RejectRole)
            buttons = dialog.buttons()
            next((b for b in buttons if dialog.buttonRole(b) in wanted), buttons[0]).click()
        elif dialog is not None:
            dialog.accept() if self.accept else dialog.reject()
            if dialog.isVisible():
                dialog.close()

    def leftovers(self, owner, before):
        """Melden, was die letzte Aktion am Fenster zurückgelassen hat; liefert den neuen Stand."""
        now = windows(owner)
        if now - before:
            self.report(f"bleibt nach dem Schließen im Speicher: {dict(now - before)} – run_modal() oder WA_DeleteOnClose fehlt")
        return now

    def settle(self, window=None, limit=25):
        end = time.monotonic() + limit
        pump(3)
        while (window is not None and window.tasks) or QApplication.activeModalWidget():
            if time.monotonic() > end:
                self.report("hängt")
                return
            pump(5)

    def use(self, thing):
        self.used += 1
        try:
            if isinstance(thing, QAbstractButton):
                thing.click()
            elif isinstance(thing, QShortcut):
                thing.activated.emit()
            else:
                thing.trigger()
        except Exception:
            self.failed(*sys.exc_info())


@pytest.fixture
def walk(request, monkeypatch, tmp_path, qt_app):
    accept = request.param
    walk = Walk(accept)
    monkeypatch.setattr(sys, "excepthook", walk.failed)
    monkeypatch.setenv("SCREENKAFFEE_DATA", str(tmp_path / "daten"))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    def refuse(what, error=RuntimeError):
        def stop(*args, **options):
            raise error("Testbetrieb: " + what)
        return stop

    def static(owner, name, answer):
        monkeypatch.setattr(owner, name, staticmethod(answer))

    # Außenwirkung abklemmen
    class NoProcess(subprocess.Popen):
        def __init__(self, *args, **options):
            raise FileNotFoundError("Testbetrieb: kein fremdes Programm")

        def __del__(self):
            pass
    monkeypatch.setattr(subprocess, "Popen", NoProcess)
    monkeypatch.setattr(webbrowser, "open", lambda *args, **options: True)
    monkeypatch.setattr(os, "startfile", lambda *args: None, raising=False)
    static(QDesktopServices, "openUrl", lambda url: True)
    monkeypatch.setattr(QPrintDialog, "exec", lambda self: 0)
    static(QMediaDevices, "audioInputs", lambda: [])
    static(QMediaDevices, "videoInputs", lambda: [])
    monkeypatch.setattr(autostart, "set_enabled", lambda *args, **options: None)
    monkeypatch.setattr(autostart, "refresh", lambda *args, **options: None)
    monkeypatch.setattr(updater, "latest_release", refuse("kein Netz", updater.UpdateError))
    monkeypatch.setattr(webpage, "capture_webpage", lambda *args, **options: picture(200, 500))
    monkeypatch.setattr(capture, "capture_region", lambda *args, **options: (picture(), {"backend": "Test"}))
    monkeypatch.setattr(capture, "scroll_capture", refuse("kein Bildschirm"))
    monkeypatch.setattr(app_module, "omarchy_capture", refuse("kein Bildschirm"))
    monkeypatch.setattr(app_module, "android_capture", refuse("kein Telefon"))
    monkeypatch.setattr(app_module.VideoRecorder, "start", refuse("keine Videoaufnahme"))
    monkeypatch.setattr(app_module.MainWindow, "apply_hotkeys", lambda self: {})
    if sys.platform == "win32":
        from screenkaffee import windows_capture
        for name in ("capture_monitors", "capture_window"):
            monkeypatch.setattr(windows_capture, name, refuse("kein Bildschirm"))
    else:
        from screenkaffee import linux_capture
        monkeypatch.setattr(linux_capture, "portal_screenshot", refuse("kein Bildschirm"))

    # Systemdialoge beantworten
    (tmp_path / "ordner").mkdir()
    picture().save(tmp_path / "bild.png")
    (tmp_path / "text.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nHallo\n", encoding="utf-8")
    saved = []

    def save_name(parent=None, caption="", folder="", filters="", *args, **options):
        saved.append(1)
        return (str(tmp_path / f"Datei {len(saved)} vom 22.12.2026"), filters.split(";;")[0]) if accept else ("", "")

    def open_name(parent=None, caption="", folder="", filters="", *args, **options):
        name = "text.srt" if "srt" in filters else "bild.png"           # auch dort, wo eine JSON-Datei erwartet wird
        return (str(tmp_path / name), "") if accept else ("", "")
    static(QFileDialog, "getSaveFileName", save_name)
    static(QFileDialog, "getOpenFileName", open_name)
    static(QFileDialog, "getOpenFileNames", lambda *args, **options: ([open_name(*args)[0]] if accept else [], ""))
    static(QFileDialog, "getExistingDirectory", lambda *args, **options: str(tmp_path / "ordner") if accept else "")
    static(QInputDialog, "getText", lambda *args, **options: ("Prüfung äß", accept))
    static(QInputDialog, "getMultiLineText", lambda *args, **options: ("Zeile 1\nZeile 2", accept))
    static(QInputDialog, "getItem", lambda parent, title, label, items, *args, **options: (list(items)[-1], accept))
    static(QInputDialog, "getInt", lambda *args, **options: (90, accept))
    static(QInputDialog, "getDouble", lambda *args, **options: (90.0, accept))
    static(QColorDialog, "getColor", lambda *args, **options: QColor("#12ab34") if accept else QColor())
    static(QFontDialog, "getFont", lambda *args, **options: (False, QFont()))
    yield walk
    walk.timer.stop()


def close_others(keep):
    for widget in list(QApplication.topLevelWidgets()):
        if widget not in keep and widget.isVisible() and not isinstance(widget, QMenu):
            widget.discard_changes = True
            widget.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.parametrize("walk, selection", [(True, "alles"), (True, "bild"), (False, "bild"), (True, "nichts")], indirect=["walk"],
                         ids=["ja-alles", "ja-bild", "nein-bild", "ja-nichts"])
def test_every_action_of_the_main_window(walk, selection, tmp_path):
    workspace = Workspace(tmp_path / "daten")
    for number, color in enumerate(("#336699", "#993366", "#669933")):
        image = picture(color=color).convert("RGBA" if number else "RGB")
        if number:
            image.paste((0, 0, 0, 0), (0, 0, 40, 40))             # durchsichtige Ecke wie bei runden Fenstern
        workspace.add(image, f"Bild {number}: a/b?", {"backend": "Test"})
    film = tmp_path / "film.mp4"
    film.write_bytes(b"kein Film")
    workspace.add_file(film, kind="video", title="Film", metadata={}, thumbnail=picture(160, 90))
    window = app_module.MainWindow(workspace)
    window.show()
    window.tray.showMessage = lambda *args, **options: None
    window.quit_app = lambda: False
    window.launch_restart = lambda: None
    walk.settle(window)

    def everything():
        for menu in top_menus(window, (QToolButton, QPushButton, QMenuBar)):
            yield from leaves(menu)
        for button in children(window, QAbstractButton):
            instant = isinstance(button, QToolButton) and button.menu() and button.popupMode() == QToolButton.ToolButtonPopupMode.InstantPopup
            if button.isVisible() and button.isEnabled() and not instant:
                yield "Knopf " + (button.text() or button.toolTip() or button.objectName()), button
        for action in window.actions():
            yield "Fenster > " + action.text(), action

    names = list(dict.fromkeys(name for name, _ in everything()))
    present = windows(window)
    for name in names:
        if any(text in name for text in SKIP):
            continue
        window.refresh()
        window.list.clearSelection()
        for index in range(window.list.count()):
            row = window.workspace.get(window.list.item(index).data(Qt.ItemDataRole.UserRole))
            if selection == "alles" or selection == "bild" and row["kind"] == "image" and not window.list.selectedItems():
                window.list.item(index).setSelected(True)
                window.list.setCurrentRow(index, window.list.selectionModel().SelectionFlag.NoUpdate)
        walk.place = name
        thing = next((thing for found, thing in everything() if found == name), None)
        if thing is None:
            continue
        walk.use(thing)
        walk.settle(window)
        if window.live_draw is not None:
            window.live_draw.stop()
        if window.step_session is not None:
            window.step_session.cancel()
        if window.timelapse is not None:
            window.stop_timelapse()
            walk.settle(window)
        if window.capture_pending:
            window.cancel_capture()
        close_others({window})
        window.show()
        walk.settle(window)
        present = walk.leftovers(window, present)
        if len(window.workspace.rows(kind="image")) < 3:
            for _ in range(3):
                window.workspace.add(picture(), "Nachschub", {"backend": "Test"})
    assert not walk.problems, "\n\n".join(walk.problems)
    assert walk.used > 80                            # sonst findet der Rundgang die Menüs nicht mehr


def rounded(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), 3)
    if isinstance(value, dict):
        return {key: rounded(entry) for key, entry in value.items()}
    return [rounded(entry) for entry in value] if isinstance(value, (list, tuple)) else value


def state(view):
    return json.dumps(rounded(view.project()), sort_keys=True), hashlib.md5(view.render_image().tobytes()).hexdigest()


@pytest.mark.parametrize("walk", [True, False], indirect=True, ids=["ja", "nein"])
def test_every_action_of_the_editor(walk):
    mouse, none = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    editors = []

    def fresh():
        editor = EditorWindow(picture(320, 200), "Bild: a/b?")
        editor.show()
        view = editor.view
        for number, tool in enumerate(("rectangle", "arrow", "text", "blur", "magnifier", "step")):
            view.set_tool(tool)
            start = view.mapFromScene(QPointF(20 + number % 3 * 95, 20 + number // 3 * 90))
            end = view.mapFromScene(QPointF(85 + number % 3 * 95, 75 + number // 3 * 90))
            QTest.mousePress(view.viewport(), mouse, none, start)
            QTest.mouseMove(view.viewport(), end)
            QTest.mouseRelease(view.viewport(), mouse, none, end)
            walk.settle()
        view.set_tool("select")
        assert walk.accept is False or len(view.annotations()) == 6
        editors[:] = [editor]
        return editor

    def everything(editor):
        view, shown, execute = editor.view, [], QMenu.exec
        QMenu.exec = lambda menu, *args: shown.append(menu)
        try:
            at = view.mapFromScene(view.annotations()[0].sceneBoundingRect().center())
            view.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Mouse, at, view.viewport().mapToGlobal(at)))
        finally:
            QMenu.exec = execute
        for menu in shown:
            yield from leaves(menu, "Kontextmenü > ")
        for menu in top_menus(editor):
            yield from leaves(menu, menu.title() + " > ")
        for bar in children(editor, QToolBar):
            for action in bar.actions():
                if action.text() and action.isEnabled() and not action.isSeparator():
                    yield "Leiste > " + action.text(), action
        for button in children(editor, QAbstractButton):
            if button.isVisible() and button.isEnabled() and not (isinstance(button, QToolButton) and (button.defaultAction() or button.menu())):
                yield "Knopf " + (button.text() or button.toolTip() or button.accessibleName()), button
        for shortcut in children(editor, QShortcut):
            yield "Taste " + shortcut.key().toString(), shortcut

    editor = fresh()
    names = list(dict.fromkeys(name for name, _ in everything(editor)))
    walk.settle()
    present = windows(editor)
    for name in names:
        if not isValid(editor) or not editor.isVisible():
            editor = fresh()
        view = editor.view
        view.set_tool("select")
        for item in view.annotations():
            item.setSelected(True)
        walk.place = name
        thing = next((thing for found, thing in everything(editor) if found == name), None)
        if thing is None:
            continue
        index, before = view.undo.index(), state(view)
        walk.use(thing)
        walk.settle()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        if not isValid(editor) or not editor.isVisible():             # „Kopieren & Schließen“
            continue
        count, after = view.undo.index(), state(view)
        if name in ("Leiste > Rückgängig", "Leiste > Wiederholen"):
            view.undo.setIndex(index)
        elif count == index and after != before:
            walk.report("Änderung ohne Rückgängig")
        elif count > index:
            view.undo.setIndex(index)
            if state(view) != before:
                walk.report("Rückgängig stellt den alten Stand nicht vollständig her")
            view.undo.setIndex(count)
            if state(view) != after:
                walk.report("Wiederholen ergibt einen anderen Stand")
            view.undo.setIndex(index)
        close_others({editor})
        walk.settle()
        present = walk.leftovers(editor, present)
    assert not walk.problems, "\n\n".join(walk.problems)
    assert walk.used > 80
    close_others(set())
