from realtime_subtitle.core import webview2_runtime as wv2


STABLE = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
CANARY = "{65C35B14-6C1D-4122-AC46-7148CC9D6497}"


def make_reader(values):
    def reader(hive, path):
        return values.get((hive, path))
    return reader


def test_detects_machine_wide_runtime_under_wow6432node():
    reader = make_reader({
        ("HKEY_LOCAL_MACHINE", rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{STABLE}"): "131.0.2903.70",
    })
    assert wv2.installed_version(reader) == (131, 0, 2903, 70)
    assert wv2.is_installed(reader)


def test_detects_per_user_runtime_and_preview_channels():
    reader = make_reader({
        ("HKEY_CURRENT_USER", rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{CANARY}"): "140.0.1.0",
    })
    assert wv2.is_installed(reader)


def test_ignores_missing_zero_old_and_garbage_versions():
    for value in (None, "", "0.0.0.0", "85.0.564.0", "86.0.621.9", "not-a-version"):
        reader = make_reader({
            ("HKEY_CURRENT_USER", rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{STABLE}"): value,
        })
        assert not wv2.is_installed(reader), value


def test_picks_newest_version_across_locations():
    reader = make_reader({
        ("HKEY_CURRENT_USER", rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{STABLE}"): "120.0.1.0",
        ("HKEY_LOCAL_MACHINE", rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{STABLE}"): "130.0.1.0",
    })
    assert wv2.installed_version(reader) == (130, 0, 1, 0)


def test_needs_check_respects_forced_non_edge_backend(monkeypatch):
    monkeypatch.setattr(wv2.os, "name", "nt")
    monkeypatch.delenv("PYWEBVIEW_GUI", raising=False)
    assert wv2.needs_check()
    monkeypatch.setenv("PYWEBVIEW_GUI", "qt")
    assert not wv2.needs_check()
    monkeypatch.setenv("PYWEBVIEW_GUI", "edgechromium")
    assert wv2.needs_check()
    monkeypatch.setattr(wv2.os, "name", "posix")
    assert not wv2.needs_check()


class FakeDialogs:
    def __init__(self, missing_answers, manual_answers=()):
        self.text = wv2._TEXT["en"]
        self.missing_answers = list(missing_answers)
        self.manual_answers = list(manual_answers)
        self.missing_notes = []
        self.manual_notes = []

    def ask_missing(self, note=None):
        self.missing_notes.append(note)
        return self.missing_answers.pop(0)

    def ask_after_manual(self, note=None):
        self.manual_notes.append(note)
        return self.manual_answers.pop(0)

    def show_error(self, message):
        pass


def run_flow(dialogs, detections, installer=None, opened=None):
    detections = list(detections)
    opened = opened if opened is not None else []
    result = wv2.ensure_webview2_runtime(
        dialogs_factory=lambda: dialogs,
        detector=lambda: detections.pop(0),
        installer=installer or (lambda _d: None),
        open_url=opened.append,
    )
    return result, detections


def test_installed_runtime_skips_dialogs():
    def factory():
        raise AssertionError("dialog should not be created")

    assert wv2.ensure_webview2_runtime(dialogs_factory=factory, detector=lambda: True)


def test_exit_choice_stops_startup():
    dialogs = FakeDialogs([wv2.CHOICE_EXIT])
    result, _ = run_flow(dialogs, [False])
    assert result is False


def test_auto_install_success_continues():
    calls = []
    dialogs = FakeDialogs([wv2.CHOICE_AUTO])
    result, left = run_flow(dialogs, [False, True], installer=lambda d: calls.append(d))
    assert result is True
    assert calls == [dialogs]
    assert left == []


def test_auto_install_failure_shows_note_and_asks_again():
    dialogs = FakeDialogs([wv2.CHOICE_AUTO, wv2.CHOICE_EXIT])
    result, _ = run_flow(dialogs, [False, False], installer=lambda _d: "boom")
    assert result is False
    assert dialogs.missing_notes == [None, "boom"]


def test_auto_install_reporting_success_but_still_missing_explains():
    dialogs = FakeDialogs([wv2.CHOICE_AUTO, wv2.CHOICE_EXIT])
    result, _ = run_flow(dialogs, [False, False], installer=lambda _d: None)
    assert result is False
    assert dialogs.missing_notes[1] == dialogs.text["still_missing"]


def test_cancelled_install_returns_to_prompt_without_note():
    dialogs = FakeDialogs([wv2.CHOICE_AUTO, wv2.CHOICE_EXIT])
    result, _ = run_flow(dialogs, [False, False], installer=lambda _d: "")
    assert result is False
    assert dialogs.missing_notes == [None, None]


def test_manual_download_opens_page_and_rechecks():
    opened = []
    dialogs = FakeDialogs([wv2.CHOICE_MANUAL], [wv2.CHOICE_RECHECK, wv2.CHOICE_RECHECK])
    result, _ = run_flow(dialogs, [False, False, True], opened=opened)
    assert result is True
    assert opened == [wv2.DOWNLOAD_PAGE_URL]
    assert dialogs.manual_notes == [None, dialogs.text["not_detected"]]


def test_manual_back_returns_to_main_prompt():
    dialogs = FakeDialogs([wv2.CHOICE_MANUAL, wv2.CHOICE_AUTO], [wv2.CHOICE_BACK])
    result, _ = run_flow(dialogs, [False, True])
    assert result is True


def test_manual_exit_stops_startup():
    dialogs = FakeDialogs([wv2.CHOICE_MANUAL], [wv2.CHOICE_EXIT])
    result, _ = run_flow(dialogs, [False])
    assert result is False


def test_all_languages_have_same_keys():
    keys = set(wv2._TEXT["en"])
    for lang, table in wv2._TEXT.items():
        assert set(table) == keys, lang
