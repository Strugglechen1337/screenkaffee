"""Tägliche Update-Suche einer durchlaufenden App: ohne Fenster, Neustart nur im Leerlauf, danach wieder im Infobereich."""
import json
import time

import pytest

from screenkaffee import app as app_module
from screenkaffee import updater

NEW = updater.Release("v99.0.0", (99, 0, 0))
DAY = 24 * 3600


@pytest.fixture
def window(qt_app, tmp_path, monkeypatch):
    from tests.test_pin_setup_crash import window_for
    for widget in qt_app.topLevelWidgets():          # Reste anderer Tests zählen sonst als „in Benutzung“
        widget.hide()
    window = window_for(tmp_path / "daten", monkeypatch)
    window.messages = []
    monkeypatch.setattr(window.tray, "showMessage", lambda title, text, *rest: window.messages.append(text))
    monkeypatch.setattr(updater, "installed_variant", lambda root=None: "windows-x64")
    monkeypatch.setattr(updater, "application_root", lambda: tmp_path / "app")
    window.settings["update_mode"] = "auto"
    yield window
    window.editors.clear()
    window.pending_update = None
    window.update_timer.stop()
    window.hide()


def record_checks(window, monkeypatch):
    checks = []
    monkeypatch.setattr(window, "check_updates", lambda **options: checks.append(options))
    return checks


def test_searches_once_a_day_and_retries_after_a_failure(window, monkeypatch):
    assert window.update_timer.isActive() and window.update_timer.interval() == 3600 * 1000
    checks = record_checks(window, monkeypatch)
    window.daily_update()
    assert checks == [{"auto": True, "quiet": True, "background": True}]
    window.update_checked(updater.UpdateError("kein Netz"), auto=True, quiet=True)
    window.daily_update()                            # gescheitert: nächster Versuch schon beim nächsten Takt
    assert len(checks) == 2
    window.update_checked(updater.Release("v0.0.1", (0, 0, 1)), auto=True, quiet=True)
    window.daily_update()
    assert len(checks) == 2
    now = time.time()
    monkeypatch.setattr(app_module.time, "time", lambda: now + DAY + 60)
    window.daily_update()
    assert len(checks) == 3


def test_respects_setting_policy_and_running_work(window, monkeypatch):
    checks = record_checks(window, monkeypatch)
    window.settings["update_mode"] = "off"
    window.daily_update()
    window.settings["update_mode"] = "ask"
    window.policy["disabled"] = {"update"}
    window.daily_update()
    window.policy["disabled"] = set()
    window.editors.append(object())
    window.daily_update()
    window.editors.clear()
    window.update_busy = True
    window.daily_update()
    window.update_busy = False
    assert checks == []
    window.daily_update()
    assert checks == [{"auto": False, "quiet": True, "background": True}]


def test_pinned_image_counts_as_in_use(window):
    from PIL import Image
    from screenkaffee.pin import PinnedImage
    assert not window.in_use()
    pinned = PinnedImage(Image.new("RGB", (60, 40), "#336699"), "Rechnung")
    pinned.show()
    assert window.in_use()                           # ein Neustart würde das angeheftete Bild schließen
    pinned.hide()
    assert not window.in_use()


def test_left_open_whats_new_dialog_does_not_hold_up_updates(window, monkeypatch):
    dialog = window.show_update_result({"tag": "v1.0.0", "notes": "- Neu"})
    monkeypatch.setattr(app_module.QApplication, "activeWindow", lambda: None)      # der Nutzer arbeitet woanders
    assert dialog.isVisible() and not window.in_use()
    other = app_module.QDialog(window)
    other.show()
    assert window.in_use()                           # andere offene Dialoge zählen weiterhin
    other.close()
    dialog.close()


def test_manual_search_offers_the_waiting_background_update(window, monkeypatch, tmp_path):
    window.pending_update = (tmp_path / "neu", "windows-x64", "v99.0.0")
    window.update_background = True
    monkeypatch.setattr(window, "in_use", lambda: True)
    answers = [app_module.QMessageBox.StandardButton.No, app_module.QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(app_module.QMessageBox, "question", lambda *args: answers.pop(0))
    quits = []
    monkeypatch.setattr(window, "quit_app", lambda: quits.append(True))
    window.check_updates(manual=True)
    assert not quits and window.update_background
    window.check_updates(manual=True)
    assert quits == [True] and not answers


def test_ask_mode_only_notifies_once_per_version(window, monkeypatch):
    monkeypatch.setattr(app_module.QMessageBox, "exec", lambda self: pytest.fail("darf kein Fenster öffnen"))
    monkeypatch.setattr(window, "download_update", lambda *args: pytest.fail("darf nichts laden"))
    window.update_background = True
    window.update_checked(NEW, auto=False, quiet=True)
    window.update_checked(NEW, auto=False, quiet=True)
    assert len(window.messages) == 1 and "v99.0.0" in window.messages[0]
    assert "99.0.0" in window.version_button.text()


def test_background_update_waits_until_idle_and_shows_no_window(window, monkeypatch, tmp_path):
    monkeypatch.setattr(window, "task", lambda operation, done, message: None)      # kein echter Download
    quits = []
    monkeypatch.setattr(window, "quit_app", lambda: quits.append(True))
    window.update_background = True
    window.download_update(NEW, "windows-x64", True)
    assert window.update_window.isHidden()
    window.editors.append(object())
    window.update_downloaded(tmp_path / "neu", NEW, "windows-x64", True)
    window.restart_for_update()
    assert window.update_window.isHidden() and not quits and not window.messages
    assert "nicht benutzt" in window.statusBar().currentMessage()
    window.editors.clear()
    window.daily_update()                            # der nächste Takt findet die App im Leerlauf
    assert quits == [True]


def test_restoring_the_previous_version_never_waits_for_idle(window, monkeypatch, tmp_path):
    window.update_background = True                  # Rest einer täglichen Suche
    window.show()
    monkeypatch.setattr(updater, "previous_version", lambda: {"version": "1.0.0", "package": tmp_path})
    monkeypatch.setattr(updater, "prepare_restore", lambda: tmp_path)
    monkeypatch.setattr(app_module.QMessageBox, "question", lambda *args: app_module.QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(window, "in_use", lambda: True)
    quits = []
    monkeypatch.setattr(window, "quit_app", lambda: quits.append(True))
    window.restore_previous_version()
    assert quits == [True]


@pytest.mark.parametrize("background, visible, minimized", [(True, False, True), (True, True, False), (False, False, False)])
def test_new_version_starts_in_the_tray_only_after_a_background_update(window, monkeypatch, tmp_path, background, visible, minimized):
    root = tmp_path / "app"
    (root / "_update").mkdir(parents=True)
    (root / "_update" / "release.json").write_text(json.dumps({"tag": "v99.0.0", "notes": "ä"}), encoding="utf-8")
    monkeypatch.setattr(updater, "launch_helper", lambda command: None)
    started = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda command, **options: started.append(command))
    window.pending_update = (tmp_path / "neu", "windows-x64", "v99.0.0")
    window.update_background = background
    window.update_restart = True                     # so ruft es restart_for_update auf
    window.setVisible(visible)
    assert window.launch_pending_update()
    updater.relaunch(root, "windows-x64", tmp_path / "daten")
    assert ("--minimized" in started[0]) is minimized and started[0][-2:] == ["--data-dir", str(tmp_path / "daten")]
    assert json.loads((root / "_update" / "release.json").read_text(encoding="utf-8"))["notes"] == "ä"


def test_start_in_the_tray_after_update_reports_without_a_window(window, monkeypatch, tmp_path):
    shown = []
    monkeypatch.setattr(window, "show_update_result", shown.append)
    record_checks(window, monkeypatch)
    monkeypatch.setattr(updater, "finish_previous", lambda **options: {"tag": "v99.0.0", "minimized": True})
    window.startup_update()
    assert shown == [] and "aktualisiert" in window.messages[0]
    window.show()                                    # kein Infobereich: Fenster offen, also wie bisher „Neu in …“
    window.startup_update()
    assert len(shown) == 1


def test_failed_update_is_not_repeated_immediately(window, monkeypatch):
    checks = record_checks(window, monkeypatch)
    monkeypatch.setattr(app_module.QTimer, "singleShot", lambda delay, action: action())
    monkeypatch.setattr(window, "show_update_result", lambda info: None)
    monkeypatch.setattr(updater, "finish_previous", lambda **options: {"error": "gesperrt", "minimized": True})
    window.startup_update()
    window.daily_update()
    assert checks == []
