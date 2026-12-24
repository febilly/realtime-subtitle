import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import realtime_subtitle.outputs.overlay_window as overlay_window
from realtime_subtitle.outputs.overlay_window import OverlayWindow, SubtitleModel


def row(identifier, source, *, translation="", revision=1, order=0, final=False):
    return dict(id=identifier, source=source, translation=translation, revision=revision,
                order=order, source_language="zh", target_language="en",
                requires_translation=True, is_final=final)


def sources(model):
    return ["".join(t["text"] for t in s["original"])
            for b in model.build_blocks() for s in b["sentences"]]


def token(text):
    return dict(text=text, speaker="0", translation_status="original", is_final=True)


def test_local_rows_update_in_place_and_ignore_stale_revisions():
    model = SubtitleModel()
    model.apply_update({"local_segments": [row("a", "第一句。"), row("b", "第二句。", order=1)]})
    assert sources(model) == ["第一句。", "第二句。"]
    model.apply_update({"local_segments": [row("a", "第一句，", translation="First.", revision=3)]})
    model.apply_update({"local_segments": [row("a", "不能回来", revision=2)]})
    assert sources(model) == ["第一句，", "第二句。"]
    sentences = model.build_blocks()[0]["sentences"]
    assert [t["text"] for t in sentences[0]["translation"]] == ["First."]
    assert sentences[1]["translation"] == []


def test_local_removal_tombstone_reset_and_clear():
    model = SubtitleModel()
    model.apply_update({"local_segments": [row("a", "旧句")]})
    model.apply_update({"local_removed_segment_ids": ["a"], "local_segments": [row("a", "迟到", revision=8)]})
    assert sources(model) == []
    model.apply_update({"local_reset": True, "local_segments": [row("a", "新句")]})
    model.clear(preserve_existing=True)
    assert sources(model) == ["新句"]
    model.clear()
    assert sources(model) == []


def test_mixed_local_online_local_arrival_order():
    model = SubtitleModel()
    model.apply_update({"local_segments": [row("a", "本地先")]})
    model.apply_update({"final_tokens": [token("在线中间")]})
    model.apply_update({"local_segments": [row("b", "本地后", order=1)]})
    assert sources(model) == ["本地先", "在线中间", "本地后"]
    model.apply_update({"local_segments": [row("a", "本地先修订", revision=2)]})
    assert sources(model) == ["本地先修订", "在线中间", "本地后"]


def test_local_translation_does_not_clear_or_split_ordinary_live_sentence():
    model = SubtitleModel()
    model.apply_update({"local_segments": [row("a", "本地历史")]})
    model.apply_update({"final_tokens": [token("Hello ")], "non_final_tokens": [token("world")]})
    model.apply_update({"local_segments": [row("a", "本地历史", revision=2, translation="History")]})
    assert sources(model) == ["本地历史", "Hello world"]
    model.apply_update({"final_tokens": [token("world")], "non_final_tokens": []})
    assert sources(model) == ["本地历史", "Hello world"]


def test_new_split_is_inserted_between_existing_local_rows():
    model = SubtitleModel()
    model.apply_update({"local_segments": [row("a", "甲", order=0), row("c", "丙", order=2)]})
    model.apply_update({"local_segments": [row("b", "乙", order=1)]})
    assert sources(model) == ["甲", "乙", "丙"]


def test_split_updates_neighbor_order_in_the_same_frame_before_placing_new_row():
    model = SubtitleModel()
    model.apply_update({"local_segments": [row("a", "甲乙", order=0), row("c", "丙", order=1)]})
    model.apply_update({"final_tokens": [token("稍后在线")]})
    model.apply_update({"local_segments": [row("a", "甲", revision=2), row("b", "乙", order=1),
                                           row("c", "丙", order=2, revision=2)]})
    assert sources(model) == ["甲", "乙", "丙", "稍后在线"]


def test_history_trimming_keeps_live_rows_and_rejects_trimmed_rows():
    model = SubtitleModel()
    model.apply_update({"final_tokens": [token("旧在线")]})
    model.apply_update({"local_segments": [row("a", "旧本地", final=True), row("b", "当前", order=1)]})
    model.trim_final_tokens_to_recent_sentences(1)
    assert sources(model) == ["当前"]
    model.apply_update({"local_segments": [row("a", "迟到历史", final=True, revision=10)]})
    assert sources(model) == ["当前"]


def test_ordinary_only_stream_keeps_existing_sentence_behavior():
    model = SubtitleModel()
    model.apply_update({"final_tokens": [token("Hello ")], "non_final_tokens": [token("world")]})
    assert sources(model) == ["Hello world"]
    model.apply_update({"final_tokens": [token("world")], "non_final_tokens": []})
    assert sources(model) == ["Hello world"]


def test_native_window_renders_local_frames_without_generic_tokens(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    settings = overlay_window.QSettings(str(tmp_path / "overlay.ini"), overlay_window.QSettings.IniFormat)
    monkeypatch.setattr(overlay_window, "QSettings", lambda *args: settings)
    monkeypatch.setattr(OverlayWindow, "_init_ws", lambda self: None)
    monkeypatch.setattr(OverlayWindow, "_apply_windows_no_activate_style", lambda self: None)
    win = OverlayWindow("http://127.0.0.1:1")
    try:
        win.resize(900, 320)
        win.show()
        app.processEvents()
        win._on_message(json.dumps({"type": "update", "local_segments": [
            row("a", "第一句。"), row("b", "第二句。", order=1),
        ]}))
        assert "第一句。" in win.text.toPlainText()
        assert "第二句。" in win.text.toPlainText()
        assert "等待字幕" not in win.text.toPlainText()
        win._on_message(json.dumps({"type": "update", "local_segments": [
            row("a", "第一句，", translation="First sentence.", revision=2),
        ]}))
        assert win.text.toPlainText().count("First sentence.") == 1
        assert sources(win.model) == ["第一句，", "第二句。"]
    finally:
        win._hover_timer.stop()
        win.hide()
        win.deleteLater()
        app.processEvents()


def test_overlay_interleaves_local_listen_and_speak_chronologically_across_order_scales():
    for base_order in (0.0, 1798000000.0):
        model = SubtitleModel()
        model.apply_update({"local_segments": [row("local-1", "别人第一句", order=base_order, final=True)]})
        model.apply_update({"local_segments": [{
            "id": "speak:spk-1", "order": 1, "revision": 1, "source": "我第一句",
            "source_language": "zh", "translation": "My first", "target_language": "en",
            "is_final": False, "is_self": True,
        }]})
        model.apply_update({"local_segments": [row("local-2", "别人第二句", order=base_order + 0.0001, final=True)]})
        model.apply_update({"local_segments": [{
            "id": "speak:spk-1", "order": 1, "revision": 2, "source": "我第一句说完",
            "source_language": "zh", "translation": "My first done", "target_language": "en",
            "is_final": True, "is_self": True,
        }]})
        model.apply_update({"local_segments": [{
            "id": "speak:spk-2", "order": 2, "revision": 1, "source": "我第二句",
            "source_language": "zh", "translation": "", "target_language": "en",
            "is_final": True, "is_self": True, "requires_translation": False,
        }]})
        model.apply_update({"local_segments": [row("local-3", "别人第三句", order=base_order + 0.0002, final=True)]})

        assert sources(model) == [
            "别人第一句",
            "我第一句说完",
            "别人第二句",
            "我第二句",
            "别人第三句",
        ]

        # local_reset clears only Listen local rows, preserving Speak rows
        model.apply_update({
            "local_reset": True,
            "local_segments": [row("local-4", "重置后新句", order=base_order + 1.0, final=True)],
        })
        assert sources(model) == ["我第一句说完", "我第二句", "重置后新句"]


def test_overlay_delayed_translation_does_not_push_later_listen_above_speak():
    model = SubtitleModel()
    model.apply_update({
        "final_tokens": [
            {"text": "First other.", "speaker": "0", "translation_status": "original",
             "is_final": True, "llm_sentence_id": "g-1", "pair_by_id": True},
            {"is_separator": True, "is_final": True},
        ],
        "non_final_tokens": [],
    })
    # Delayed translation with no separator (Gemini Live Translate pattern)
    model.apply_update({
        "final_tokens": [
            {"text": "别人第一句。", "speaker": "0", "translation_status": "translation",
             "is_final": True, "llm_sentence_id": "g-1", "pair_by_id": True},
        ],
        "non_final_tokens": [],
    })
    model.apply_update({"local_segments": [{
        "id": "speak:spk-1", "revision": 1, "source": "我插话一",
        "source_language": "zh", "translation": "", "target_language": "en",
        "is_final": True, "is_self": True, "requires_translation": False,
    }]})
    model.apply_update({
        "final_tokens": [
            {"text": "Second other.", "speaker": "0", "translation_status": "original",
             "is_final": True, "llm_sentence_id": "g-2", "pair_by_id": True},
            {"is_separator": True, "is_final": True},
        ],
        "non_final_tokens": [],
    })
    model.apply_update({
        "final_tokens": [
            {"text": "别人第二句。", "speaker": "0", "translation_status": "translation",
             "is_final": True, "llm_sentence_id": "g-2", "pair_by_id": True},
        ],
        "non_final_tokens": [],
    })
    model.apply_update({"local_segments": [{
        "id": "speak:spk-2", "revision": 1, "source": "我插话二",
        "source_language": "zh", "translation": "", "target_language": "en",
        "is_final": True, "is_self": True, "requires_translation": False,
    }]})

    rendered = [
        (
            "".join(t["text"] for t in s["original"]),
            "".join(t["text"] for t in s["translation"]),
        )
        for b in model.build_blocks()
        for s in b["sentences"]
    ]
    assert rendered == [
        ("First other.", "别人第一句。"),
        ("我插话一", ""),
        ("Second other.", "别人第二句。"),
        ("我插话二", ""),
    ]


def test_overlay_same_ms_speak_updates_and_speak_only_overlay_do_not_drop_frames(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    settings = overlay_window.QSettings(str(tmp_path / "overlay2.ini"), overlay_window.QSettings.IniFormat)
    monkeypatch.setattr(overlay_window, "QSettings", lambda *args: settings)
    monkeypatch.setattr(OverlayWindow, "_init_ws", lambda self: None)
    monkeypatch.setattr(OverlayWindow, "_apply_windows_no_activate_style", lambda self: None)
    win = OverlayWindow("http://127.0.0.1:1")
    speak_win = overlay_window.SpeakOverlayWindow("http://127.0.0.1:1")
    try:
        win._on_message(json.dumps({
            "type": "speak_update", "utterance_id": "u1", "source": "草稿", "is_final": False,
        }))
        win._on_message(json.dumps({
            "type": "speak_update", "utterance_id": "u1", "source": "定稿", "translation": "Final", "is_final": True,
        }))
        assert sources(win.model) == ["定稿"]

        speak_win._on_message(json.dumps({
            "type": "speak_update", "utterance_id": "u2", "source": "独立窗口发言", "translation": "Solo", "is_final": True,
        }))
        assert sources(speak_win.model) == ["独立窗口发言"]
    finally:
        for w in (win, speak_win):
            w._hover_timer.stop()
            w.hide()
            w.deleteLater()
        app.processEvents()
