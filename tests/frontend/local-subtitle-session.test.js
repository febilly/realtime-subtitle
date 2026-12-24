const TokenStream = require('../../static/js/token-stream');
const RenderModel = require('../../static/js/render-model');
const RefineState = require('../../static/js/refine-state');
const SubtitleSession = require('../../static/js/subtitle-session');
const SubtitleFrameController = require('../../static/js/subtitle-frame-controller');
const { createPageHarness } = require('./helpers/page-harness');

function createSession() {
    return SubtitleSession.create({ TokenStream, RenderModel, RefineState });
}

function row(id, source, options = {}) {
    return {
        id,
        source,
        translation: options.translation || '',
        source_language: options.source_language || 'en',
        target_language: options.target_language || 'zh',
        order: options.order ?? 0,
        revision: options.revision ?? 1,
        is_final: options.is_final ?? false,
        requires_translation: options.requires_translation ?? true,
    };
}

function displayedSources(session) {
    const model = RenderModel.buildRenderModel({
        tokens: session.buildRenderTokens(),
        displayMode: 'original',
    });
    return model.sentences.map((sentence) => sentence.originalTokens
        .map((token) => token.text)
        .join(''));
}

describe('local subtitle row snapshots', () => {
    it('appends a new local run after intervening online content', () => {
        const session = createSession();
        session.applyUpdateFrame({ local_segments: [row('local-old', 'Local first', { order: 0 })] });
        session.applyUpdateFrame({ final_tokens: [{
            text: 'Online middle', is_final: true, speaker: '0', language: 'en',
            translation_status: 'original',
        }] });
        session.applyUpdateFrame({ local_segments: [row('local-new', 'Local last', { order: 1 })] });
        expect(displayedSources(session)).toEqual(['Local first', 'Online middle', 'Local last']);
    });

    it('does not split an ordinary live sentence because local history exists or receives a late translation', () => {
        const session = createSession();
        session.applyUpdateFrame({ local_segments: [row('history', 'Local history')] });
        session.applyUpdateFrame({ final_tokens: [{
            text: 'Hello ', is_final: true, speaker: '1', language: 'en',
            translation_status: 'original',
        }], non_final_tokens: [{
            text: 'world', is_final: false, speaker: '1', language: 'en',
            translation_status: 'original',
        }] });
        expect(displayedSources(session)).toEqual(['Local history', 'Hello world']);
        session.applyUpdateFrame({ local_segments: [row('history', 'Local history', {
            revision: 2, translation: '旧句迟到的翻译',
        })] });
        session.applyUpdateFrame({ final_tokens: [{
            text: 'world', is_final: true, speaker: '1', language: 'en',
            translation_status: 'original',
        }], non_final_tokens: [] });
        expect(displayedSources(session)).toEqual(['Local history', 'Hello world']);
    });

    it('places an online caption received after a local final row below that row', () => {
        const session = createSession();
        session.applyUpdateFrame({
            local_segments: [row('run-local', 'Local final', { is_final: true })],
        });
        session.applyUpdateFrame({
            final_tokens: [{
                text: 'Online later', is_final: true, speaker: '0', language: 'en',
                translation_status: 'original',
            }],
        });

        expect(displayedSources(session)).toEqual(['Local final', 'Online later']);
    });

    it('keeps ordinary-local-ordinary arrival order while local rows remain visible', () => {
        const session = createSession();
        session.applyUpdateFrame({
            final_tokens: [{
                text: 'Online first', is_final: true, speaker: '0', language: 'en',
                translation_status: 'original',
            }],
        });
        session.applyUpdateFrame({
            local_segments: [row('run-local', 'Local middle', { is_final: true })],
        });
        session.applyUpdateFrame({
            final_tokens: [{
                text: 'Online last', is_final: true, speaker: '0', language: 'en',
                translation_status: 'original',
            }],
        });

        expect(displayedSources(session)).toEqual([
            'Online first', 'Local middle', 'Online last',
        ]);
    });

    it('upserts stable rows in backend order and inserts a split before an existing suffix', () => {
        const session = createSession();
        session.applyUpdateFrame({
            type: 'update',
            local_segments: [
                row('run-a', 'First ', { order: 0 }),
                row('run-c', 'third', { order: 2 }),
            ],
        });
        const before = session.getDebugState().localSegments;
        const firstToken = before[0].originalToken;
        const firstSequence = firstToken._sequenceIndex;

        session.applyUpdateFrame({
            type: 'update',
            local_segments: [
                row('run-a', 'First revised ', { order: 0, revision: 2 }),
                row('run-b', 'second ', { order: 1 }),
            ],
        });

        const state = session.getDebugState();
        expect(state.localSegments.map((entry) => entry.id)).toEqual(['run-a', 'run-b', 'run-c']);
        expect(state.localSegments[0].originalToken).toBe(firstToken);
        expect(state.localSegments[0].originalToken).toMatchObject({
            text: 'First revised ',
            speaker: '0',
            _sequenceIndex: firstSequence,
        });
        const model = RenderModel.buildRenderModel({
            tokens: session.buildRenderTokens(),
            displayMode: 'both',
        });
        expect(model.sentences.map((sentence) => sentence.originalTokens.map((token) => token.text).join('')))
            .toEqual(['First revised ', 'second ', 'third']);
    });

    it('keeps local rows isolated from IPC token frames and tombstones removed rows', () => {
        const session = createSession();
        session.applyUpdateFrame({
            final_tokens: [{
                text: 'IPC text', is_final: true, speaker: '0', language: 'en',
                translation_status: 'original',
            }],
            local_segments: [row('run-local', 'Local row', { order: 0 })],
        });

        const model = RenderModel.buildRenderModel({
            tokens: session.buildRenderTokens(),
            displayMode: 'original',
        });
        expect(model.sentences.map((sentence) => sentence.originalTokens.map((token) => token.text).join('')))
            .toEqual(['IPC text', 'Local row']);

        session.applyUpdateFrame({
            non_final_tokens: [{
                text: 'IPC draft', is_final: false, speaker: '0', language: 'en',
                translation_status: 'original',
            }],
        });
        session.applyUpdateFrame({
            local_segments: [row('run-local', 'Revised local row', { revision: 2 })],
        });
        expect(session.getDebugState().currentNonFinalTokens).toMatchObject([
            { text: 'IPC draft' },
        ]);

        session.applyUpdateFrame({
            local_removed_segment_ids: ['run-local'],
            local_segments: [row('run-local', 'must not return', { revision: 2 })],
        });
        expect(session.getDebugState().localSegments).toEqual([]);

        session.applyUpdateFrame({ local_reset: true });
        session.applyUpdateFrame({ local_segments: [row('run-local', 'new run', { revision: 1 })] });
        expect(session.getDebugState().localSegments.map((entry) => entry.originalToken.text)).toEqual(['new run']);
    });

    it('forwards local row fields through the frame controller', () => {
        const session = createSession();
        const renderSubtitles = vi.fn();
        const controller = SubtitleFrameController.create({
            session,
            renderer: { invalidateAll: vi.fn() },
            renderSubtitles,
        });

        expect(controller.handle({
            type: 'update',
            local_segments: [row('run-1', 'Forwarded row', { translation: '已转写' })],
        })).toBe(true);
        expect(renderSubtitles).toHaveBeenCalledOnce();
        expect(session.getDebugState().localSegments[0]).toMatchObject({
            id: 'run-1', source: 'Forwarded row', translation: '已转写',
        });
    });

    it('keeps an unfinished Listen sentence growing above concurrent Speak speech without splitting it', () => {
        const session = createSession();
        // Other person starts speaking an unfinished sentence (no separator yet)
        session.applyUpdateFrame({
            final_tokens: [{
                text: '三角形の辺の長さがね、', is_final: true, speaker: '1', language: 'ja',
                translation_status: 'original',
            }],
            non_final_tokens: [{
                text: '三角形は', is_final: false, speaker: '1', language: 'ja',
                translation_status: 'original',
            }],
        });
        expect(displayedSources(session)).toEqual(['三角形の辺の長さがね、三角形は']);

        // User speaks concurrently: appears immediately at bottom, pushing the other person's sentence up
        session.applySpeakUpdate({
            utterance_id: 'spk-1',
            source: '好像是这样的。',
            source_language: 'zh',
            translation: 'そうみたいですね。',
            target_language: 'ja',
            is_final: true,
        });
        expect(displayedSources(session)).toEqual([
            '三角形の辺の長さがね、三角形は',
            '好像是这样的。',
        ]);

        // Other person continues and finishes their sentence: must keep growing ABOVE Speak, not split below it
        session.applyUpdateFrame({
            final_tokens: [
                {
                    text: '三角形はできないんだけど。', is_final: true, speaker: '1', language: 'ja',
                    translation_status: 'original',
                },
                { is_separator: true, is_final: true },
            ],
            non_final_tokens: [],
        });
        expect(displayedSources(session)).toEqual([
            '三角形の辺の長さがね、三角形はできないんだけど。',
            '好像是这样的。',
        ]);

        // Other person's NEXT sentence (after separator) appears cleanly BELOW Speak
        session.applyUpdateFrame({
            final_tokens: [{
                text: 'じゃ四角形の場合は', is_final: true, speaker: '1', language: 'ja',
                translation_status: 'original',
            }],
            non_final_tokens: [],
        });
        expect(displayedSources(session)).toEqual([
            '三角形の辺の長さがね、三角形はできないんだけど。',
            '好像是这样的。',
            'じゃ四角形の場合は',
        ]);
    });

    it('interleaves local Listen rows and Speak utterances chronologically regardless of backend order scale', () => {
        for (const baseOrder of [0, 1798000000.0]) {
            const session = createSession();
            session.applyUpdateFrame({
                local_segments: [row('local-1', '别人第一句', { order: baseOrder, is_final: true })],
            });
            session.applySpeakUpdate({
                utterance_id: 'spk-1',
                source: '我第一句',
                source_language: 'zh',
                translation: 'My first',
                target_language: 'en',
                is_final: false,
            });
            session.applyUpdateFrame({
                local_segments: [row('local-2', '别人第二句', { order: baseOrder + 0.0001, is_final: true })],
            });
            // In-place revision of first Speak utterance keeps its original chronological slot
            session.applySpeakUpdate({
                utterance_id: 'spk-1',
                source: '我第一句说完',
                source_language: 'zh',
                translation: 'My first finished',
                target_language: 'en',
                is_final: true,
            });
            session.applySpeakUpdate({
                utterance_id: 'spk-2',
                source: '我第二句',
                source_language: 'zh',
                is_final: true,
            });
            session.applyUpdateFrame({
                local_segments: [row('local-3', '别人第三句', { order: baseOrder + 0.0002, is_final: true })],
            });

            expect(displayedSources(session)).toEqual([
                '别人第一句',
                '我第一句说完',
                '别人第二句',
                '我第二句',
                '别人第三句',
            ]);

            // Listen local_reset must not wipe Speak history, and later Listen rows follow it
            session.applyUpdateFrame({
                local_reset: true,
                local_segments: [row('local-4', '重置后别人新句', { order: baseOrder + 1.0, is_final: true })],
            });
            expect(displayedSources(session)).toEqual([
                '我第一句说完',
                '我第二句',
                '重置后别人新句',
            ]);
        }
    });

    it('does not let delayed Gemini/Soniox translation tokens push later Listen sentences above Speak', () => {
        const session = createSession();
        // Listen sentence 1 source + separator (Gemini style)
        session.applyUpdateFrame({
            final_tokens: [
                {
                    text: 'First from other.', is_final: true, speaker: '0', language: 'en',
                    translation_status: 'original', llm_sentence_id: 'g-1', pair_by_id: true,
                },
                { is_separator: true, is_final: true, separator_type: 'punctuation' },
            ],
            non_final_tokens: [],
        });
        // Delayed translation for g-1 arrives with NO trailing separator
        session.applyUpdateFrame({
            final_tokens: [{
                text: '别人说的第一句。', is_final: true, speaker: '0', language: 'zh',
                translation_status: 'translation', llm_sentence_id: 'g-1', pair_by_id: true,
            }],
            non_final_tokens: [],
        });
        // User speaks two utterances
        session.applySpeakUpdate({
            utterance_id: 'spk-1',
            source: '我插话一',
            source_language: 'zh',
            is_final: true,
        });
        session.applySpeakUpdate({
            utterance_id: 'spk-2',
            source: '我插话二',
            source_language: 'zh',
            is_final: true,
        });
        // Listen sentence 2 arrives after Speak — must stay BELOW spk-1 and spk-2
        session.applyUpdateFrame({
            final_tokens: [
                {
                    text: 'Second from other.', is_final: true, speaker: '0', language: 'en',
                    translation_status: 'original', llm_sentence_id: 'g-2', pair_by_id: true,
                },
                { is_separator: true, is_final: true, separator_type: 'punctuation' },
            ],
            non_final_tokens: [],
        });
        session.applyUpdateFrame({
            final_tokens: [{
                text: '别人说的第二句。', is_final: true, speaker: '0', language: 'zh',
                translation_status: 'translation', llm_sentence_id: 'g-2', pair_by_id: true,
            }],
            non_final_tokens: [],
        });
        session.applySpeakUpdate({
            utterance_id: 'spk-3',
            source: '我插话三',
            source_language: 'zh',
            is_final: true,
        });

        const model = RenderModel.buildRenderModel({
            tokens: session.buildRenderTokens(),
            displayMode: 'both',
        });
        expect(model.sentences.map((s) => ({
            speaker: s.speaker,
            orig: s.originalTokens.map((t) => t.text).join(''),
            trans: s.translationTokens.map((t) => t.text).join(''),
        }))).toEqual([
            { speaker: '0', orig: 'First from other.', trans: '别人说的第一句。' },
            { speaker: '__self__', orig: '我插话一', trans: '' },
            { speaker: '__self__', orig: '我插话二', trans: '' },
            { speaker: '0', orig: 'Second from other.', trans: '别人说的第二句。' },
            { speaker: '__self__', orig: '我插话三', trans: '' },
        ]);
    });

    it('tracks open Listen positions per speaker and clears vanished non-final ghosts before Speak', () => {
        const session = createSession();
        // Speaker 1 starts an unfinished sentence
        session.applyUpdateFrame({
            final_tokens: [{
                text: 'Spk1 part1 ', is_final: true, speaker: '1', language: 'en',
                translation_status: 'original',
            }],
            non_final_tokens: [{
                text: 'ghost', is_final: false, speaker: '2', language: 'en',
                translation_status: 'original',
            }],
        });
        // Speaker 2 ghost non-final disappears without finalizing
        session.applyUpdateFrame({ non_final_tokens: [] });
        // User speaks
        session.applySpeakUpdate({
            utterance_id: 'spk-1',
            source: 'Me in middle',
            source_language: 'en',
            is_final: true,
        });
        // Speaker 2 starts a real sentence AFTER Speak -> must appear BELOW Speak
        session.applyUpdateFrame({
            final_tokens: [
                {
                    text: 'Spk2 after me.', is_final: true, speaker: '2', language: 'en',
                    translation_status: 'original',
                },
                { is_separator: true, is_final: true },
            ],
            non_final_tokens: [],
        });
        // Speaker 1 finishes the earlier sentence -> stays ABOVE Speak
        session.applyUpdateFrame({
            final_tokens: [
                {
                    text: 'part2.', is_final: true, speaker: '1', language: 'en',
                    translation_status: 'original',
                },
                { is_separator: true, is_final: true },
            ],
            non_final_tokens: [],
        });

        expect(displayedSources(session)).toEqual([
            'Spk1 part1 part2.',
            'Me in middle',
            'Spk2 after me.',
        ]);
    });
});

describe('local subtitle DOM updates', () => {
    const pages = [];

    afterEach(() => {
        while (pages.length) pages.pop().close();
    });

    it('updates a row in place rather than recreating its sentence block', async () => {
        const page = await createPageHarness();
        pages.push(page);
        await page.emitFrame({
            type: 'update',
            local_segments: [row('run-dom', 'Initial source', { translation: '初始译文' })],
        });
        const firstNode = page.document.querySelector('.sentence-block');
        expect(firstNode).not.toBeNull();

        await page.emitFrame({
            type: 'update',
            local_segments: [row('run-dom', 'Revised source', {
                translation: '修订译文', revision: 2,
            })],
        });

        expect(page.document.querySelector('.sentence-block')).toBe(firstNode);
        expect(page.html()).toContain('Revised source');
        expect(page.html()).toContain('修订译文');
    });
});
