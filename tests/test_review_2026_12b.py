"""Zweites Review vom 22.12.2026: Schicker Screenshot, Dokument gestalten, Live-Zeichnen, gedrehte Markierungen, Exportnamen."""
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox

from screenkaffee import batch, beautify


def wait(qt_app, milliseconds=200):
    QTest.qWait(milliseconds)
    qt_app.processEvents()


# --- Schicker Screenshot -------------------------------------------------------------------------------------------

def test_gradient_keeps_its_look():
    width, height, colors = 301, 170, ("#3b2416", "#c8875a")
    start, end = (np.array(Image.new("RGB", (1, 1), c).getpixel((0, 0)), dtype=float) for c in colors)
    t = np.linspace(0, 1, width)[None, :] * width + np.linspace(0, 1, height)[:, None] * height      # 135°: beide Anteile gleich
    expected = start + (end - start) * (t / t.max())[..., None]
    result = np.asarray(beautify.gradient((width, height), colors).convert("RGB"), dtype=float)
    assert np.abs(result - expected).max() <= 1.01


def test_long_scroll_capture_gets_a_sensible_margin():
    assert beautify.auto_padding(1920, 1080) == 134                      # übliche Bilder unverändert
    tall = Image.new("RGB", (400, 6000), "white")
    options = beautify.Options()
    assert beautify.beautify_size(tall, options) == beautify.beautify(tall, options).size == (600, 6200)


def test_transparent_areas_show_the_background_and_never_black():
    shot = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
    ImageDraw.Draw(shot).rectangle((100, 60, 200, 140), fill="#ff8800")
    plain = beautify.beautify(shot, style="light", padding=40, radius=0, shadow=False)
    assert min(plain.getpixel((60, 60))) > 200 and plain.getpixel((190, 140)) == (255, 136, 0)
    framed = beautify.add_frame(shot, "mac")
    assert framed.getpixel((10, framed.height - 10)) == (255, 255, 255)


@pytest.mark.parametrize("kind", ["mac", "mac-dark", "windows"])
def test_long_title_never_covers_the_window_buttons(kind):
    shot = Image.new("RGB", (400, 100), "white")
    title = "Rechnung 2026-1234 – Kundenportal der Beispiel GmbH – Mozilla Firefox – Privates Fenster"
    plain, titled = (np.asarray(beautify.add_frame(shot, kind, text))[:28] for text in ("", title))
    changed = np.where((plain != titled).any(axis=(0, 2)))[0]
    buttons = np.where((plain[2:26] != plain[2, 200]).any(axis=(0, 2)))[0]
    assert len(changed) and not set(changed) & set(buttons)
    draw = ImageDraw.Draw(shot)
    assert beautify.shorten(draw, "kurz", ImageFont.load_default(), 300) == "kurz"


def test_preview_follows_the_window_and_copied_note_is_reset(qt_app):
    dialog = beautify.beautify_dialog(None, Image.new("RGB", (1600, 900), "white"), {}, on_save=lambda image: None)
    dialog.show()
    wait(qt_app, 250)
    before = dialog.preview.pixmap().width()
    dialog.resize(1500, 900)
    wait(qt_app, 250)
    assert dialog.preview.pixmap().width() > before
    dialog.copy_button.click()
    dialog.save_button.click()
    assert "✓" in dialog.copy_button.text() and "✓" in dialog.save_button.text()
    dialog.radius.setValue(40)
    assert "✓" not in dialog.copy_button.text() and "✓" not in dialog.save_button.text()
    dialog.close()


# --- Dokument gestalten --------------------------------------------------------------------------------------------

@pytest.fixture
def designer(qt_app, tmp_path):
    from screenkaffee.document_designer import DocumentDesigner
    return DocumentDesigner([("Eins", Image.new("RGB", (60, 40), "red")), ("Zwei", Image.new("RGB", (60, 40), "blue"))], tmp_path)


def test_designer_asks_before_losing_descriptions(designer, monkeypatch, tmp_path):
    questions, answer = [], [QMessageBox.StandardButton.No]
    monkeypatch.setattr(QMessageBox, "question", lambda *args: (questions.append(args[2]), answer[0])[1])
    designer.show()
    designer.comment.setPlainText("Hier anmelden")
    designer.reject()
    assert designer.isVisible() and len(questions) == 1
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(tmp_path / "Anleitung"), "HTML (*.html)"))
    designer.export()
    designer.accept()
    assert not designer.isVisible() and len(questions) == 1              # exportiert: keine Frage mehr


def test_designer_closes_without_question_when_nothing_changed(designer, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", lambda *args: pytest.fail("keine Änderung, keine Frage"))
    designer.show()
    designer.list.setCurrentRow(1)
    designer.remove_current_entry()                    # das Bild liegt weiter im Arbeitsbereich
    designer.reject()
    assert not designer.isVisible()


def test_designer_notices_a_new_order(designer):
    assert not designer.unsaved()
    designer.list.insertItem(0, designer.list.takeItem(1))
    assert designer.unsaved()


def test_designer_list_shows_the_new_title(designer):
    designer.show()
    designer.entry_title.selectAll()
    QTest.keyClicks(designer.entry_title, "Anmelden")
    assert designer.list.item(0).text() == "Anmelden" and designer.list.item(1).text() == "Zwei"


def test_document_preview_leaves_no_files_behind(designer, monkeypatch, tmp_path):
    monkeypatch.setattr(QDialog, "exec", lambda self: 0)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: pytest.fail(args[2]))
    folder = tmp_path / "document-previews"
    folder.mkdir()
    (folder / ("0123456789abcdef" * 2 + ".pdf")).write_bytes(b"alt")     # Rest einer früheren Version
    (folder / "Eigene Datei.pdf").write_bytes(b"behalten")
    designer.preview_pdf()
    assert [path.name for path in folder.iterdir()] == ["Eigene Datei.pdf"]


@pytest.mark.parametrize("name, selected, expected", [
    ("Bericht 22.12.2026", "PDF (*.pdf)", "Bericht 22.12.2026.pdf"), ("Bericht", "Word (*.docx)", "Bericht.docx"),
    ("Bericht.PDF", "Word (*.docx)", "Bericht.PDF"), ("v1.2", "", "v1.2")])
def test_export_name_with_dots_gets_the_chosen_type(name, selected, expected):
    assert batch.with_suffix_from(name, selected, (".pdf", ".docx")) == expected


def test_designer_exports_names_with_dates(designer, monkeypatch, tmp_path):
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: pytest.fail(args[2]))
    for name, selected in (("Bericht 22.12.2026", "HTML (*.html)"), ("Bericht.jpeg", "JPEG (*.jpg)")):
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, name=name, selected=selected: (str(tmp_path / name), selected))
        designer.export()
    assert (tmp_path / "Bericht 22.12.2026.html").is_file() and (tmp_path / "Bericht.jpeg").is_file()


# --- Live-Zeichnen -------------------------------------------------------------------------------------------------

@pytest.fixture
def drawing(qt_app):
    from screenkaffee.livedraw import LiveDrawSession
    ended = []
    session = LiveDrawSession(hold=8.0, on_end=lambda: ended.append(True), screens=[qt_app.primaryScreen()])
    session.ended = ended
    session.start()
    yield session
    session.on_end = None
    session.stop()


def test_hold_key_returns_to_the_configured_time(drawing):
    window = drawing.windows[0]
    QTest.keyClick(window, Qt.Key.Key_H)
    assert drawing.state.hold == 0
    QTest.keyClick(window, Qt.Key.Key_H)
    assert drawing.state.hold == 8.0


def test_single_click_with_the_pen_draws_a_dot(drawing):
    window = drawing.windows[0]
    drawing.state.tool = "pen"
    center = window.rect().center()
    QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=center)
    ratio = window.devicePixelRatioF()
    color = window.grab().toImage().pixelColor(round(center.x() * ratio), round(center.y() * ratio))
    assert color.red() > 150 and color.green() < 120


def test_closing_a_drawing_window_ends_the_session_once(drawing):
    drawing.windows[0].close()                         # z. B. Alt+F4
    assert not drawing.active and drawing.ended == [True]


# --- Editor --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("rotation, magnet", [(0, False), (30, False), (90, False), (-90, True)])
def test_resizing_a_rotated_annotation_keeps_the_opposite_corner(qt_app, rotation, magnet):
    from screenkaffee.editor import EditorView
    from screenkaffee.editor_items import Annotation
    view = EditorView(Image.new("RGB", (800, 600), "white"))
    view.resize(900, 700)
    view.show()
    item = Annotation({"kind": "rect", "points": [200, 200, 400, 300], "color": "#ff0000", "width": 4, "rotation": rotation}, view)
    view.scene().addItem(item)
    item.setSelected(True)
    view.magnet = magnet
    corner = lambda: item.mapToScene(item.body_rect().topLeft())
    before, handle = corner(), item.handles()[2]
    start, target = (view.mapFromScene(item.mapToScene(handle + QPointF(*shift))) for shift in ((0, 0), (80, 60)))
    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(view.viewport(), target)
    QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=target)
    moved = corner() - before
    assert item.body_rect().width() > 260 and abs(moved.x()) < 1.5 and abs(moved.y()) < 1.5
    view.undo.undo()
    assert item.body_rect().width() == 200 and (corner() - before).manhattanLength() < .01
    view.undo.redo()
    assert abs((corner() - before).x()) < 1.5 and abs((corner() - before).y()) < 1.5
    view.hide()
