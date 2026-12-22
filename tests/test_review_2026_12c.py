"""Drittes Review vom 22.12.2026: Aufräumen, Auswahl, Zeichnung und Magnet im Editor, Bilder verbinden, Meldungen."""
import gc
import json
import logging
import os
from pathlib import Path
import random
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import wave
import weakref

import numpy as np
from PIL import Image, ImageDraw
import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt, QThread, QTimer
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QLineEdit, QMessageBox, QStyleOptionGraphicsItem
from shiboken6 import isValid

from screenkaffee import app as app_module, i18n, stitch, tempfolders, updater
from screenkaffee.editor import EditorView, EditorWindow
from screenkaffee.editor_items import Annotation, DataCommand, qimage_to_pil
from screenkaffee.modal import run_modal
from screenkaffee.workspace import ThumbnailCache, Workspace, display_time
from tests.test_rundgang import picture, pump, rounded, state

LEFT, NONE, CTRL = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ControlModifier


@pytest.fixture(autouse=True)
def exceptions(monkeypatch):
    """Ausnahmen in Qt-Rückrufen landen sonst nur auf der Konsole, der Test bliebe grün."""
    found = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, value, tb: found.append(f"{kind.__name__}: {value}"))
    yield found
    assert not found


@pytest.fixture
def make_view(qt_app):
    views = []

    def make(*items, size=(800, 600)):
        view = EditorView(Image.new("RGB", size, "white"))
        view.resize(900, 700)
        view.show()
        view.resetTransform()
        views.append(view)
        base = {"color": "#ff0000", "width": 4, "text": "1", "text_width": 46, "text_height": 46}
        return view, [view.add_annotation({**base, **item}) for item in items]
    yield make
    for view in views:
        view.undo.clear()
        view.hide()
        view.deleteLater()


@pytest.fixture
def window(qt_app, tmp_path, monkeypatch):
    from tests.test_pin_setup_crash import window_for
    window = window_for(tmp_path / "daten", monkeypatch)
    window.failures = []
    monkeypatch.setattr(window, "fail", window.failures.append)
    monkeypatch.setattr(window.tray, "showMessage", lambda *args: window.failures.append(args[1]))
    yield window
    window.pending_update = None
    window.update_timer.stop()
    window.hide()


def rect(*points, **more):
    return {"kind": "rectangle", "points": list(points), **more}


def drag(view, item, dx, dy, modifiers=NONE):
    start = view.mapFromScene(item.mapToScene(item.body_rect().center()))
    QTest.mousePress(view.viewport(), LEFT, modifiers, start)
    QTest.mouseMove(view.viewport(), start + QPoint(dx // 2, dy // 2))
    QTest.mouseMove(view.viewport(), start + QPoint(dx, dy))
    QTest.mouseRelease(view.viewport(), LEFT, modifiers, start + QPoint(dx, dy))


def painted(item, offset=500, size=(1900, 1700)):
    """Deckung der Markierung auf einer großen leeren Fläche, ohne Beschnitt durch die Ansicht."""
    canvas = QImage(*size, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
    painter.translate(offset, offset)
    item.paint(painter, QStyleOptionGraphicsItem(), None)
    painter.end()
    return np.asarray(qimage_to_pil(canvas, keep_alpha=True).getchannel("A")).astype(int)


# --- Zeichnen ------------------------------------------------------------------------------------------------------

def test_scaled_pixelation_can_still_be_drawn(make_view):
    view, (item,) = make_view({"kind": "pixelate", "points": [100, 100, 300, 200], "width": 5})
    view.source.paste(picture(200, 100), (100, 100))
    item.setSelected(True)
    view.scale_selection(1.1)                        # Breite 5,5: als Kommazahl lehnte Pillow das ab, die App stürzte ab
    pump(20)
    assert not item.paint_failed
    assert view.render_image().crop((110, 110, 290, 190)).tobytes() != view.source.crop((110, 110, 290, 190)).tobytes()


@pytest.mark.parametrize("kind", ["redact", "blur", "pixelate", "rectangle"])
def test_failing_drawing_is_caught_and_keeps_hidden_areas_covered(make_view, monkeypatch, caplog, kind):
    view, (item,) = make_view({"kind": kind, "points": [100, 100, 300, 200]})
    monkeypatch.setattr(Annotation, "draw", lambda *args: 1 / 0)
    with caplog.at_level(logging.ERROR):
        for _ in range(3):
            image = view.render_image()
    assert image.getpixel((200, 150))[:3] == ((255, 255, 255) if kind == "rectangle" else (17, 17, 17))
    assert sum("kann nicht gezeichnet werden" in record.getMessage() for record in caplog.records) == 1       # nicht bei jedem Neuzeichnen


SHAPES = ([(f"{kind} {width}", {"kind": kind, "width": width}) for kind in ("rectangle", "ellipse", "line", "bracket", "arrow", "magnifier")
           for width in (4, 40)]
          + [(f"Pfeil {style}", {"kind": "arrow", "arrow_style": style, "width": 24, "points": [300, 250, 312, 256]}) for style in ("open", "double")]
          + [(f"{kind} Biegung {curve}", {"kind": kind, "curve": curve}) for kind in ("line", "arrow") for curve in (150, -300)]
          + [(f"{kind} Schatten {offset}", {"kind": kind, "shadow_radius": 10, "shadow_offset": offset}) for kind in ("rectangle", "arrow", "step", "text")
             for offset in (0, -40)]
          + [("Freihand", {"kind": "freehand", "width": 40, "path": [[300, 250], [400, 330], [500, 260]]}),
             ("Nummer mit dickem Rand", {"kind": "step", "width": 20}),
             ("Sprechblase", {"kind": "speech", "text": "Grüße", "text_width": 200, "text_height": 80, "font_size": 60, "tail": [250, 420]})])


@pytest.mark.parametrize("data", [data for _, data in SHAPES], ids=[name for name, _ in SHAPES])
def test_bounds_cover_everything_that_is_painted(make_view, data):
    """Sonst bleiben beim Verschieben Reste stehen oder die Form wird am Rand abgeschnitten."""
    view, (item,) = make_view({"points": [300, 250, 500, 330], **data})
    for selected in (False, True):
        item.setSelected(selected)
        rows, columns = np.where(painted(item) > 8)
        bounds = item.boundingRect()
        assert columns.min() - 500 >= bounds.left() - .5 and columns.max() - 499 <= bounds.right() + .5
        assert rows.min() - 500 >= bounds.top() - .5 and rows.max() - 499 <= bounds.bottom() + .5


def test_line_between_numbers_lies_within_the_bounds(make_view):
    view, (first, second) = make_view({"kind": "step", "points": [100, 100, 146, 146]},
                                      {"kind": "step", "points": [600, 450, 646, 496], "connect": True, "number": 2, "width": 12, "text": "2"})
    rows, columns = np.where(painted(second) > 8)
    bounds = second.boundingRect()
    assert columns.min() - 500 < 200                 # die Verbindung zur ersten Nummer ist wirklich gemalt
    assert columns.min() - 500 >= bounds.left() - .5 and rows.min() - 500 >= bounds.top() - .5
    assert columns.max() - 499 <= bounds.right() + .5 and rows.max() - 499 <= bounds.bottom() + .5


def test_selection_frame_casts_no_shadow(make_view):
    view, (item,) = make_view(rect(300, 250, 500, 330, shadow_radius=4, shadow_offset=60))
    plain = painted(item)
    item.setSelected(True)
    difference = np.abs(painted(item) - plain) > 8
    frame = item.body_rect().adjusted(-18, -18, 18, 18).translated(500, 500).toAlignedRect()
    assert difference.any()                          # der Rahmen selbst
    difference[frame.top():frame.bottom() + 1, frame.left():frame.right() + 1] = False
    assert not difference.any()


# --- Verschieben, Magnet, Nummern ----------------------------------------------------------------------------------

def test_control_drag_leaves_the_original_exactly_in_place(make_view):
    view, (item, _) = make_view(rect(100, 100, 200, 160), rect(104, 300, 204, 360))
    drag(view, item, 200, 57, CTRL)
    assert (item.pos(), len(view.annotations())) == (QPointF(0, 0), 3)       # der Magnet zog es 4 px zur Seite
    view.undo.undo()
    assert (item.pos(), len(view.annotations())) == (QPointF(0, 0), 2)


def test_magnet_moves_a_dragged_group_as_one(make_view):
    view, (a, b, target, fixed) = make_view(rect(100, 100, 200, 160), rect(103, 300, 203, 360), rect(450, 104, 550, 164),
                                            rect(600, 400, 700, 460, locked=True))
    for item in (a, b, fixed):
        item.setSelected(True)
    drag(view, a, 247, 31)
    assert a.pos() == b.pos() == QPointF(250, 34)    # rastet an „target“ ein, der Abstand untereinander bleibt
    assert target.pos() == fixed.pos() == QPointF(0, 0)
    view.undo.undo()
    assert a.pos() == b.pos() == QPointF(0, 0)


def test_magnet_still_snaps_a_single_item(make_view):
    view, (item, _) = make_view(rect(100, 100, 200, 160), rect(450, 104, 550, 164))
    drag(view, item, 247, 31)
    assert item.pos() == QPointF(250, 34)
    view.magnet = False
    drag(view, item, 5, 2)
    assert item.pos() == QPointF(255, 36)


def test_changing_a_number_keeps_its_place(make_view, monkeypatch):
    monkeypatch.setattr(QInputDialog, "getMultiLineText", staticmethod(lambda *args, **options: ("neu", True)))
    view, (item,) = make_view({"kind": "step", "points": [100, 100, 146, 146]})
    view.magnet = False
    before = item.serialize()
    view.undo.push(DataCommand(item, before, {**before, "rotation": 90}))
    drag(view, item, 150, 90)
    QTest.mouseDClick(view.viewport(), LEFT, NONE, view.mapFromScene(item.mapToScene(item.body_rect().center())))
    assert (item.data["text"], item.pos(), item.rotation()) == ("neu", QPointF(150, 90), 90)
    view.undo.undo()
    assert (item.data["text"], item.pos(), item.rotation()) == ("1", QPointF(150, 90), 90)


def test_picker_works_on_the_outermost_edge(make_view):
    view, _ = make_view(size=(400, 300))
    colors = []
    view.colorPicked.connect(colors.append)
    for x, y in ((400, 100), (100, 300), (400, 300), (0, 0)):
        view.set_tool("picker")
        QTest.mouseClick(view.viewport(), LEFT, NONE, view.mapFromScene(QPointF(x, y)))
    assert colors and set(colors) == {"#FFFFFF"}


def test_pasting_from_an_unavailable_clipboard_does_nothing(make_view, monkeypatch):
    view, _ = make_view()
    monkeypatch.setattr(QApplication, "clipboard", staticmethod(lambda: SimpleNamespace(mimeData=lambda: None)))
    view.paste_annotations()
    assert view.annotations() == [] and not view.undo.canUndo()


@pytest.mark.parametrize("seed", range(6))
def test_random_editing_can_be_undone_and_redone_exactly(make_view, monkeypatch, seed):
    monkeypatch.setattr(QInputDialog, "getMultiLineText", staticmethod(lambda *args, **options: ("Text äöü", True)))
    chance = random.Random(seed)
    view, _ = make_view(size=(640, 400))
    view.source.paste(picture(400, 300), (60, 40))
    history = [state(view)]

    def place():
        return view.mapFromScene(QPointF(chance.uniform(5, 635), chance.uniform(5, 395)))

    def draw():
        view.set_tool(chance.choice(("rectangle", "ellipse", "arrow", "line", "blur", "pixelate", "redact", "magnifier", "freehand", "text", "step", "speech")))
        start, end = place(), place()
        QTest.mousePress(view.viewport(), LEFT, NONE, start)
        QTest.mouseMove(view.viewport(), end)
        QTest.mouseRelease(view.viewport(), LEFT, NONE, end)

    def change():
        item = chance.choice(view.annotations())
        before = item.serialize()
        view.undo.push(DataCommand(item, before, {**before, "width": chance.choice((1, 12, 30)), "curve": chance.choice((0, 120)), "rotation": chance.choice((0, 30, 90)),
                                                  "shadow_radius": chance.choice((0, 12)), "opacity": chance.choice((1, .5)), "connect": chance.random() < .5}))

    actions = [draw, draw, change, lambda: drag(view, chance.choice(view.annotations()), chance.randrange(-90, 90), chance.randrange(-90, 90), chance.choice((NONE, NONE, CTRL))),
               lambda: view.scale_selection(chance.choice((.8, 1.1, 1.25))), lambda: view.align_selected(chance.choice(("left", "vcenter"))),
               lambda: view.nudge_selected(3, -2), lambda: view.reorder_selected(chance.choice(list(view.ORDER_KEYS))), view.toggle_lock,
               lambda: (view.copy_annotations(), view.paste_annotations()), view.delete_selected]
    for number in range(16):
        action = draw if number < 2 or not view.annotations() else chance.choice(actions)
        view.set_tool("select")
        view.scene().clearSelection()
        for item in chance.sample(view.annotations(), min(2, len(view.annotations()))):
            item.setSelected(True)
        index = view.undo.index()
        action()
        view.set_tool("select")
        del history[index + 1:]
        while len(history) < view.undo.index():
            history.append(None)                     # Zwischenstand eines Vorgangs aus mehreren Schritten
        if view.undo.index() > index:
            history.append(state(view))
        assert state(view) == history[view.undo.index()], number
    assert not any(item.paint_failed for item in view.annotations())
    for index in [*range(view.undo.count() - 1, -1, -1), *range(1, view.undo.count() + 1)]:
        view.undo.setIndex(index)
        assert history[index] is None or state(view) == history[index], index
    copy = EditorView(view.source)
    copy.load_project(json.loads(json.dumps(view.project())))
    assert rounded(copy.project()) == rounded(view.project())
    copy.deleteLater()


def test_closing_the_editor_with_its_live_preview(qt_app):
    editor = EditorWindow(picture(), "Bild")
    editor.show()
    editor.preview_output()
    pump(20)
    editor.close()
    editor.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)       # Ausnahmen meldet die Fixture oben


# --- Hauptfenster: Auswahl und Vorschau ----------------------------------------------------------------------------

def fill(window, count=5):
    idents = [window.workspace.add(picture(color=f"#3366{number:02x}"), f"Bild {number}", {"backend": "Test"}) for number in range(count)]
    window.refresh()
    return idents


def select(window, rows):
    window.list.clearSelection()
    for row in rows:
        window.list.item(row).setSelected(True)


def test_refresh_keeps_the_selection_and_loads_the_preview_once(qt_app, tmp_path, monkeypatch):
    from tests.test_pin_setup_crash import window_for
    loads, original = [], app_module.MainWindow.show_preview
    monkeypatch.setattr(app_module.MainWindow, "show_preview", lambda self: (loads.append(1), original(self))[1])
    window = window_for(tmp_path, monkeypatch)
    fill(window, 7)
    select(window, (0, 1, 3, 6))
    before = window.selected_ids()
    loads.clear()
    window.refresh()
    assert sorted(window.selected_ids()) == sorted(before) and len(before) == 4
    assert [row for row in range(7) if window.list.item(row).isSelected()] == [0, 1, 3, 6]
    assert len(loads) == 1                           # vorher einmal je markierter Aufnahme


def test_removing_several_captures_leaves_no_stale_preview(window, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *args: QMessageBox.StandardButton.Yes))
    fill(window)
    select(window, (0, 2, 3))
    window.toggle_inspector_panel()
    assert "Bild" in window.detail.text() and not window.preview.pixmap().isNull()
    window.remove_selected()
    assert len(window.workspace.rows()) == 2 and window.failures == []
    assert "beginnt hier" in window.preview.text() and "aufnehmen" in window.detail.text()
    select(window, (1,))
    assert "Bild" in window.detail.text()
    window.list.clearSelection()
    assert "beginnt hier" in window.preview.text()


def test_unsuitable_selection_is_reported_instead_of_raising(window, tmp_path):
    first, second = fill(window, 2)
    film = tmp_path / "film.mp4"
    film.write_bytes(b"kein Film")
    window.workspace.add_file(film, kind="video", title="Film", metadata={}, thumbnail=picture(160, 90))
    window.refresh()
    window.list.selectAll()
    window.stitch_selected()
    assert len(window.failures) == 1 and "Bildaufnahme" in window.failures[0]
    window.workspace.path(first).write_bytes(b"beschaedigt")
    select(window, [row for row in range(3) if window.list.item(row).data(Qt.ItemDataRole.UserRole) == first])
    window.quick_view_selected()
    assert len(window.failures) == 2 and "kein lesbares Bild" in window.failures[1]


# --- Aufräumen -----------------------------------------------------------------------------------------------------

def test_cleanup_finds_and_removes_duplicates_from_the_menu(window, monkeypatch):
    """Lief nie: Der Hintergrund-Thread griff auf die Datenbank des Fensters zu."""
    notes = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *args: QMessageBox.StandardButton.Yes))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *args: notes.append(args[2])))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *args: notes.append(args[2])))
    workspace = window.workspace
    for number in range(6):
        workspace.add(picture(color="#336699"), f"Doppelt {number}", {})
    other = workspace.add(picture(300, 90, "#884422").transpose(Image.Transpose.ROTATE_90), "Anders", {})
    window.refresh()
    seen, remove = [], workspace.remove

    def work():
        dialog = QApplication.activeModalWidget()
        if dialog is None or seen:
            return
        seen.append(dialog.windowTitle())
        ids = dialog.checked()
        assert len(ids) == 5 and other not in ids
        monkeypatch.setattr(workspace, "remove", lambda ident: (_ for _ in ()).throw(PermissionError("gesperrt")) if ident == ids[0] else remove(ident))
        dialog.remove_checked()
        assert dialog.checked() == ids[:1] and "1 Aufnahme(n)" in notes[0] and "gesperrt" in notes[0]
        monkeypatch.setattr(workspace, "remove", remove)
        dialog.remove_checked()
        monkeypatch.setattr(workspace, "empty_trash", lambda: (_ for _ in ()).throw(PermissionError("noch offen")))
        dialog.empty_trash()
        assert notes[1] == "noch offen" and dialog.isVisible()
        dialog.accept()
    timer = QTimer()
    timer.timeout.connect(work)
    timer.start(10)
    window.cleanup_library()
    end = time.monotonic() + 20
    while (window.tasks or not seen) and not window.failures and time.monotonic() < end:
        pump(10)
    assert window.failures == [] and seen == ["Aufräumen"]
    assert len(workspace.rows()) == 2 and window.list.count() == 2


def test_thumbnail_is_complete_even_if_another_thread_writes_it(tmp_path, monkeypatch):
    workspace = Workspace(tmp_path)
    source = workspace.path(workspace.add(picture(800, 600), "Bild", {}))
    cache = ThumbnailCache(tmp_path)
    expected = cache.reduced(source)
    monkeypatch.setattr(ThumbnailCache, "get", lambda self, path: (_ for _ in ()).throw(PermissionError("wird gerade geschrieben")))
    assert cache.load(source).tobytes() == expected.tobytes()
    monkeypatch.undo()
    assert Image.open(cache.get(source)).tobytes() == expected.tobytes() == cache.load(source).tobytes()
    assert [path.suffix for path in (tmp_path / "thumbnails").iterdir()] == [".png"]
    workspace.close()


# --- Bilder verbinden ----------------------------------------------------------------------------------------------

def reference_overlap(top, bottom, min_overlap=32, max_error=8.0):
    """Bisherige, langsame Fassung: Die schnelle muss gleich entscheiden."""
    a, b = (np.asarray(image.convert("RGB"), dtype=np.float32) for image in (top, bottom))
    maximum = min(top.height, bottom.height) - 1
    left, right = top.width // 10, top.width - top.width // 10
    stride = max(1, (right - left) // 160)
    a, b = a[:, left:right:stride], b[:, left:right:stride]
    candidates = []
    for rows in range(min_overlap, maximum + 1):
        segment = a[-rows:]
        if float(np.std(segment, axis=0).mean()) >= 3:
            candidates.append((float(np.mean(np.abs(segment - b[:rows]))), rows))
    if not candidates:
        return "keine"
    candidates.sort()
    error, rows = candidates[0]
    if error > max_error:
        return "unzuverlässig"
    alternatives = [other for other, count in candidates[1:] if abs(count - rows) > 4]
    return "mehrdeutig" if alternatives and min(alternatives) <= error + 1 else rows


def scroll_page(kind, chance, width=260, height=700):
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    if kind == "Text":
        for y in range(8, height, 14):
            for x in range(20, width - 30, 9):
                if chance.random() < .7:
                    draw.rectangle((x, y, x + 6, y + chance.randrange(3, 9)), fill=(chance.randrange(120),) * 3)
    elif kind == "Muster":
        for y in range(0, height, 20):
            draw.rectangle((0, y, width, y + 9), fill="#204060")
    return image


@pytest.mark.parametrize("kind", ["Text", "Muster", "leer"])
def test_fast_overlap_search_decides_like_the_exact_one(kind):
    chance, results = random.Random(7), set()
    for shift, noise in ((90, 0), (170, 3), (300, 0), (330, 25)):
        page = scroll_page(kind, chance)
        top, bottom = page.crop((0, 0, 260, 360)), page.crop((0, shift, 260, shift + 360))
        if noise:
            pixels = np.asarray(bottom, dtype=int) + np.random.default_rng(shift).integers(-noise, noise + 1, (360, 260, 3))
            bottom = Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8))
        expected = reference_overlap(top, bottom)
        try:
            found = stitch.overlap_rows(top, bottom)
        except ValueError as exc:
            found = next(word for word, text in (("keine", "Keine eindeutige"), ("unzuverlässig", "nicht zuverlässig"), ("mehrdeutig", "Mehrdeutige")) if text in str(exc))
        assert found == expected
        results.add(found)
    assert results & ({270, 190, 60} if kind == "Text" else {"mehrdeutig"} if kind == "Muster" else {"keine"})


# --- Tastatur, Beenden, Temp-Ordner, Start -------------------------------------------------------------------------

def test_print_key_needs_no_permanent_timer(qt_app):
    from screenkaffee.hotkeys import WindowsHotkeys
    calls = []
    keys = WindowsHotkeys({"region": lambda: calls.append(1)})
    keys.print_action = "region"
    assert not keys.timer.isActive()
    keys.print_event(0x100)
    keys.print_event(0x100)                          # Tastenwiederholung
    assert calls == [] and keys.timer.isActive()     # erst nach dem Tastatur-Hook aufnehmen
    pump(20)
    assert calls == [1] and not keys.timer.isActive()
    keys.close()


@pytest.mark.parametrize("cause, starts_again", [("quit", False), ("update", True), ("language", True)])
def test_quitting_installs_the_update_without_starting_again(window, monkeypatch, tmp_path, cause, starts_again):
    root, started = tmp_path / "app", []
    (root / "_update").mkdir(parents=True)
    (root / "_update" / "release.json").write_text(json.dumps({"tag": "v99.0.0"}), encoding="utf-8")
    monkeypatch.setattr(updater, "application_root", lambda: root)
    monkeypatch.setattr(updater, "launch_helper", lambda command: None)
    monkeypatch.setattr(updater.subprocess, "Popen", lambda command, **options: started.append(command))
    window.pending_update = (tmp_path / "neu", "windows-x64", "v99.0.0")
    window.update_restart, window.restart_requested = cause == "update", cause == "language"
    assert window.launch_pending_update()
    updater.relaunch(root, "windows-x64")
    assert bool(started) is starts_again


def test_next_start_after_a_silent_update_is_as_quiet_as_requested(window, monkeypatch):
    shown = []
    monkeypatch.setattr(window, "show_update_result", shown.append)
    monkeypatch.setattr(window, "check_updates", lambda **options: None)
    monkeypatch.setattr(updater, "finish_previous", lambda **options: {"tag": "v99.0.0", "relaunch": False})
    window.startup_update()                          # Start mit Windows, unsichtbar im Infobereich
    assert shown == [] and "aktualisiert" in window.failures[0]
    window.show()
    window.startup_update()
    assert len(shown) == 1


def test_only_old_own_temp_folders_are_removed(tmp_path):
    now = time.time()
    for name, age in (("screenkaffee-extern-alt", 30), ("screenkaffee-web-alt", 30), ("screenkaffee-extern-neu", 1), ("screenkaffee-video-alt", 900), ("fremd", 900)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "bild.png").write_bytes(b"x")
        for path in (tmp_path / name / "bild.png", tmp_path / name):
            os.utime(path, (now - age * 3600,) * 2)
    (tmp_path / "screenkaffee-extern-datei").write_text("keine Ordner anfassen")
    assert len(tempfolders.remove_old_folders(root=tmp_path, now=now)) == 2
    assert sorted(path.name for path in tmp_path.iterdir()) == ["fremd", "screenkaffee-extern-datei", "screenkaffee-extern-neu", "screenkaffee-video-alt"]
    assert tempfolders.remove_old_folders(root=tmp_path / "gibt es nicht") == []


def test_folder_in_use_is_removed_once_it_is_free(tmp_path, monkeypatch):
    folder, attempts, remove = tmp_path / "screenkaffee-web-1", [], tempfolders.shutil.rmtree
    folder.mkdir()

    def locked_twice(path, **options):
        attempts.append(1)
        if len(attempts) > 2:
            remove(path, **options)
    monkeypatch.setattr(tempfolders.shutil, "rmtree", locked_twice)
    assert tempfolders.remove_folder(folder, pause=0) and len(attempts) == 3 and not folder.exists()


def test_numpy_does_not_reserve_memory_for_every_core():
    environment = {key: value for key, value in os.environ.items() if key != "OPENBLAS_NUM_THREADS"}
    code = "import screenkaffee, os, sys; print(os.environ['OPENBLAS_NUM_THREADS'], 'numpy' in sys.modules)"
    root = os.path.dirname(os.path.dirname(os.path.abspath(app_module.__file__)))
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, cwd=root, env=environment)
    assert result.stdout.split() == ["1", "False"], result.stderr


# --- Meldungen und Anzeige -----------------------------------------------------------------------------------------

def test_subtitles_need_a_sound_track(monkeypatch):
    from screenkaffee.media_editor import VideoEditor
    notes = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *args: notes.append(args[2])))
    VideoEditor.generate_subtitles(SimpleNamespace(info=SimpleNamespace(has_audio=False)))
    assert len(notes) == 1 and "keine Tonspur" in notes[0]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1252"])
def test_subtitles_in_older_encodings(tmp_path, encoding):
    from screenkaffee.subtitles import read_srt
    path = tmp_path / "untertitel.srt"
    path.write_bytes("1\r\n00:00:00,000 --> 00:00:01,500\r\nGrüße – „schön“\r\n".encode(encoding))
    caption, = read_srt(path)
    assert "Grüße – „schön“" in str(caption)


def test_wrong_files_are_explained(window, tmp_path, monkeypatch):
    from screenkaffee.color import import_srgb
    from screenkaffee.media_properties import media_properties
    broken = tmp_path / "bild.png"
    broken.write_bytes(b"\x89PNG kaputt")
    for function in (import_srgb, media_properties):
        with pytest.raises(OSError, match="kein lesbares Bild"):
            function(broken)
    with pytest.raises(FileNotFoundError, match="Datei nicht gefunden"):
        import_srgb(tmp_path / "fehlt.png")
    monkeypatch.setattr(app_module.QFileDialog, "getOpenFileName", staticmethod(lambda *args, **options: (str(broken), "")))
    window.import_settings()
    assert window.failures == ["Unbekanntes Einstellungsformat."]


def test_codes_are_read_from_transparent_captures(window, monkeypatch):
    zxingcpp = pytest.importorskip("zxingcpp")
    code = zxingcpp.create_barcode("https://example.org/ä", zxingcpp.BarcodeFormat.QRCode)
    pixels = np.asarray(Image.fromarray(np.array(code.to_image(scale=6))).convert("RGBA")).copy()
    pixels[pixels[..., 0] > 128] = 0                 # heller Grund durchsichtig, darunter schwarz
    image = Image.new("RGBA", (500, 400))
    image.paste(Image.fromarray(pixels), (100, 80))
    shown = []
    monkeypatch.setattr(window, "show_text", lambda title, text: shown.append(text))
    for capture in (image, picture()):
        window.workspace.add(capture, "Code", {})
        window.refresh()
        select(window, (0,))
        window.qr_selected()
    assert window.failures == [] and shown == ["https://example.org/ä", "Kein Code gefunden."]


def test_times_and_numbers_are_shown_in_the_local_style(window, monkeypatch):
    ident, = fill(window, 1)
    select(window, (0,))
    stored = window.workspace.get(ident)["created"]
    assert stored not in window.detail.text() and display_time(stored) in window.detail.text()
    assert display_time("2026-12-22T16:01:12+01:00") == "22.12.2026, 16:01" and i18n.decimal("1.5") == "1,5"
    monkeypatch.setattr(i18n, "_language", "en")
    assert display_time("2026-12-22T16:01:12+01:00") == "2026-12-22 16:01" and i18n.decimal("1.5") == "1.5"
    assert display_time("unbekannt") == "unbekannt" and display_time(None) == ""


# --- Speicher: Fenster und Vorschaubilder ------------------------------------------------------------------------------

def test_closed_editor_gives_its_picture_back(qt_app):
    """Ein Auswahlfeld ohne Elternfenster hielt jeden geschlossenen Editor samt Bild fest: in Full HD 8 MB je Öffnen."""
    editor = EditorWindow(picture(), "Bild")
    editor.show()
    pump(20)
    seen = [weakref.ref(editor), weakref.ref(editor.view)]
    editor.close()
    del editor
    pump(20)
    gc.collect()
    pump(5)
    assert [entry() for entry in seen] == [None, None]


def test_dialog_can_be_read_until_the_caller_is_done_and_is_then_released(window):
    done = []

    def use():
        dialog = QDialog(window)
        field = QLineEdit("Eingabe", dialog)
        QTimer.singleShot(0, dialog.accept)
        accepted = run_modal(dialog) == QDialog.DialogCode.Accepted
        second = QDialog(window)                       # wie „Ordner wählen“ nach den Exporteinstellungen
        QTimer.singleShot(0, second.reject)
        run_modal(second)
        done.append((accepted, field.text(), dialog))
    QTimer.singleShot(0, use)
    pump(60)
    accepted, text, dialog = done[0]
    assert accepted and text == "Eingabe" and not isValid(dialog)


def test_every_dialog_and_context_menu_uses_run_modal():
    """Sonst bliebe das Fenster nach dem Schließen bis zum Beenden im Speicher."""
    from pathlib import Path
    found = [f"{path.name}: {line.strip()}" for path in Path(app_module.__file__).parent.glob("*.py")
             for line in path.read_text(encoding="utf-8").splitlines()
             if ".exec(" in line and not any(own in line for own in ("window.exec(*args)", " app.exec()", " drag.exec(", " loop.exec()"))]
    assert not found


def test_news_and_setup_windows_are_released_and_do_not_disturb_later_checks(window):
    for show in (lambda: window.show_update_result({"notes": "- neu"}), window.first_run_setup):
        dialog = show()
        dialog.reject()
        pump(20)
        assert not isValid(dialog)
    window.hide()
    assert not window.in_use()                         # fragt auch das gelöschte „Neu in …“-Fenster ab
    window.schedule_tour()


def loaded(window):
    return {row for row in range(window.list.count()) if not window.list.item(row).icon().isNull()}


def wait_for_thumbnails(window):
    pump(5)
    end = time.monotonic() + 20
    while window.thumbnail_loader.timer.isActive() and time.monotonic() < end:
        pump(5)


@pytest.fixture
def library(window, monkeypatch):
    """120 Aufnahmen in einem kleinen Fenster, aber höchstens 30 Karten auf Vorrat."""
    monkeypatch.setattr(type(window.thumbnail_loader), "KEEP", 30)
    for number in range(120):
        window.workspace.add(Image.new("RGB", (32, 18), (number * 2, 80, 120)), f"Bild {number}", {})
    window.resize(1000, 640)
    window.show()
    pump(30)
    window.refresh()
    wait_for_thumbnails(window)
    return window


def test_only_visible_thumbnails_and_a_stock_are_kept_in_memory(library):
    """Früher lagen alle Karten im Speicher: 0,35 MB je Aufnahme, bei 3000 über 1 GB."""
    window, loader = library, library.thumbnail_loader
    bar, visible = window.list.verticalScrollBar(), loader.visible()
    viewport = window.list.viewport().rect()
    by_eye = [row for row in range(120) if window.list.visualItemRect(window.list.item(row)).intersects(viewport)]
    assert 6 <= len(by_eye) < 60 and list(visible) == by_eye
    assert set(visible) <= loaded(window) and len(loaded(window)) == 30
    bar.setValue(bar.maximum())
    wait_for_thumbnails(window)
    assert 119 in loader.visible() and set(loader.visible()) <= loaded(window)
    assert len(loaded(window)) == 30 and len(loader.cards) <= 30 + len(loader.visible())
    for _ in range(3):                                  # zurück: auch verdrängte Karten kommen wieder
        bar.setValue(bar.maximum() // 2)
        wait_for_thumbnails(window)
        bar.setValue(0)
        wait_for_thumbnails(window)
        assert list(loader.visible()) == by_eye and set(by_eye) <= loaded(window)
    assert not loader.timer.isActive()                  # im Leerlauf kein Dauertakt, obwohl noch Karten fehlen
    assert len(loader.jobs) == 90


def test_rebuilding_the_list_reuses_finished_thumbnails(library, monkeypatch):
    """Jede neue Aufnahme und jeder Buchstabe in der Suche zeichnete alle Karten neu: bei 1000 Aufnahmen drei Sekunden."""
    from screenkaffee import icons
    window, drawn, original = library, [], icons.styled_thumbnail
    monkeypatch.setattr(icons, "styled_thumbnail", lambda *args, **options: drawn.append(args) or original(*args, **options))
    bar = window.list.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    wait_for_thumbnails(window)
    drawn.clear()
    position, visible = bar.value(), set(window.thumbnail_loader.visible())
    window.refresh()
    assert visible <= loaded(window)                    # sofort da, kein Aufblitzen leerer Karten
    assert bar.value() == position
    wait_for_thumbnails(window)
    assert not drawn
    window.list.item(min(visible) + 1).setSelected(True)
    window.toggle_favorite_selected()
    wait_for_thumbnails(window)
    assert len(drawn) == 1                              # nur die Karte mit dem neuen Stern
    assert bar.value() == position


def test_list_stays_in_place_unless_something_else_is_listed(library):
    """Markiertes am oberen Rand ließ die Liste beim Umbenennen oder als Favorit um eineinhalb Zeilen verrutschen."""
    window, bar = library, library.list.verticalScrollBar()
    for row in (50, 53, 57, 62):
        bar.setValue(bar.maximum() // 2)
        window.list.clearSelection()
        window.list.item(row).setSelected(True)
        window.refresh()
        pump(5)
        assert bar.value() == bar.maximum() // 2
    window.workspace.add(Image.new("RGB", (32, 18), "red"), "Neu", {})
    window.refresh()
    window.select_id(window.workspace.rows()[0]["id"])
    assert bar.value() == 0                             # eine neue Aufnahme wird weiterhin gezeigt
    bar.setValue(bar.maximum() // 2)
    window.search.setText("Bild")
    assert bar.maximum() > 0 and bar.value() == 0       # andere Auswahl: oben anfangen


def test_arrow_keys_continue_where_they_were_after_a_change(library, monkeypatch):
    """Nach F2, Favorit oder Entfernen sprang die nächste Pfeiltaste zur allerersten Aufnahme."""
    window, view = library, library.list

    def marked():
        return [view.row(item) for item in view.selectedItems()]
    window.settings["confirm_delete"] = False
    view.setFocus()
    view.setCurrentRow(50)
    window.toggle_favorite_selected()
    QTest.keyClick(view, Qt.Key.Key_Right)
    assert view.currentRow() == 51 and marked() == [51]
    following = view.item(52).data(Qt.ItemDataRole.UserRole)
    window.remove_selected()
    assert view.count() == 119 and view.currentItem().data(Qt.ItemDataRole.UserRole) == following
    window.search.setText("Bild 7")                     # die Aufnahme ist nicht mehr dabei: keine Position vortäuschen
    assert view.currentRow() == -1 or view.currentItem().data(Qt.ItemDataRole.UserRole) == following


def test_changed_capture_gets_a_new_thumbnail(library):
    window = library
    ident = window.list.item(0).data(Qt.ItemDataRole.UserRole)
    window.workspace.update_rendered_thumbnail(ident, Image.new("RGB", (320, 180), "#ff0000"))
    window.refresh()
    wait_for_thumbnails(window)
    card = window.list.item(0).icon().pixmap(172, 118).toImage()
    assert card.pixelColor(card.rect().center()).name() == "#ff0000"


BUSY = """
import sys
import time
from PySide6.QtCore import QEventLoop, QMetaMethod, QObject, QTimer, QUrl
from PySide6.QtWidgets import QApplication, QWidget
from screenkaffee.background import Task, prepare_for_threads
app = QApplication([])
things = [QObject() for _ in range(1500)]           # genug Adressen für alle 131 internen Sperren von Qt
signal = QMetaMethod.fromSignal(things[0].destroyed)

def busy():                                         # das Fenster arbeitet und fasst dabei jede Sperre an
    end = time.monotonic() + 0.2
    while time.monotonic() < end:
        for thing in things:
            thing.isSignalConnected(signal)

def wait(condition):
    end = time.monotonic() + 20
    while condition() and time.monotonic() < end:
        loop = QEventLoop()
        QTimer.singleShot(1, loop.quit)
        loop.exec()
"""
BUSY_TASKS = BUSY + """
window, seen = QWidget(), []
window.tasks, window.fail = [], print
for number in range(15):
    Task(lambda: number, seen.append, window).start()
    busy()
    wait(lambda: window.tasks)
print("fertig", seen == list(range(15)))
"""
BUSY_PLAYER = BUSY + """
from PySide6.QtMultimedia import QAudioDevice, QAudioOutput, QMediaPlayer
count = 0
for number in range(4):
    player, audio = QMediaPlayer(), prepare_for_threads(QAudioOutput())
    audio.setDevice(QAudioDevice())                 # kein Tongerät öffnen
    volume = QMetaMethod.fromSignal(audio.volumeChanged)
    player.setAudioOutput(audio)
    player.setSource(QUrl.fromLocalFile(sys.argv[1]))
    player.play()
    wait(lambda: not audio.isSignalConnected(volume))
    count += audio.isSignalConnected(volume)        # Qt hat seinen Ton-Thread angeschlossen
    player.stop()
    busy()
    wait(lambda: audio.isSignalConnected(volume))
print("fertig", count == 4)
"""


def run_busy(code, *args, platform="offscreen"):
    """In eigenem Prozess: Ein Rückfall ließe sonst die ganze Testreihe stehen."""
    result = subprocess.run([sys.executable, "-c", code, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=90, cwd=Path(app_module.__file__).parents[1], env=dict(os.environ, QT_QPA_PLATFORM=platform))
    assert result.stdout.strip() == "fertig True", result.stderr


def test_finished_background_work_cannot_freeze_the_window():
    """Alle paar hundert Aufgaben blieb die App für immer stehen: Der Hintergrund-Thread löschte sein Hilfsobjekt selbst."""
    run_busy(BUSY_TASKS)


@pytest.mark.skipif(sys.platform != "win32", reason="Ob Qt ohne Tongerät einen Ton-Thread anlegt, hängt unter Linux vom Tonsystem ab")
def test_stopping_a_video_cannot_freeze_the_window(tmp_path):
    with wave.open(str(tmp_path / "stille.wav"), "wb") as sound:
        sound.setparams((1, 2, 8000, 0, "NONE", ""))
        sound.writeframes(bytes(2 * 8000 * 5))
    run_busy(BUSY_PLAYER, str(tmp_path / "stille.wav"))


HANGING_PROGRAM = """
import ctypes as c
import os
import threading
import time
from ctypes import wintypes as w
user = c.WinDLL("user32")
user.CreateWindowStationW.restype = user.CreateDesktopW.restype = w.HANDLE
user.SetProcessWindowStation.argtypes = user.SetThreadDesktop.argtypes = [w.HANDLE]
# Eigene Fensterstation: Der Bildschirm und die Fenster des Nutzers bleiben unberührt.
assert user.SetProcessWindowStation(user.CreateWindowStationW(None, 0, 0x37F, None))
desktop = user.CreateDesktopW("Test", None, None, 0, 0x1FF, None)
from screenkaffee import overlay

def window():
    return user.CreateWindowExW(0, "STATIC", "Fenster", 0x10CF0000, 0, 0, 300, 200, None, None, None, None)

def program(ready, pause):
    assert user.SetThreadDesktop(desktop)
    handle, message = window(), w.MSG()
    user.SetFocus(handle)
    ready.append(handle)
    time.sleep(pause)                               # „Keine Rückmeldung“
    while True:
        user.GetMessageW(c.byref(message), None, 0, 0)

assert user.SetThreadDesktop(desktop)
mine, windll, coupled = window(), c.windll.user32, []
couple = windll.AttachThreadInput
windll.AttachThreadInput = lambda *args: coupled.append(args) or couple(*args)
result = []
for pause in (0, 6):
    ready = []
    threading.Thread(target=program, args=(ready, pause), daemon=True).start()
    while not ready:
        time.sleep(0.01)
    time.sleep(0.1)
    windll.GetForegroundWindow = lambda: ready[0]
    coupled.clear()
    start = time.monotonic()
    overlay._force_win32_foreground(mine)
    result.append((len(coupled), time.monotonic() - start < 2))
print("fertig", result == [(2, True), (0, True)], flush=True)
os._exit(0)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Kopplung an das vordere Programm gibt es nur unter Windows")
def test_capture_opens_although_the_program_in_front_hangs():
    """Ein Bildschirmfoto von einem Programm „ohne Rückmeldung“ ließ die App mit hängen, bis es wieder reagierte."""
    run_busy(HANGING_PROGRAM, platform="windows")


def test_no_qt_object_lives_in_a_background_thread():
    """Eigene QThreads gehören nach background.py, und auch dort wird kein Objekt in den Thread verschoben."""
    for path in Path(app_module.__file__).parent.rglob("*.py"):
        code = path.read_text(encoding="utf-8")
        assert ".moveToThread(" not in code and ("QThread" not in code or path.name == "background.py"), path.name
        assert path.name == "linux_audio_guard.py" or code.count("QAudioOutput(") == code.count("prepare_for_threads(QAudioOutput("), path.name


def test_background_work_reports_back_in_the_window_thread_and_leaves_nothing_behind(window):
    places, results = [], []

    def work(value):
        places.append(threading.get_ident())
        if value is None:
            raise ValueError("Datei fehlt")
        return value

    def done(value):
        results.append((value, threading.get_ident(), len(window.tasks)))
    for value in (7, None, 8):
        window.task(lambda: work(value), done, "Arbeit …")
        assert window.statusBar().currentMessage() == "Arbeit …"
        task, end = window.tasks[0], time.monotonic() + 10
        while window.tasks and time.monotonic() < end:
            pump(1)
        pump(1)
        assert not isValid(task)
    here = threading.get_ident()
    assert results == [(7, here, 1), (8, here, 1)] and window.failures == ["Datei fehlt"] and here not in places
    assert not window.findChildren(QThread)
