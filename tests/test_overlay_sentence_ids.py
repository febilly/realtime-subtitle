"""The Qt / SteamVR overlays place translated text by llm_sentence_id, like
static/js/render-model.js, so a translation that is still streaming keeps
filling its own row while the next source sentence already shows below it."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from realtime_subtitle.outputs.overlay_window import SubtitleModel


def original(text, sentence_id, **extra):
    return {"text": text, "is_final": True, "speaker": "1", "language": "ja",
            "translation_status": "original", "llm_sentence_id": sentence_id, **extra}


def translation(text, sentence_id, **extra):
    return {"text": text, "is_final": True, "speaker": "1", "language": "zh",
            "translation_status": "translation", "llm_sentence_id": sentence_id, **extra}


SEPARATOR = {"is_separator": True, "is_final": True, "separator_type": "punctuation"}


def rows(model):
    return [
        ("".join(t["text"] for t in sentence["original"]),
         "".join(t["text"] for t in sentence["translation"]))
        for block in model.build_blocks()
        for sentence in block["sentences"]
    ]


def test_late_translation_fills_its_own_row_after_the_next_source_started():
    model = SubtitleModel()
    model.apply_update({"final_tokens": [
        original("説明したかった。", "g-1"), SEPARATOR,
        original("こういう", "g-2"),
        translation("我无论如何都想解释一下。", "g-1", pair_by_id=True),
        original("ことですね。", "g-2"), SEPARATOR,
        translation("就是这么回事。", "g-2", pair_by_id=True),
    ]})
    assert rows(model) == [
        ("説明したかった。", "我无论如何都想解释一下。"),
        ("こういうことですね。", "就是这么回事。"),
    ]


def test_translation_without_a_matching_row_goes_to_the_latest_row():
    model = SubtitleModel()
    model.apply_update({"final_tokens": [
        original("First.", "a"), SEPARATOR, original("Second", "b"),
        translation("第二", "c"),
    ]})
    assert rows(model) == [("First.", ""), ("Second", "第二")]


def test_stale_id_does_not_funnel_later_turns_into_a_finished_row():
    """Soniox ids can lag display boundaries: a finished row keeps its
    translation and later text with its stale id stays on the latest row,
    unless the backend marked the id as intended (pair_by_id)."""
    tokens = [
        original("First.", "old"), translation("第一句。", "old"), SEPARATOR,
        original("Second.", "new"),
    ]
    model = SubtitleModel()
    model.apply_update({"final_tokens": tokens + [translation("第二句。", "old")]})
    assert rows(model) == [("First.", "第一句。"), ("Second.", "第二句。")]

    model = SubtitleModel()
    model.apply_update({"final_tokens": tokens + [translation("补充。", "old", pair_by_id=True)]})
    assert rows(model) == [("First.", "第一句。补充。"), ("Second.", "")]


def test_realign_translations_moves_translation_without_disturbing_sources():
    model = SubtitleModel()
    model.apply_update({"final_tokens": [
        original("That much.", "g-1"), SEPARATOR,
        original("Instead, use this time to practice.", "g-2"), SEPARATOR,
        translation("相反，利用这段时间来练习。", "g-1", pair_by_id=True),
    ]})
    assert rows(model) == [
        ("That much.", "相反，利用这段时间来练习。"),
        ("Instead, use this time to practice.", ""),
    ]

    assert model.realign_translations([
        {"sentence_id": "g-1", "translation_tokens": []},
        {
            "sentence_id": "g-2",
            "translation_tokens": [translation("相反，利用这段时间来练习。", "g-2", pair_by_id=True)],
        },
    ]) is True
    assert rows(model) == [
        ("That much.", ""),
        ("Instead, use this time to practice.", "相反，利用这段时间来练习。"),
    ]


def test_realign_translations_ignores_unknown_sentence_ids_and_local_only_models():
    model = SubtitleModel()
    model.apply_update({
        "local_segments": [{
            "id": "spk-1",
            "order": 1,
            "revision": 1,
            "source": "My own speech.",
            "translation": "我自己的发言。",
            "source_language": "en",
            "target_language": "zh",
            "is_final": True,
        }],
    })
    assert model.realign_translations([
        {
            "sentence_id": "g-99",
            "translation_tokens": [translation("不该混进来的听译。", "g-99", pair_by_id=True)],
        },
    ]) is False
    assert rows(model) == [("My own speech.", "我自己的发言。")]
