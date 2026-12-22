"""Fehler aus dem Review vom 22.12.2026: jeder Test schlug vor der Behebung fehl."""
import json
import sys
import threading

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QMimeData, QPoint, QRect, QSize, Qt, QUrl
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

from screenkaffee.workspace import Workspace


@pytest.fixture
def window(qt_app, tmp_path, monkeypatch):
    from screenkaffee.app import MainWindow
    monkeypatch.setattr(MainWindow, "apply_hotkeys", lambda self: {})
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[-1]))
    main = MainWindow(Workspace(tmp_path / "data"))
    main.messages = shown
    return main


def picture(color="red", size=(40, 30)):
    return Image.new("RGB", size, color)


# --- Papierkorb, Ziehen, Reihenfolge ---------------------------------------------------------------------------

def test_trash_view_shows_entries_deleted_by_old_versions(window):
    """Vor den Favoriten gelöschte Aufnahmen haben kein Feld „favorite“ in ihren Papierkorb-Daten."""
    ident = window.workspace.add(picture(), "Alt")
    window.workspace.remove(ident)
    info = window.workspace.root / "trash" / (ident + ".metadata.json")
    row = json.loads(info.read_text(encoding="utf-8"))
    row.pop("favorite")
    info.write_text(json.dumps(row), encoding="utf-8")
    window.collection.setCurrentIndex(window.collection.findData("trash"))
    window.refresh()
    assert window.list.count() == 1 and window.list.item(0).text() == "Alt"


def test_dropping_own_thumbnails_on_the_window_does_not_import_copies(window, tmp_path):
    from PySide6.QtGui import QDropEvent
    from screenkaffee.app_widgets import MEDIA_MIME
    ident = window.workspace.add(picture(), "Original")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(window.workspace.path(ident)))])
    mime.setData(MEDIA_MIME, ident.encode())
    window.dropEvent(QDropEvent(QPoint(5, 5).toPointF(), Qt.DropAction.CopyAction, mime,
                                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
    assert len(window.workspace.rows()) == 1


@pytest.mark.parametrize("sort", ["newest", "oldest", "title"])
def test_joining_uses_capture_order_whatever_the_list_shows(window, monkeypatch, sort):
    """„Ältestes zuerst“ gilt unabhängig von Sortierung und Klickreihenfolge."""
    colors = {"b": "red", "c": "green", "a": "blue"}
    for title, color in colors.items():
        window.workspace.add(picture(color), title)
    window.sort_order.setCurrentIndex(window.sort_order.findData(sort))
    window.refresh()
    window.list.clearSelection()
    for row in (1, 0, 2):
        window.list.item(row).setSelected(True)
    from screenkaffee import printing
    printed = []
    monkeypatch.setattr(printing, "print_images", lambda parent, images, margin=0: printed.extend(images))
    window.print_selected()
    assert [image.getpixel((0, 0)) for image in printed] == [picture(c).getpixel((0, 0)) for c in colors.values()]


# --- Projektbündel, Export, Einstellungen ----------------------------------------------------------------------

def test_bundle_of_an_unedited_capture_can_be_imported_and_edited(window, tmp_path):
    source = window.workspace.add(picture("green"), "Ohne Markierungen")
    bundle = window.export_project_bundle(source, tmp_path / "out")
    window.import_paths([str(bundle)])
    copy = next(row["id"] for row in window.workspace.rows() if row["id"] != source)
    assert window.rendered(copy).size == (40, 30)
    assert window.messages == []


def test_bundle_keeps_transparency(window, tmp_path):
    source = window.workspace.add(Image.new("RGBA", (40, 30), (255, 0, 0, 0)), "Durchsichtig")
    bundle = window.export_project_bundle(source, tmp_path / "out")
    window.import_paths([str(bundle)])
    copy = next(row["id"] for row in window.workspace.rows() if row["id"] != source)
    assert window.workspace.image(copy).convert("RGBA").getpixel((0, 0))[3] == 0


def test_export_copies_videos_next_to_images(window, tmp_path, monkeypatch):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"kein echtes Video")
    window.workspace.add_file(clip, "video", title="Film", metadata={"width": 4, "height": 4}, thumbnail=picture())
    window.workspace.add(picture(), "Bild")
    window.refresh()
    window.list.selectAll()
    target = tmp_path / "export"
    target.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(target))
    window.export_selected()
    assert sorted(p.name for p in target.iterdir()) == ["Bild.png", "Film.mp4"]
    assert window.messages == []


def test_settings_file_with_wrong_content_does_not_stop_the_start(qt_app, tmp_path, monkeypatch):
    from screenkaffee.app import MainWindow
    monkeypatch.setattr(MainWindow, "apply_hotkeys", lambda self: {})
    root = tmp_path / "data"
    workspace = Workspace(root)
    (root / "settings.json").write_text("[1, 2, 3]", encoding="utf-8")
    main = MainWindow(workspace)
    assert main.settings["auto_copy"] is True
    assert (root / "settings.defekt.json").read_text(encoding="utf-8") == "[1, 2, 3]"


def test_imported_settings_reach_a_fresh_installation(window, tmp_path, monkeypatch):
    """Schlüssel, die erst durch Benutzung entstehen (z. B. Sprache), gingen beim Import verloren."""
    applied = []
    monkeypatch.setattr(type(window), "apply_hotkeys", lambda self: applied.append(dict(self.settings["hotkeys"])) or {})
    source = dict(window.settings, language="en", timelapse_fps=12, hotkeys={"region": "Ctrl+Alt+F9"}, last_region=[1, 2, 3, 4])
    path = tmp_path / "export.json"
    path.write_text(json.dumps({"format": "screenkaffee-settings", "version": 1, "settings": source}), encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(path), ""))
    window.import_settings()
    assert window.settings["language"] == "en" and window.settings["timelapse_fps"] == 12
    assert applied == [{"region": "Ctrl+Alt+F9"}]
    assert "last_region" not in window.settings          # gehört zum alten Rechner


# --- Aufnahmeablauf --------------------------------------------------------------------------------------------

def test_locked_file_during_cleanup_does_not_lose_the_capture(window, monkeypatch):
    window.settings.update(auto_edit=False, auto_copy=True, retention_count=1)
    window.workspace.add(picture("blue"), "Alt")

    def locked(ident):
        raise PermissionError("Datei wird verwendet")
    monkeypatch.setattr(window.workspace, "remove", locked)
    QApplication.clipboard().clear()
    window.finish_capture(picture("red"), {})
    assert len(window.workspace.rows()) == 2
    assert QApplication.clipboard().image().size() == QSize(40, 30)
    assert window.messages == []


def test_capture_is_on_the_clipboard_even_if_saving_fails(window, monkeypatch):
    window.settings.update(auto_edit=False, auto_copy=True)

    def full(*args, **kwargs):
        raise OSError("Datenträger voll")
    monkeypatch.setattr(window.workspace, "add", full)
    QApplication.clipboard().clear()
    window.finish_capture(picture("red"), {})
    assert QApplication.clipboard().image().size() == QSize(40, 30)
    assert len(window.messages) == 1


def test_window_stays_maximized_after_a_capture(window):
    window.showMaximized()
    window.hide()
    window.restore()
    assert window.isVisible() and window.isMaximized()
    window.showMinimized()
    window.restore()
    assert not window.isMinimized() and window.isMaximized()


def test_overlay_receives_the_mouse_while_a_dialog_is_open(qt_app):
    from PySide6.QtTest import QTest
    from screenkaffee.overlay import SelectionOverlay
    dialog = QDialog()
    dialog.setModal(True)
    dialog.show()
    overlay = SelectionOverlay(picture(size=(400, 300)), QRect(0, 0, 400, 300))
    overlay.show()
    QApplication.processEvents()
    QTest.mousePress(overlay.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(50, 60))
    QApplication.processEvents()
    assert overlay.start == QPoint(50, 60)
    overlay.cancel()
    dialog.close()


def test_automatic_scroll_capture_keeps_what_it_already_has():
    """Passt ein späteres Bild nicht mehr an, bleibt die bisherige Aufnahme erhalten."""
    from screenkaffee.capture import scroll_capture
    rng = np.random.default_rng(3)
    page = rng.integers(0, 255, (400, 120, 3), dtype=np.uint8)
    other = rng.integers(0, 255, (100, 120, 3), dtype=np.uint8)
    frames = [Image.fromarray(page[0:100]), Image.fromarray(page[40:140]), Image.fromarray(other)]
    result = scroll_capture([0, 0, 120, 100], pause=.1, cancel=threading.Event(),
                            capture=lambda: frames.pop(0), scroll=lambda: None)
    assert result.frames == 2 and result.image.size == (120, 140)


def test_failed_save_on_exit_does_not_close_the_app_later(window):
    window.exit_requested = True
    window.restart_requested = True
    window.fail("Speichern fehlgeschlagen")
    assert window.exit_requested is False and window.restart_requested is False


def test_failed_video_save_can_be_repeated(window):
    window.recorder.active = window.recorder.paused = True
    window.recording_busy = True
    window.fail("Kein Platz")
    assert window.video_button.isEnabled() and window.video_button.text() == "■ Pausierte Aufnahme speichern"
    window.recorder.active = window.recorder.paused = False


# --- Mehrere Bildschirme ---------------------------------------------------------------------------------------

class FakeScreen:
    def __init__(self, name, x):
        self._name, self._rect = name, QRect(x, 0, 1920, 1080)

    def name(self):
        return self._name

    def geometry(self):
        return self._rect

    def devicePixelRatio(self):
        return 1.0


def test_two_monitors_of_the_same_model_are_told_apart(window, monkeypatch):
    left, right = FakeScreen("Modell X", 0), FakeScreen("Modell X", 1920)
    monkeypatch.setattr(QApplication, "screens", staticmethod(lambda: [left, right]))
    monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(lambda: left))
    window.fill_screen_combo()
    window.screen_combo.setCurrentIndex(1)
    assert window.screen_for_region() is right


def test_monitor_list_follows_docking_and_keeps_the_choice(window, monkeypatch):
    left, right = FakeScreen("Notebook", 0), FakeScreen("Dock", 1920)
    screens = [left, right]
    monkeypatch.setattr(QApplication, "screens", staticmethod(lambda: list(screens)))
    monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(lambda: left))
    window.fill_screen_combo()
    window.screen_combo.setCurrentIndex(1)
    window.fill_screen_combo()
    assert window.screen_for_region() is right
    screens.remove(right)
    window.fill_screen_combo()
    assert window.screen_combo.count() == 1 and window.screen_for_region() is left


@pytest.mark.skipif(sys.platform != "win32", reason="Fensterliste von Windows")
def test_desktop_background_is_not_offered_as_a_window():
    from screenkaffee.windows_capture import window_rectangles
    assert not [title for title, _ in window_rectangles() if title == "Program Manager"]


# --- Overlay ---------------------------------------------------------------------------------------------------

def test_magnifier_centre_is_the_pixel_under_the_cursor(qt_app):
    from screenkaffee.overlay import SelectionOverlay
    image = Image.new("RGB", (200, 100), "white")
    for spot in ((0, 0), (199, 99), (100, 50)):
        image.putpixel(spot, (255, 0, 0))
    overlay = SelectionOverlay(image, QRect(0, 0, 200, 100))
    for spot in ((0, 0), (199, 99), (100, 50)):
        sample = overlay.magnifier_sample(*spot).toImage()
        assert sample.size() == QSize(25, 25)
        assert sample.pixelColor(12, 12).name() == "#ff0000"


def test_magnifier_never_covers_the_cursor(qt_app):
    from screenkaffee.overlay import SelectionOverlay
    overlay = SelectionOverlay(picture(size=(800, 600)), QRect(0, 0, 800, 600))
    for point in (QPoint(5, 5), QPoint(795, 595), QPoint(795, 5), QPoint(5, 595), QPoint(400, 300)):
        box = overlay.magnifier_rect(point)
        assert not box.contains(point) and overlay.rect().contains(box)


# --- Editor ----------------------------------------------------------------------------------------------------

def test_polygon_keeps_the_style_shown_in_its_preview(qt_app):
    from screenkaffee.editor import EditorView
    view = EditorView(picture(size=(200, 200)))
    view.tool_defaults["polygon"] = {"fill": "#00ff00", "shadow_radius": 8, "shadow_offset": 4}
    view.set_tool("polygon")
    view.polygon_points = [[10, 10], [100, 10], [60, 90]]
    view.finish_polygon()
    data = view.annotations()[0].data
    assert data["fill"] == "#00ff00" and data["shadow_radius"] == 8


def test_dropping_a_text_file_into_the_editor_shows_a_message(qt_app, tmp_path, monkeypatch):
    from PySide6.QtGui import QDropEvent
    from screenkaffee.editor import EditorView
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[-1]))
    text = tmp_path / "notiz.txt"
    text.write_text("kein Bild", encoding="utf-8")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(text))])
    view = EditorView(picture())
    view.dropEvent(QDropEvent(QPoint(5, 5).toPointF(), Qt.DropAction.CopyAction, mime,
                              Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
    assert len(shown) == 1 and "notiz.txt" in shown[0] and view.annotations() == []


def test_opening_a_capture_twice_reuses_its_editor(window):
    ident = window.workspace.add(picture(), "Einmal")
    window.open_editor(ident)
    window.open_editor(ident)
    assert len(window.editors) == 1


def test_deleting_with_alt_shift_leaves_other_editors_open(window, monkeypatch):
    """Alt+Umschalt+Klick auf „Nächstes Bild“ löscht die Aufnahme – schloss aber auch alle anderen Editoren ungefragt."""
    first, second, third = (window.workspace.add(picture(), name) for name in "abc")
    window.refresh()
    window.open_editor(first)
    window.open_editor(second)
    other = window.editors[0]
    other.view.add_annotation({"kind": "rectangle", "color": "#ff0000", "width": 3, "points": [1, 1, 20, 20]})
    both = Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ShiftModifier
    monkeypatch.setattr(QApplication, "keyboardModifiers", staticmethod(lambda: both))
    window.navigate_editor(window.editors[1], second, 1)
    assert window.workspace.get(second) is None
    assert other.isVisible() and not other.view.undo.isClean()
    other.discard_changes = True


def test_deleting_an_open_capture_closes_its_editor(window):
    ident = window.workspace.add(picture(), "Offen")
    window.refresh()
    window.select_id(ident)
    window.open_editor(ident)
    editor = window.editors[0]
    window.settings["confirm_delete"] = False
    window.remove_selected()
    assert window.workspace.get(ident) is None and not editor.isVisible()


def test_enter_opens_the_editor(window):
    from PySide6.QtTest import QTest
    ident = window.workspace.add(picture(), "Per Taste")
    window.refresh()
    window.select_id(ident)
    QTest.keyClick(window.list, Qt.Key.Key_Return)
    assert [editor.capture_ident for editor in window.editors] == [ident]


# --- Einstellungsdialog, Updates, Overlay-Tasten ---------------------------------------------------------------

def test_invalid_settings_keep_the_dialog_open(window, monkeypatch):
    from PySide6.QtWidgets import QDialogButtonBox, QLineEdit
    seen = []

    def run(dialog):
        dialog.show()
        pattern = next(e for e in dialog.findChildren(QLineEdit) if e.text() == window.settings["title_pattern"])
        pattern.setText("")
        save = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save)
        save.click()
        seen.append(dialog.isVisible())
        pattern.setText("Bild {n}")
        save.click()
        seen.append(dialog.isVisible())
        return dialog.result()
    monkeypatch.setattr(QDialog, "exec", run)
    window.preferences()
    assert seen == [True, False] and len(window.messages) == 1
    assert window.settings["title_pattern"] == "Bild {n}"


def test_unreadable_update_answer_is_an_update_error():
    """Die Anmeldeseite eines WLANs antwortet mit HTML; danach hieß es dauerhaft „Ein Update wird bereits geladen“."""
    import io
    from screenkaffee import updater
    with pytest.raises(updater.UpdateError):
        updater.latest_release(opener=lambda request, timeout: io.BytesIO(b"<html>Bitte anmelden</html>"))


def test_enter_takes_the_whole_screen_even_above_a_window(qt_app):
    from PySide6.QtTest import QTest
    from screenkaffee.overlay import SelectionOverlay
    overlay = SelectionOverlay(picture(size=(400, 300)), QRect(0, 0, 400, 300))
    overlay.windows, overlay.window_handles = [("Fenster", QRect(0, 0, 300, 200))], [1]
    boxes = []
    overlay.regionSelected.connect(boxes.append)
    overlay.show()
    QTest.keyClick(overlay, Qt.Key.Key_Return)
    assert boxes == [(0, 0, 400, 300)] and not overlay.isVisible()


def test_overlay_is_gone_before_the_capture_is_processed(qt_app):
    """Sonst liegt das Overlay während des Speicherns über allem und blockiert den Editor, der sich öffnet."""
    from screenkaffee.overlay import SelectionOverlay
    overlay = SelectionOverlay(picture(size=(400, 300)), QRect(0, 0, 400, 300))
    visible = []
    overlay.selected.connect(lambda image: visible.append(overlay.isVisible()))
    overlay.show()
    overlay.finish_box((10, 10, 50, 50))
    assert visible == [False]


# --- Videoaufnahme: Fehler retten, was da ist ------------------------------------------------------------------

class BrokenSegment:
    """Recorder-Teilstück, das beim Beenden scheitert; `playable` = die Datei ist trotzdem abspielbar."""
    warning = None

    def __init__(self, source=None):
        self.source, self.path, self.process = source, None, None

    def start(self, folder, **options):
        import shutil
        from pathlib import Path
        self.path = Path(folder) / "part.mp4"
        if self.source:
            shutil.copy2(self.source, self.path)
        else:
            self.path.write_bytes(b"kaputt")
        self.process = object()

    def stop(self):
        self.process = None
        raise RuntimeError("Mikrofon getrennt")

    def error_if_stopped(self):
        self.process = None
        return "Mikrofon getrennt"


@pytest.fixture(scope="module")
def short_video(tmp_path_factory):
    from screenkaffee.integrations import run
    from screenkaffee.media import ffmpeg_binary
    path = tmp_path_factory.mktemp("video") / "kurz.mp4"
    result = run([ffmpeg_binary(), "-y", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=1", "-pix_fmt", "yuv420p", str(path)])
    assert result.returncode == 0
    return path


def recorder_with(segment, folder):
    from screenkaffee.integrations import VideoRecorder
    recorder = VideoRecorder()
    recorder.segment = segment
    recorder.start(folder)
    return recorder


def test_recording_is_saved_although_stopping_reports_an_error(short_video, tmp_path):
    recorder = recorder_with(BrokenSegment(short_video), tmp_path)
    assert recorder.stop().is_file()
    assert recorder.warning == "Mikrofon getrennt" and not recorder.active


def test_recording_that_ends_by_itself_can_still_be_saved(short_video, tmp_path):
    recorder = recorder_with(BrokenSegment(short_video), tmp_path)
    assert recorder.error_if_stopped() == "Mikrofon getrennt"
    assert recorder.active and recorder.paused
    assert recorder.stop().is_file() and not recorder.active


@pytest.mark.parametrize("action", ["stop", "pause"])
def test_lost_recording_does_not_block_new_ones_or_quitting(tmp_path, action):
    """Vorher blieb der Recorder „aktiv“: keine neue Aufnahme, und Beenden scheiterte jedes Mal."""
    recorder = recorder_with(BrokenSegment(), tmp_path)
    with pytest.raises(RuntimeError):
        getattr(recorder, action)()
    assert not recorder.active and not recorder.paused


def test_second_failed_save_gives_up_but_keeps_the_parts(window, short_video, tmp_path, monkeypatch):
    from screenkaffee import media
    recorder = window.recorder = recorder_with(BrokenSegment(short_video), tmp_path / "videos")
    monkeypatch.setattr(media, "probe_media", lambda path: (_ for _ in ()).throw(RuntimeError("Datenträger voll")))
    recorder.segments, recorder.paused = [recorder.segment.path], True
    for expected in ("■ Pausierte Aufnahme speichern", "● Video"):
        window.recording_busy = True
        with pytest.raises(RuntimeError):
            recorder.stop()
        window.fail("Datenträger voll")
        assert window.video_button.text() == expected
    assert not recorder.active and recorder.segment.path.is_file()
    assert str(recorder.folder) in window.messages[-1]


# --- Videoeditor -----------------------------------------------------------------------------------------------

def test_cropped_video_keeps_its_size_and_gets_a_readable_name(qt_app, short_video, tmp_path, monkeypatch):
    """Der Zuschnitt wurde auf die alte Breite hochgerechnet, und als Name war die interne ID vorgeschlagen."""
    from pathlib import Path
    from screenkaffee import media_editor
    from screenkaffee.media import probe_media
    editor = media_editor.VideoEditor(short_video, title="Mein: Video")
    suggestions = []

    def save_dialog(parent, title, suggested, filters):
        suggestions.append(Path(suggested))
        return str(tmp_path / "fertig.mp4"), ""
    monkeypatch.setattr(QFileDialog, "getSaveFileName", save_dialog)
    monkeypatch.setattr(editor, "submit", lambda operation, kind="video": operation())
    editor.crop_widget.set_crop((0, 0, 32, 24), emit=True)
    editor.export_video()
    info = probe_media(tmp_path / "fertig.mp4")
    assert (info.width, info.height) == (32, 24)
    assert suggestions[0].name == "Mein_ Video-bearbeitet.mp4" and suggestions[0].parent != short_video.parent


# --- Oberfläche ------------------------------------------------------------------------------------------------

def settle(condition, seconds=5):
    import time
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(.005)
    assert condition()


def test_thumbnails_do_not_shift_the_grid(window):
    """Der Platz wurde nach dem Text berechnet; kam das Vorschaubild dazu, ragte die letzte Spalte aus dem Fenster."""
    for title in ("A", "Ein deutlich längerer Titel", "Mittel"):
        window.workspace.add(picture(), title)
    window.show()
    window.refresh()
    settle(lambda: all(not window.list.item(i).icon().isNull() for i in range(3)))
    window.list.clearSelection()
    boxes = [window.list.visualItemRect(window.list.item(i)) for i in range(3)]
    assert boxes[0].x() < 10
    assert {b.x() - a.x() for a, b in zip(boxes, boxes[1:])} == {window.list.gridSize().width()}


def test_narrow_window_keeps_the_capture_buttons_readable(window):
    """Passte die Kopfzeile nicht, wurden die Aufnahmeknöpfe auf wenige Pixel zusammengedrückt."""
    from PySide6.QtWidgets import QPushButton
    window.show()

    def resize(width):
        window.resize(width, 700)
        for _ in range(5):
            QApplication.processEvents()
        return all(b.width() >= b.minimumSizeHint().width() for b in window.header.findChildren(QPushButton))
    assert resize(5000) and not window.header.saved
    full = window.header.layout().minimumSize().width()             # hängt von der Schrift ab
    assert resize(full - 60) and window.header.saved
    assert resize(full + 5) and not window.header.saved


def test_standard_buttons_are_german(qt_app):
    from PySide6.QtWidgets import QDialogButtonBox
    from screenkaffee.__main__ import install_qt_translation
    assert install_qt_translation(qt_app, "en") is None
    translator = install_qt_translation(qt_app, "de")
    try:
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        assert sorted(b.text().replace("&", "") for b in box.buttons()) == ["Abbrechen", "Speichern"]
    finally:
        qt_app.removeTranslator(translator)


def test_microphones_are_listed(monkeypatch):
    """Der Aufruf passte nicht zur Bibliothek; der Fehler wurde verschluckt und die Mikrofonliste blieb leer."""
    from unittest import mock
    pa = pytest.importorskip("pyaudiowpatch")
    from screenkaffee import audio
    manager = mock.create_autospec(pa.PyAudio, instance=True)
    manager.__enter__.return_value = manager
    manager.get_host_api_info_by_type.return_value = {"index": 2}
    manager.get_device_info_generator_by_host_api.return_value = iter([
        {"name": "Mikrofon", "index": 7, "maxInputChannels": 1, "isLoopbackDevice": False},
        {"name": "Lautsprecher", "index": 8, "maxInputChannels": 0},
        {"name": "Lautsprecher [Loopback]", "index": 9, "maxInputChannels": 2, "isLoopbackDevice": True}])
    monkeypatch.setattr(pa, "PyAudio", lambda: manager)
    assert [(d["selector"], d["loopback"]) for d in audio.input_devices()] == [("wasapi:7", False), ("wasapi:9", True)]


# --- Webcam und Zoomrahmen auf dem zweiten Monitor -------------------------------------------------------------

def test_webcam_sits_inside_the_recorded_area(window, monkeypatch):
    """Die Kamera stand immer auf dem Hauptbildschirm und fehlte im Video eines anderen Monitors oder Bereichs."""
    from PySide6.QtCore import QObject
    from PySide6.QtMultimedia import QMediaDevices
    from screenkaffee import webcam
    left, right = FakeScreen("Haupt", 0), FakeScreen("Zweit", 1920)
    right.devicePixelRatio = lambda: 1.5
    monkeypatch.setattr(QApplication, "screens", staticmethod(lambda: [left, right]))
    created = {}

    class Overlay(QObject):
        def __init__(self, device, **options):
            super().__init__()
            created.update(options)

        def start(self):
            pass

        def close(self):
            pass

    class Device:
        def id(self):
            return b"\x01"
    monkeypatch.setattr(webcam, "WebcamOverlay", Overlay)
    monkeypatch.setattr(QMediaDevices, "videoInputs", staticmethod(lambda: [Device()]))
    monkeypatch.setattr(window.recorder, "start", lambda folder, **options: None)
    window.pending_video_options = {"camera": "01"}
    window.begin_video_recording([1920 + 300, 150, 1200, 900])          # Bereich in echten Pixeln
    window.record_timer.stop()
    window.close_camera_overlay()
    windows = sys.platform == "win32"                                   # nur dort zählt der Bereich in echten Pixeln
    assert created["area"] == (QRect(1920 + 200, 100, 800, 600) if windows else QRect(1920 + 300, 150, 1200, 900))


def test_zoom_frame_matches_a_scaled_second_monitor(qt_app):
    from screenkaffee.videoextras import LiveZoomPreview, ZoomFrame
    frame = ZoomFrame()
    frame.show_area([1920 + 300, 150, 600, 300], 1.5, (1920, 0))
    assert frame.geometry() == QRect(1920 + 200, 100, 400, 200)
    frame.hide()
    grabbed = []
    preview = LiveZoomPreview(grabber=lambda *box: grabbed.append(box))
    preview.show_area([1920 + 300, 150, 600, 300], 2, 1.5, FakeScreen("Zweit", 1920))
    assert grabbed == [(200, 100, 400, 200)]                            # ab der Ecke des zweiten Bildschirms
    preview.hide()
