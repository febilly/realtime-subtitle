const RenderModel = require('../../static/js/render-model');

function original(text, overrides = {}) {
    return {
        text,
        is_final: true,
        speaker: '1',
        language: 'en',
        translation_status: 'original',
        ...overrides,
    };
}

function translation(text, overrides = {}) {
    return original(text, {
        language: 'zh',
        source_language: 'en',
        translation_status: 'translation',
        ...overrides,
    });
}

function separator(overrides = {}) {
    return {
        is_separator: true,
        is_final: true,
        ...overrides,
    };
}

describe('RenderModel sentence construction', () => {
    it('keeps a mixed-language original with one LLM id in one sentence', () => {
        const tokens = [
            original('Say ', { llm_sentence_id: 'same', _sequenceIndex: 4 }),
            original('大丈夫。', { language: 'ja', llm_sentence_id: 'same', _sequenceIndex: 5 }),
        ];

        const model = RenderModel.buildRenderModel({ tokens });

        expect(model.sentences).toHaveLength(1);
        expect(model.sentences[0].originalTokens).toEqual(tokens);
        expect(model.sentences[0].llmSentenceId).toBe('same');
        expect(model.sentences[0].renderKey).toBe('sent-4');
    });

    it('splits a language change carrying a different LLM id', () => {
        const model = RenderModel.buildRenderModel({
            tokens: [
                original('English', { llm_sentence_id: 'one' }),
                original('日本語', { language: 'ja', llm_sentence_id: 'two' }),
            ],
        });

        expect(model.sentences.map((sentence) => sentence.llmSentenceId)).toEqual(['one', 'two']);
        expect(model.sentences.map((sentence) => sentence.originalLang)).toEqual(['en', 'ja']);
    });

    it('keeps the old no-id non-final language-change split', () => {
        const model = RenderModel.buildRenderModel({
            tokens: [
                original('live ', { is_final: false }),
                original('字幕', { is_final: false, language: 'ja' }),
            ],
        });

        expect(model.sentences).toHaveLength(2);
        expect(model.sentences.map((sentence) => sentence.llmSentenceId)).toEqual([null, null]);
    });

    it('reattaches a late translation to the earlier sentence by id', () => {
        const first = original('First.', { llm_sentence_id: 'first' });
        const second = original('Second.', { llm_sentence_id: 'second' });
        const late = translation('第一句。', { llm_sentence_id: 'first' });
        const model = RenderModel.buildRenderModel({
            tokens: [first, separator(), second, late],
        });

        expect(model.sentences).toHaveLength(2);
        expect(model.sentences[0].translationTokens).toEqual([late]);
        expect(model.sentences[1].translationTokens).toEqual([]);
    });

    it('does not funnel later turns into a completed row when translations carry its stale id', () => {
        const tokens = [
            original('First.', { speaker: '2', llm_sentence_id: 'old' }),
            translation('第一句。', { speaker: '2', llm_sentence_id: 'old' }),
            separator(),
        ];
        for (let turn = 2; turn <= 4; turn += 1) {
            tokens.push(
                original('Other speaker.', { llm_sentence_id: `other-${turn}` }),
                translation('另一位说话人。', { llm_sentence_id: `other-${turn}` }),
                separator(),
                original(`Turn ${turn}.`, { speaker: '2', llm_sentence_id: `turn-${turn}` }),
                translation(`第${turn}`, { speaker: '2', llm_sentence_id: 'old' }),
                translation('句。', { speaker: '2', llm_sentence_id: 'old' }),
                separator(),
            );
        }
        const rows = RenderModel.buildSentences(tokens).filter((row) => row.speaker === '2');

        expect(rows.map((row) => row.translationTokens.map((token) => token.text).join('')))
            .toEqual(['第一句。', '第2句。', '第3句。', '第4句。']);
        expect(rows.map((row) => row.llmSentenceId)).toEqual(['old', 'turn-2', 'turn-3', 'turn-4']);
    });

    it('places a pair_by_id translation in its own finished row (Gemini)', () => {
        const rows = RenderModel.buildSentences([
            original('First.', { llm_sentence_id: 'g-1' }),
            translation('第一句。', { llm_sentence_id: 'g-1', pair_by_id: true }),
            separator(),
            original('Second.', { llm_sentence_id: 'g-2' }),
            translation('补充。', { llm_sentence_id: 'g-1', pair_by_id: true }),
        ]);

        expect(rows.map((row) => row.translationTokens.map((token) => token.text).join('')))
            .toEqual(['第一句。补充。', '']);
    });

    it('keeps a delayed unfinished translation with its original row', () => {
        const firstPart = translation('第一', { llm_sentence_id: 'first' });
        const lastPart = translation('句。', { llm_sentence_id: 'first' });
        const rows = RenderModel.buildSentences([
            original('First.', { llm_sentence_id: 'first' }), firstPart, separator(),
            original('Second.', { llm_sentence_id: 'second' }), lastPart,
        ]);

        expect(rows[0].translationTokens).toEqual([firstPart, lastPart]);
        expect(rows[1].translationTokens).toEqual([]);
    });

    it('does not redirect an old translation tail into an already translated newer row', () => {
        const tail = translation('补充。', { llm_sentence_id: 'first' });
        const rows = RenderModel.buildSentences([
            original('First.', { llm_sentence_id: 'first' }),
            translation('第一句。', { llm_sentence_id: 'first' }), separator(),
            original('Second.', { llm_sentence_id: 'second' }),
            translation('第二句。', { llm_sentence_id: 'second' }), tail,
        ]);

        expect(rows[0].translationTokens.at(-1)).toBe(tail);
        expect(rows[1].translationTokens.map((token) => token.text)).toEqual(['第二句。']);
    });

    it('groups adjacent sentences into speaker blocks and splits on speaker change', () => {
        const model = RenderModel.buildRenderModel({
            tokens: [
                original('one', { speaker: '1' }),
                separator(),
                original('two', { speaker: '1' }),
                separator(),
                original('three', { speaker: '2' }),
            ],
        });

        expect(model.speakerBlocks).toHaveLength(2);
        expect(model.speakerBlocks.map((block) => block.speaker)).toEqual(['1', '2']);
        expect(model.speakerBlocks[0].sentences).toHaveLength(2);
    });

    it('does not create sentences or empty blocks from separators', () => {
        const model = RenderModel.buildRenderModel({
            tokens: [separator(), separator()],
        });

        expect(model.sentences).toEqual([]);
        expect(model.speakerBlocks).toEqual([]);
    });

    it('filters a translation-only sentence from original-only display without creating an empty block', () => {
        const model = RenderModel.buildRenderModel({
            tokens: [translation('只有译文', { speaker: '2', llm_sentence_id: 'translation-only' })],
            displayMode: 'original',
        });

        expect(model.sentences).toHaveLength(1);
        expect(model.sentences[0].isTranslationOnly).toBe(true);
        expect(model.speakerBlocks).toEqual([]);
    });

    it('exposes the fields required by the display layer with distinct ids', () => {
        const source = original('Hello.', {
            llm_sentence_id: 17,
            _sequenceIndex: 9,
        });
        const target = translation('你好。', { llm_sentence_id: 17 });
        const model = RenderModel.buildRenderModel({
            tokens: [source, target, separator()],
        });
        const sentence = model.sentences[0];

        expect(sentence).toMatchObject({
            speaker: '1',
            llmSentenceId: '17',
            renderKey: 'sent-9',
            originalLang: 'en',
            translationLang: 'zh',
            requiresTranslation: true,
            isTranslationOnly: false,
            isClosed: true,
            hasFakeTranslation: false,
        });
        expect(sentence).not.toHaveProperty('sentenceId');
        expect(sentence.originalTokens).toEqual([source]);
        expect(sentence.translationTokens).toEqual([target]);
        expect(model).toMatchObject({ showOriginal: true, showTranslation: true });
    });

    it('forces original visibility when translation display is suppressed', () => {
        const model = RenderModel.buildRenderModel({
            tokens: [original('source')],
            displayMode: 'translation',
            suppressTranslationDisplay: true,
        });

        expect(model.showOriginal).toBe(true);
        expect(model.showTranslation).toBe(false);
        expect(model.speakerBlocks).toHaveLength(1);
    });
});

describe('RenderModel speculative token stream', () => {
    it('inserts a speculative separator after an ordinary completed sentence', () => {
        const first = original('Done.', { is_final: false });
        const second = original(' Next', { is_final: false });
        const tokens = RenderModel.buildRenderTokens({
            currentNonFinalTokens: [first, second],
        });

        expect(tokens).toEqual([
            first,
            { is_separator: true, is_final: false, separator_type: 'speculative' },
            second,
        ]);
    });

    it('does not predict a break the backend will wait on for translation', () => {
        const values = [
            original('Done.', { is_final: false, awaits_translation: true }),
            original(' Next', { is_final: false, awaits_translation: true }),
        ];
        expect(RenderModel.buildRenderTokens({ currentNonFinalTokens: values })).toEqual(values);
    });

    it('splits after a period on a fragmented word suffix using full context', () => {
        const first = original(' her', { is_final: false });
        const suffix = original('e.', { is_final: false });
        const next = original(' So', { is_final: false });
        const tokens = RenderModel.buildRenderTokens({
            currentNonFinalTokens: [first, suffix, next],
        });

        expect(tokens).toEqual([
            first,
            suffix,
            { is_separator: true, is_final: false, separator_type: 'speculative' },
            next,
        ]);
    });

    it.each([
        ['Hello Mr.', ' Smith'],
        ['Hello Mr', '.', ' Smith'],
        ['Hello M', 'r.', ' Smith'],
        ['At 9 A.', 'M.', ' today'],
        ['At 3 P', '.', 'M', '.', ' today'],
    ])('keeps streamed titles and times together: %j', (...parts) => {
        const values = parts.map((text) => original(text, { is_final: false }));
        expect(RenderModel.buildRenderTokens({ currentNonFinalTokens: values })).toEqual(values);
    });

    it('keeps a streamed e.g. abbreviation together', () => {
        const values = [
            original('For e.', { is_final: false }),
            original('g.', { is_final: false }),
            original(' example', { is_final: false }),
        ];
        const tokens = RenderModel.buildRenderTokens({ currentNonFinalTokens: values });

        expect(tokens).toEqual(values);
    });

    it.each([
        ['せっかくS.', 'N.', 'S.', '使うなら'],
        ['せっかくs', '.', 'n', '.', 's', '.', '使うなら'],
        ['せっかくS.', 'N.S.使うなら'],
    ])('keeps dotted initials together across final/non-final boundaries: %j', (...parts) => {
        for (let finalized = 0; finalized <= parts.length; finalized += 1) {
            const finals = parts.slice(0, finalized).map((text) => original(text));
            const draft = parts.slice(finalized).map((text) => original(text, { is_final: false }));
            expect(RenderModel.buildRenderTokens({
                allFinalTokens: finals,
                currentNonFinalTokens: draft,
            })).toEqual([...finals, ...draft]);
        }
    });

    it('keeps a decimal together when the fractional token has leading whitespace', () => {
        const values = [
            original('误差从21%降到7.', { is_final: false, language: 'zh' }),
            original(' 2%，', { is_final: false, language: 'zh' }),
            original('也就是之前的一个门槛', { is_final: false, language: 'zh' }),
        ];
        const tokens = RenderModel.buildRenderTokens({ currentNonFinalTokens: values });

        expect(tokens).toEqual(values);
        expect(tokens.some((token) => token.is_separator)).toBe(false);
    });

    it('keeps a decimal together when the period is a standalone token', () => {
        const values = [
            original('Monthly revenue grew by 5', { is_final: false, language: 'en' }),
            original('.', { is_final: false, language: 'en' }),
            original('3% points.', { is_final: false, language: 'en' }),
        ];
        const tokens = RenderModel.buildRenderTokens({ currentNonFinalTokens: values });

        expect(tokens).toEqual(values);
        expect(tokens.some((token) => token.is_separator)).toBe(false);
    });

    it('does not split punctuation inside an opener from an earlier token', () => {
        const values = [
            original('「だめ、', { is_final: false, language: 'ja' }),
            original('だめ。', { is_final: false, language: 'ja' }),
            original('それ、スズメバチ」', { is_final: false, language: 'ja' }),
        ];
        const tokens = RenderModel.buildRenderTokens({ currentNonFinalTokens: values });

        expect(tokens).toEqual(values);
        expect(tokens.some((token) => token.is_separator)).toBe(false);
    });

    it('carries open-quote context forward from the finalized tail', () => {
        const finalized = original('「まだ', { language: 'ja' });
        const values = [
            original('途中。', { is_final: false, language: 'ja' }),
            original('続く」', { is_final: false, language: 'ja' }),
        ];
        const tokens = RenderModel.buildRenderTokens({
            allFinalTokens: [finalized],
            currentNonFinalTokens: values,
        });

        expect(tokens).toEqual([finalized, ...values]);
    });

    // Live 2026-10-12: the backend cuts after a standalone closing quote, so
    // the preview has to as well or the next sentence sits on the quote's line.
    it.each([
        ['ASCII', [' doing here.', '"', ' They'], 'en'],
        ['corner bracket', [' 「いいえ、野菜です。', '」', ' But'], 'ja'],
    ])('splits after a standalone %s closing quote', (_label, parts, language) => {
        const [sentence, quote, next] = parts.map(
            (text) => original(text, { is_final: false, language }),
        );
        const tokens = RenderModel.buildRenderTokens({
            currentNonFinalTokens: [sentence, quote, next],
        });

        expect(tokens).toEqual([
            sentence,
            quote,
            { is_separator: true, is_final: false, separator_type: 'speculative' },
            next,
        ]);
    });

    it('splits after a standalone closing quote whose sentence is already final', () => {
        const finalized = original(' by the gallon.');
        const quote = original('"', { is_final: false });
        const next = original(' Many', { is_final: false });
        const tokens = RenderModel.buildRenderTokens({
            allFinalTokens: [finalized],
            currentNonFinalTokens: [quote, next],
        });

        expect(tokens).toEqual([
            finalized,
            quote,
            { is_separator: true, is_final: false, separator_type: 'speculative' },
            next,
        ]);
    });

    it.each([
        [['He said "no', '"', ' more']],
        [['Wait...', '"', ' more']],
    ])('does not split after a closing quote without a sentence end: %j', (parts) => {
        const values = parts.map((text) => original(text, { is_final: false }));
        expect(RenderModel.buildRenderTokens({ currentNonFinalTokens: values })).toEqual(values);
    });

    it('does not split a streamed ASCII ellipsis dot run', () => {
        const values = [
            original('.', { is_final: false }),
            original('..', { is_final: false }),
            original(' still speaking', { is_final: false }),
        ];
        const tokens = RenderModel.buildRenderTokens({ currentNonFinalTokens: values });

        expect(tokens).toEqual(values);
        expect(tokens.some((token) => token.is_separator)).toBe(false);
    });

    it('does not split a unicode ellipsis or a punctuation-plus-ellipsis run', () => {
        const values = [
            original('等等。', { is_final: false }),
            original('…', { is_final: false }),
            original('好', { is_final: false }),
        ];
        const tokens = RenderModel.buildRenderTokens({ currentNonFinalTokens: values });

        expect(tokens).toEqual(values);
    });

    it('does not add speculative separators when the non-final tail contains translation', () => {
        const values = [
            original('Done.', { is_final: false }),
            translation('完成。', { is_final: false }),
            original('Next', { is_final: false }),
        ];
        expect(RenderModel.buildRenderTokens({ currentNonFinalTokens: values })).toEqual(values);
    });
});
