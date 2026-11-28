from realtime_subtitle.streaming_translation.api.hymt2 import (
    HyMT2API,
    clean_index_output,
    index_translate_enabled,
    render_index_streamrevise_user,
    source_was_cut,
    stabilize_index_final,
    wrap_index_chat,
)


class _FakeIndexEngine:
    is_index = True

    def __init__(self):
        self.calls = []

    def generate(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        idx = len(self.calls)
        return f"译文{idx}", [100 + idx]


def _index_api():
    api = HyMT2API(backend="api")
    api.backend = "local"
    api._local_engine = _FakeIndexEngine()
    return api


def test_index_prompt_exact_format_and_noprev_srconly():
    api = _index_api()
    context = [
        {"source": "First sentence.", "target": "第一句。"},
        {"source": "Second sentence.", "target": ""},
    ]

    api.translate(
        "I think we should",
        source_language="en",
        target_language="zh-CN",
        context_pairs=context,
        is_partial=True,
    )
    api.translate(
        "I think we should meet tomorrow",
        source_language="en",
        target_language="zh-CN",
        context_pairs=context,
        is_partial=True,
    )
    api.translate(
        "I think we should meet tomorrow",
        source_language="en",
        target_language="zh-CN",
        context_pairs=context,
        is_partial=False,
    )

    assert len(api._local_engine.calls) == 3

    p0, kw0 = api._local_engine.calls[0]
    assert p0 == wrap_index_chat(
        "请将以下文本翻译为中文，直接输出翻译结果，不要进行任何解释。\n"
        "这是实时语音字幕翻译：结合上下文与上一版译文，尽量沿用仍然正确的前缀；"
        "进行中可输出半句且不猜后文，本句结束时补全结尾。\n\n"
        "【前文上下文】\nFirst sentence.\nSecond sentence.\n"
        "【状态】进行中\n"
        "【当前原文】\nI think we should"
    )
    assert kw0["draft"] is None
    assert "eos_penalty" not in kw0

    p1, kw1 = api._local_engine.calls[1]
    assert "【上一版原文】" not in p1
    assert "→" not in p1
    assert "【上一版译文】\n译文1\n【状态】进行中\n【当前原文】\nI think we should meet tomorrow" in p1
    assert kw1["draft"] == [101]
    assert "eos_penalty" not in kw1

    # Identical source on partial -> final MUST NOT short-circuit via _try_reuse_final.
    p2, kw2 = api._local_engine.calls[2]
    assert "【上一版译文】\n译文2\n【状态】本句结束\n【当前原文】\nI think we should meet tomorrow" in p2
    assert kw2["draft"] == [102]


def test_index_source_cut_still_resets_prev_translation():
    api = _index_api()
    api.translate(
        "That is a very long partial sentence with extra words",
        source_language="en",
        target_language="zh",
        is_partial=True,
    )
    api.translate(
        "That is a very long",
        source_language="en",
        target_language="zh",
        is_partial=False,
    )
    p1, kw1 = api._local_engine.calls[1]
    assert "【上一版译文】" not in p1
    assert kw1["draft"] is None


def test_clean_index_output():
    assert clean_index_output("<think>\n\n</think>\n\n你好世界。<|im_end|>") == "你好世界。"
    assert clean_index_output("\n\n译文：测试一下\n\n多余解释") == "测试一下"
    assert clean_index_output("Hello world<|im_start|>user") == "Hello world"


def test_index_toggle_env(monkeypatch):
    monkeypatch.setenv("LOCAL_MT_MODEL", "hymt2")
    assert index_translate_enabled() is False
    monkeypatch.setenv("LOCAL_MT_MODEL", "index")
    assert index_translate_enabled() is True
    assert index_translate_enabled("foo/Hy-MT2-1.8B.gguf") is False
    assert index_translate_enabled("foo/Index-Translate-2B-StreamRevise-r16.Q6_K.gguf") is True


def test_source_was_cut_long_line_tail_split():
    # Long line losing a 7-char tail clause (56/63 = 89% > 80%) must still reset prev_tgt.
    prev = "いろんな知識が得られるからいいよというふうに言われて、ぜひこれも習慣化したいなと思ってるので、まあ英語かける、まあ本を読む。"
    curr = "いろんな知識が得られるからいいよというふうに言われて、ぜひこれも習慣化したいなと思ってるので、まあ英語かける、"
    assert source_was_cut(prev, curr) is True
    # Normal growth or minor 1-2 char kana tweak must NOT trigger cut reset.
    assert source_was_cut("今回は世界的なベストセラーであるアトミックハビッツ。", "今回は世界的なベストセラーであるアトミックハビツ。") is False


def test_stabilize_index_final_blocks_cosmetic_jitter_but_keeps_tail_completion():
    # Pure cosmetic reorder on unchanged source -> preserve prev_tgt + transfer terminal punct.
    assert (
        stabilize_index_final(
            previous_source="今回は世界的なベストセラーであるアトミックハビツ。",
            previous_translation="这次是全球畅销书《Atomic Habits》",
            current_source="今回は世界的なベストセラーであるアトミックハビツ。",
            candidate_translation="这次是《Atomic Habits》这本全球畅销书。",
            context_unchanged=True,
        )
        == "这次是全球畅销书《Atomic Habits》。"
    )
    # Pure suffix append fixing dropped predicate -> allow!
    assert (
        stabilize_index_final(
            previous_source="今何かを変えたいと思って努力されている方の参考になると嬉しいです。",
            previous_translation="希望这能成为正在努力改变现状之人的参考",
            current_source="今何かを変えたいと思って努力されている方の参考になると嬉しいです。",
            candidate_translation="希望这能成为正在努力改变现状之人的参考，我会很开心的。",
            context_unchanged=True,
        )
        == "希望这能成为正在努力改变现状之人的参考，我会很开心的。"
    )
    # Source actually changed -> allow free revision!
    assert (
        stabilize_index_final(
            previous_source="今何かを変えたいと思って",
            previous_translation="我现在想改变点什么",
            current_source="今何かを変えたいと思って努力しています。",
            candidate_translation="为了改变现状，我现在正在努力。",
            context_unchanged=True,
        )
        == "为了改变现状，我现在正在努力。"
    )
