"""Unit tests for windowed monotonic DP alignment of Gemini Live Translate."""

import realtime_subtitle.text.gemini_alignment as align


def _row(text, *, closed=True, start_seq=1, end_seq=1, start_at=100.0, end_at=100.5, expects=True):
    return {
        "text": text,
        "source_closed": closed,
        "expects_translation": expects,
        "translation_closed": False,
        "start_seq": start_seq,
        "end_seq": end_seq,
        "start_at": start_at,
        "end_at": end_at,
    }


def _unit(text, *, closed=True, start_seq=2, end_seq=2, start_at=101.0, end_at=101.5):
    return {
        "text": text,
        "closed": closed,
        "start_seq": start_seq,
        "end_seq": end_seq,
        "start_at": start_at,
        "end_at": end_at,
    }


def test_semantic_weight_normalizes_across_scripts():
    en_w = align.semantic_weight("Instead, it's better to use this time to practice listening.")
    zh_w = align.semantic_weight("相反，最好利用这段时间来练习听力。")
    ja_w = align.semantic_weight("いつだってウェルカムです。")
    zh_ja_w = align.semantic_weight("随时欢迎。")

    assert 0.6 <= zh_w / en_w <= 1.5
    assert 0.5 <= zh_ja_w / ja_w <= 1.5


def test_dp_skips_short_absorbed_row_instead_of_shifting_long_translation():
    rows = [
        _row("That much.", closed=True, start_seq=1, end_seq=1, start_at=10.0, end_at=10.3),
        _row(
            "Instead, it's better to use this time to improve your listening skills and speak more.",
            closed=True, start_seq=2, end_seq=5, start_at=10.5, end_at=14.0,
        ),
        _row("That is much more helpful.", closed=True, start_seq=6, end_seq=7, start_at=14.2, end_at=15.0),
    ]
    units = [
        _unit(
            "相反，最好利用这段时间来提高你的听力技能并多说英语。",
            closed=True, start_seq=3, end_seq=6, start_at=11.0, end_at=14.3,
        ),
        _unit("这更有帮助。", closed=True, start_seq=7, end_seq=8, start_at=14.6, end_at=15.3),
    ]
    # Wrong initial assignment put U0 onto row 0 and U1 onto row 1.
    wrong_owners = [0, 1]
    _, best = align.solve_alignment_dp(rows, units, wrong_owners)
    assert [best[0], best[1]] == [1, 2]
    assert (
        align.eval_assignment_cost(rows, units, wrong_owners)
        - align.eval_assignment_cost(rows, units, [1, 2])
        >= align.REALIGN_HYSTERESIS
    )


def test_dp_uses_wall_clock_lag_to_break_stale_row_attachment():
    rows = [
        _row("Okay then.", closed=True, start_seq=1, end_seq=1, start_at=10.0, end_at=10.4),
        _row("Let us begin the test now.", closed=True, start_seq=2, end_seq=3, start_at=16.0, end_at=17.5),
    ]
    # Translation arrived 6 seconds after row 0 ended, right beside row 1.
    units = [
        _unit("我们现在开始测试吧。", closed=True, start_seq=3, end_seq=4, start_at=16.6, end_at=17.9),
    ]
    _, best = align.solve_alignment_dp(rows, units, [0])
    assert best == {0: 1}


def test_dp_reclaims_streaming_translation_for_active_long_sentence():
    rows = [
        _row("I see what you mean.", closed=True, start_seq=1, end_seq=2, start_at=10.0, end_at=11.0),
        _row(
            "When you keep speaking for a long time without stopping, the translation streams alongside this sentence",
            closed=False, start_seq=3, end_seq=10, start_at=11.3, end_at=16.0,
        ),
    ]
    units = [
        _unit(
            "当你长时间不停地说话时，译文会跟着这一句持续流式输出",
            closed=False, start_seq=4, end_seq=11, start_at=11.9, end_at=16.3,
        ),
    ]
    _, best = align.solve_alignment_dp(rows, units, [0])
    assert best == {0: 1}
    assert (
        align.eval_assignment_cost(rows, units, [0])
        - align.eval_assignment_cost(rows, units, [1])
        >= align.REALIGN_HYSTERESIS
    )


def test_dp_normal_2s_lag_on_rapid_short_sentences_causes_no_false_skip():
    rows = [
        _row("Yes.", closed=True, start_seq=1, end_seq=1, start_at=10.0, end_at=10.2),
        _row("Right.", closed=True, start_seq=2, end_seq=2, start_at=10.4, end_at=10.6),
        _row("Got it.", closed=True, start_seq=3, end_seq=3, start_at=10.8, end_at=11.0),
    ]
    units = [
        _unit("是的。", closed=True, start_seq=4, end_seq=4, start_at=12.0, end_at=12.1),
        _unit("没错。", closed=True, start_seq=5, end_seq=5, start_at=12.3, end_at=12.4),
        _unit("明白了。", closed=True, start_seq=6, end_seq=6, start_at=12.6, end_at=12.7),
    ]
    _, best = align.solve_alignment_dp(rows, units, [0, 1, 2])
    assert [best[0], best[1], best[2]] == [0, 1, 2]


def test_dp_anchors_align_numbers_and_han_characters():
    rows = [
        _row("はい。", closed=True, start_seq=1, end_seq=1, start_at=10.0, end_at=10.2),
        _row("え、49週間ですね。", closed=True, start_seq=2, end_seq=3, start_at=10.5, end_at=11.5),
    ]
    units = [
        _unit("呃，是49周呢。", closed=True, start_seq=3, end_seq=4, start_at=10.9, end_at=11.8),
    ]
    _, best = align.solve_alignment_dp(rows, units, [0])
    assert best == {0: 1}


def test_is_draft_mismatched_flags_severe_length_or_score_mismatch():
    assert align.is_draft_mismatched("That much.", "相反，最好利用这段时间来提高你的听力技能，或者也许有更多的机会去真正说英语。")
    assert not align.is_draft_mismatched("Hello world.", "你好世界。")
    assert not align.is_draft_mismatched("Thank you.", "谢谢。")
    assert align.is_draft_mismatched("Same length A.", "长度差不多。", pair_score=2.5)


def test_row_accepts_translation_distinguishes_settled_from_untranslated():
    settled_row = {
        **_row("First sentence.", closed=True),
        "translation": [{"text": "第一句。"}],
        "settled": True,
        "translation_closed": True,
        "untranslated_closed": False,
    }
    untranslated_row = {
        **_row("Uh.", closed=True),
        "translation": [],
        "settled": False,
        "translation_closed": True,
        "untranslated_closed": True,
    }
    assert align.row_accepts_translation(settled_row) is True
    assert align.row_accepts_translation(untranslated_row) is False


def test_dp_rejects_lag_driven_source_merge_when_first_row_already_fits():
    """Normal translation lag on row 0 must not cause row 0 to absorb row 1
    into a 2-to-1 block when unit 0 already matches row 0 in length."""
    rows = [
        _row(
            "When the signal changes right before the intersection, drivers often hesitate about what to do next.",
            closed=True, start_seq=1, end_seq=6, start_at=10.0, end_at=12.0,
        ),
        _row(
            "And the group was split.",
            closed=True, start_seq=7, end_seq=8, start_at=12.4, end_at=13.0,
        ),
        _row(
            "Half chose to brake and half sped up.",
            closed=True, start_seq=9, end_seq=11, start_at=13.4, end_at=14.4,
        ),
    ]
    units = [
        _unit(
            "当信号灯在路口前突然变化时，司机们往往会犹豫下一步该怎么做。",
            closed=True, start_seq=5, end_seq=13, start_at=11.5, end_at=14.8,
        ),
        _unit(
            "而且大家意见完全分歧。",
            closed=True, start_seq=14, end_seq=15, start_at=15.1, end_at=15.5,
        ),
    ]
    assert align._is_valid_source_merge(rows[:2], units[:1]) is False
    _, best = align.solve_alignment_dp(rows, units, [0, 1])
    assert [best[0], best[1]] == [0, 1]


def test_translation_period_advances_second_unit_to_next_source_row():
    """Once row 0 is closed and already matched by a punctuated translation,
    a second translated sentence must advance to waiting row 1 instead of
    piling onto row 0."""
    rows = [
        _row("The plan was completely split.", closed=True, start_seq=1, end_seq=2, start_at=10.0, end_at=11.0),
        _row("Half voted yes and half voted no.", closed=True, start_seq=3, end_seq=4, start_at=11.3, end_at=12.3),
    ]
    units = [
        _unit("这个计划完全产生了分歧。", closed=True, start_seq=2, end_seq=4, start_at=10.8, end_at=11.8),
        _unit("一半人投赞成，一半人投反对。", closed=True, start_seq=5, end_seq=6, start_at=12.1, end_at=13.0),
    ]
    assert align._is_valid_translation_split(rows, 0, units) is False
    assert align.choose_initial_owner(rows, units, [0, None]) == 1
    _, best = align.solve_alignment_dp(rows, units, [0, 0])
    assert [best[0], best[1]] == [0, 1]
