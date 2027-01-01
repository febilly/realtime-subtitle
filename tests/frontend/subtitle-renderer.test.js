const { JSDOM } = require('jsdom');
const RenderHtml = require('../../static/js/render-html');
const RenderModel = require('../../static/js/render-model');
const Segmentation = require('../../static/js/segmentation');
const SubtitleRenderer = require('../../static/js/subtitle-renderer');

const pages = [];

function original(text, overrides = {}) {
    return {
        text,
        is_final: true,
        speaker: '1',
        language: 'en',
        translation_status: 'original',
        llm_sentence_id: 'sentence-1',
        _sequenceIndex: 0,
        ...overrides,
    };
}

function translation(text, overrides = {}) {
    return {
        text,
        is_final: true,
        speaker: '1',
        language: 'zh',
        source_language: 'en',
        translation_status: 'translation',
        llm_sentence_id: 'sentence-1',
        _sequenceIndex: 1,
        ...overrides,
    };
}

function createHarness(options = {}) {
    const dom = new JSDOM('<!doctype html><body><main id="subtitles"></main></body>');
    pages.push(dom);
    const document = dom.window.document;
    const container = document.getElementById('subtitles');
    container.innerHTML = options.containerHtml || '';

    let tokens = options.tokens || [];
    const view = {
        displayMode: 'both',
        suppressTranslationDisplay: false,
        translateMode: false,
        translationUiMode: 'fast',
        llmRefineDiffMode: 'off',
        currentTranslationTargetLang: '',
        furiganaEnabled: false,
        speakerDiarizationEnabled: true,
        hideSpeakerLabels: false,
        ...(options.view || {}),
    };
    const capturedScrollState = { wasAtBottom: false, scrollTop: 37 };
    const scroll = {
        capture: vi.fn(() => capturedScrollState),
        reset: vi.fn(),
        restoreAfterEmpty: vi.fn(),
        completeRender: vi.fn(),
    };
    const state = {
        refined: new Map(),
        overrides: new Map(),
        confirmed: new Set(),
        translationLanguages: new Map(),
        speculative: new Map(),
        pending: new Map(),
        llmTranslateHideAfterSequence: null,
        hybridInterimAfterSequence: null,
    };
    const session = {
        buildRenderTokens: vi.fn(() => tokens),
        assignRenderTokenSequences: vi.fn(),
        getRefinedTranslation: vi.fn((id) => state.refined.get(id)),
        getTranslationOverride: vi.fn((id) => state.overrides.get(id)),
        getConfirmed: vi.fn((id) => state.confirmed.has(id)),
        getTranslationLanguage: vi.fn((id) => state.translationLanguages.get(id)),
        getSpecTranslation: vi.fn((source) => state.speculative.get(source)),
        isSpecPending: vi.fn((source) => state.pending.has(source)),
        getSpecPendingLanguage: vi.fn((source) => state.pending.get(source)),
        getLlmTranslateHideAfterSequence: vi.fn(
            () => state.llmTranslateHideAfterSequence,
        ),
        getHybridInterimAfterSequence: vi.fn(
            () => state.hybridInterimAfterSequence,
        ),
        ...(options.session || {}),
    };
    const furiganaCache = new Map();
    const furiganaService = {
        cache: furiganaCache,
        getCached: vi.fn((text) => furiganaCache.get(text)),
        request: vi.fn(),
        clearPending: vi.fn(),
        ...(options.furiganaService || {}),
    };
    const getViewState = vi.fn(() => view);
    const escapeHtml = (text) => {
        const node = document.createElement('div');
        node.textContent = text;
        return node.innerHTML;
    };
    const renderer = SubtitleRenderer.create({
        document,
        container,
        session,
        scroll,
        furiganaService,
        RenderModel,
        RenderHtml,
        Segmentation,
        escapeHtml,
        TranslationDiff: options.TranslationDiff,
        onReadingAnnotationRendered: options.onReadingAnnotationRendered,
        onOpenListen: options.onOpenListen,
        onOpenSpeak: options.onOpenSpeak,
        t: options.t || ((key, vars = {}) => {
            if (key === 'empty_state') return 'Nothing to show';
            if (key === 'speaker_label') return `Speaker ${vars.speaker}`;
            return key;
        }),
        getViewState,
    });

    return {
        capturedScrollState,
        container,
        document,
        furiganaService,
        getViewState,
        renderer,
        scroll,
        session,
        setTokens(nextTokens) {
            tokens = nextTokens;
        },
        state,
        view,
    };
}

afterEach(() => {
    while (pages.length) pages.pop().window.close();
});

describe('SubtitleRenderer dependency boundary', () => {
    it('rejects missing collaborators at creation time', () => {
        expect(() => SubtitleRenderer.create()).toThrow(
            'SubtitleRenderer.create requires container, session, scroll, and furiganaService',
        );

        const dom = new JSDOM('<main></main>');
        pages.push(dom);
        expect(() => SubtitleRenderer.create({
            container: dom.window.document.querySelector('main'),
            session: {},
            scroll: {},
            furiganaService: {},
        })).toThrow(
            'SubtitleRenderer.create requires render model/html, segmentation, and escapeHtml',
        );

        expect(() => SubtitleRenderer.create({
            document: dom.window.document,
            container: dom.window.document.querySelector('main'),
            session: {},
            scroll: {},
            furiganaService: {},
            RenderModel,
            RenderHtml,
            Segmentation,
            escapeHtml: (text) => text,
        })).toThrow('SubtitleRenderer.create requires a complete furigana service');
    });

    it('renders empty states and delegates the two empty scroll paths', () => {
        const page = createHarness({ containerHtml: '<p>stale</p>' });

        expect(page.renderer.render()).toEqual({
            rendered: false,
            empty: true,
            blocked: false,
        });
        expect(page.container.innerHTML).toBe('<div class="empty-state">Nothing to show</div>');
        expect(page.scroll.reset).toHaveBeenCalledOnce();
        expect(page.scroll.restoreAfterEmpty).not.toHaveBeenCalled();
        expect(page.scroll.completeRender).not.toHaveBeenCalled();

        page.setTokens([original('Source only.')]);
        page.view.displayMode = 'translation';
        expect(page.renderer.render()).toMatchObject({ empty: true, blocked: false });
        expect(page.scroll.reset).toHaveBeenCalledOnce();
        expect(page.scroll.restoreAfterEmpty).toHaveBeenCalledWith(page.capturedScrollState);
        expect(page.scroll.completeRender).not.toHaveBeenCalled();
    });

    it('reads dynamic view state on every render and updates ordinary lines', () => {
        const page = createHarness({
            tokens: [original('Hello.'), translation('你好。')],
        });

        expect(page.renderer.render()).toMatchObject({ rendered: true, empty: false });
        expect(page.container.textContent).toContain('Hello.');
        expect(page.container.textContent).toContain('你好。');
        expect(page.container.textContent).toContain('Speaker 1');
        expect(page.session.assignRenderTokenSequences).toHaveBeenCalledWith(
            page.session.buildRenderTokens.mock.results[0].value,
        );

        page.view.displayMode = 'original';
        page.view.hideSpeakerLabels = true;
        expect(page.renderer.render()).toMatchObject({ rendered: true, empty: false });
        expect(page.container.textContent).toContain('Hello.');
        expect(page.container.textContent).not.toContain('你好。');
        expect(page.container.querySelector('.speaker-label')).toBeNull();
        expect(page.getViewState).toHaveBeenCalled();
        expect(page.scroll.completeRender).toHaveBeenCalledTimes(2);
    });

    it('applies translate and hybrid sequence boundaries from one view snapshot', () => {
        const page = createHarness({
            tokens: [original('Hello.'), translation('你好。')],
            view: { translateMode: true, translationUiMode: 'hybrid' },
        });
        page.state.llmTranslateHideAfterSequence = 1;
        page.state.hybridInterimAfterSequence = 1;

        page.renderer.render();
        let translated = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(translated.textContent).not.toContain('你好。');
        expect(translated.querySelector('.placeholder')).not.toBeNull();

        page.state.confirmed.add('sentence-1');
        page.renderer.render();
        translated = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(translated.textContent).toContain('你好。');
        expect(translated.classList.contains('subtitle-line--stt-interim')).toBe(false);

        page.state.confirmed.clear();
        page.state.llmTranslateHideAfterSequence = null;
        page.renderer.render();
        translated = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(translated.textContent).toContain('你好。');
        expect(translated.classList.contains('subtitle-line--stt-interim')).toBe(true);
        expect(page.getViewState).toHaveBeenCalledTimes(3);
    });

    it('finalizes a hybrid line when an applied refine matches the completed draft', () => {
        const page = createHarness({
            tokens: [original('Hello.'), translation('你好。')],
            view: { translationUiMode: 'hybrid' },
        });
        page.state.hybridInterimAfterSequence = 1;
        page.state.refined.set('sentence-1', '你好。');

        page.renderer.render();

        const translated = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(translated.textContent).toContain('你好。');
        expect(translated.classList.contains('subtitle-line--stt-interim')).toBe(false);
    });

    it('renders accurate-mode speculative results and pending placeholders', () => {
        const page = createHarness({
            tokens: [original('Hello.')],
            view: {
                translateMode: true,
                translationUiMode: 'accurate',
                currentTranslationTargetLang: 'zh',
            },
        });
        page.state.speculative.set('Hello.', { text: '临时译文。', lang: 'zh' });

        page.renderer.render();
        let translated = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(translated).not.toBeNull();
        expect(translated.textContent).toContain('临时译文。');
        expect(translated.querySelector('.subtitle-text').classList.contains('non-final')).toBe(true);
        expect(translated.querySelector('.language-tag').textContent).toBe('ZH');

        page.state.speculative.clear();
        page.state.pending.set('Hello.', 'ar');
        page.renderer.render();
        translated = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(translated.dir).toBe('rtl');
        expect(translated.querySelector('.subtitle-text').classList.contains('placeholder')).toBe(true);
        expect(translated.querySelector('.language-tag').textContent).toBe('AR');
    });

    it('keeps cached per-sentence translations visible while a combined source is pending', () => {
        const source = 'First sentence. Second sentence.';
        const page = createHarness({
            tokens: [original(source)],
            view: {
                translateMode: true,
                translationUiMode: 'accurate',
                currentTranslationTargetLang: 'zh',
            },
        });
        page.state.speculative.set('First sentence.', { text: '第一句。', lang: 'zh' });
        page.state.speculative.set('Second sentence.', { text: '第二句。', lang: 'zh' });
        page.state.pending.set(source, 'zh');

        page.renderer.render();
        let translated = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(translated.textContent).toContain('第一句。第二句。');
        expect(translated.querySelector('.placeholder')).toBeNull();

        page.state.speculative.delete('Second sentence.');
        page.renderer.render();
        translated = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(translated.textContent).toContain('第一句。');
        expect(translated.querySelector('.placeholder')).not.toBeNull();
    });

    it('blocks a first furigana cache miss without patching the current DOM', () => {
        const page = createHarness({
            containerHtml: '<p id="sentinel">keep this DOM</p>',
            tokens: [
                original('日本語。', { language: 'ja', _sequenceIndex: 7 }),
                translation('Japanese.', { _sequenceIndex: 8 }),
            ],
            view: { furiganaEnabled: true },
        });
        const before = page.container.innerHTML;

        expect(page.renderer.render()).toEqual({
            rendered: false,
            empty: false,
            blocked: true,
        });
        expect(page.furiganaService.request).toHaveBeenCalledWith('日本語。');
        expect(page.container.innerHTML).toBe(before);
        expect(page.renderer.getDebugState().renderedSentences.size).toBe(0);
        expect(page.renderer.getDebugState().renderedBlocks.size).toBe(0);
        expect(page.scroll.completeRender).not.toHaveBeenCalled();
    });

    it('reuses the complete previous sentence on a furigana miss and skips new translation work', () => {
        const page = createHarness({
            tokens: [
                original('日本語。', { language: 'ja', _sequenceIndex: 7 }),
                translation('Old translation.', { _sequenceIndex: 8 }),
            ],
        });
        page.renderer.render();
        const previousHtml = page.container.innerHTML;
        const previousSentence = page.container.querySelector('[data-sentence-id="sent-7"]');
        const translationCalls = page.session.getTranslationOverride.mock.calls.length;

        page.view.furiganaEnabled = true;
        page.setTokens([
            original('更新後。', { language: 'ja', _sequenceIndex: 7 }),
            translation('New translation.', { _sequenceIndex: 8 }),
        ]);
        expect(page.renderer.render()).toMatchObject({ rendered: true, blocked: false });

        expect(page.furiganaService.request).toHaveBeenCalledWith('更新後。');
        expect(page.session.getTranslationOverride).toHaveBeenCalledTimes(translationCalls);
        expect(page.container.innerHTML).toBe(previousHtml);
        expect(page.container.querySelectorAll('[data-sentence-id="sent-7"]')).toHaveLength(1);
        expect(page.container.querySelector('[data-sentence-id="sent-7"]')).toBe(previousSentence);
        expect(page.container.textContent).toContain('日本語。');
        expect(page.container.textContent).toContain('Old translation.');
        expect(page.container.textContent).not.toContain('New translation.');

        page.furiganaService.cache.set('更新後。', '<ruby>更新後<rt>こうしんご</rt></ruby>。');
        page.renderer.render();
        expect(page.container.querySelector('.subtitle-line--furigana')).not.toBeNull();
        expect(page.container.textContent).toContain('New translation.');
    });

    it('invalidates sentence/block caches independently and clears pending furigana work', () => {
        const page = createHarness({ tokens: [original('Cached sentence.')] });
        page.renderer.render();
        const debug = page.renderer.getDebugState();
        expect(debug.renderedSentences.size).toBe(1);
        expect(debug.renderedBlocks.size).toBe(1);

        page.renderer.invalidateSentences();
        expect(debug.renderedSentences.size).toBe(0);
        expect(debug.renderedBlocks.size).toBe(1);

        page.renderer.render();
        expect(debug.renderedSentences.size).toBe(1);
        page.renderer.invalidateAll();
        expect(debug.renderedSentences.size).toBe(0);
        expect(debug.renderedBlocks.size).toBe(0);

        page.renderer.render();
        const visibleHtml = page.container.innerHTML;
        page.renderer.clearSession();
        expect(debug.renderedSentences.size).toBe(0);
        expect(debug.renderedBlocks.size).toBe(0);
        expect(page.furiganaService.clearPending).toHaveBeenCalledOnce();
        expect(page.container.innerHTML).toBe(visibleHtml);
    });
});

describe('SubtitleRenderer flow direction', () => {
    const twoSentences = () => [
        original('First.', { llm_sentence_id: 'sentence-1', _sequenceIndex: 10 }),
        translation('第一。', { llm_sentence_id: 'sentence-1', _sequenceIndex: 11 }),
        { is_separator: true },
        original('Second.', { llm_sentence_id: 'sentence-2', _sequenceIndex: 20 }),
        translation('第二。', { llm_sentence_id: 'sentence-2', _sequenceIndex: 21 }),
    ];

    it.each([
        ['up', ['First.第一。', 'Second.第二。']],
        ['down', ['Second.第二。', 'First.第一。']],
    ])('orders complete sentence pairs for %s flow', (flowDirection, expected) => {
        const page = createHarness({
            tokens: twoSentences(),
            view: { flowDirection },
        });

        page.renderer.render();
        const sentences = Array.from(page.container.querySelectorAll('.sentence-block'))
            .map((node) => Array.from(node.querySelectorAll('.subtitle-text'))
                .map((text) => text.textContent)
                .join(''));
        expect(sentences).toEqual(expected);
    });
});

describe('SubtitleRenderer refine diff modes', () => {
    const TranslationDiff = require('../../static/js/translation-diff');

    function diffHarness(viewOverrides = {}) {
        return createHarness({
            tokens: [original('Hello.'), translation('你好。')],
            TranslationDiff: TranslationDiff.create({
                escapeHtml: (text) => String(text)
                    .replace(/&/g, '&amp;')
                    .replace(/</g, '&lt;')
                    .replace(/>/g, '&gt;'),
            }),
            view: viewOverrides,
        });
    }

    it('renders the refined translation without diff markup when the mode is off', () => {
        const page = diffHarness();
        page.state.refined.set('sentence-1', '你好世界。');

        page.renderer.render();

        const line = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(line.textContent).toContain('你好世界。');
        expect(line.innerHTML).not.toContain('llm-diff');
    });

    it('highlights refined additions inline in additions mode', () => {
        const page = diffHarness({ llmRefineDiffMode: 'additions' });
        page.state.refined.set('sentence-1', '你好世界。');

        page.renderer.render();

        const line = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(line.innerHTML).toContain('llm-diff-ins');
        expect(line.textContent).toContain('你好世界。');
    });

    it('renders the old and refined translations on separate lines in two_lines mode', () => {
        const page = diffHarness({ llmRefineDiffMode: 'two_lines' });
        page.state.refined.set('sentence-1', '你好世界。');

        page.renderer.render();

        const line = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(line.querySelector('.llm-diff-line-old').textContent).toBe('你好。');
        expect(line.querySelector('.llm-diff-line-new').textContent).toBe('你好世界。');
    });

    it('never applies the diff in pure LLM translate mode', () => {
        const page = diffHarness({
            translateMode: true,
            translationUiMode: 'fast',
            llmRefineDiffMode: 'additions_deletions',
        });
        page.state.refined.set('sentence-1', '你好世界。');

        page.renderer.render();

        const line = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(line.innerHTML).not.toContain('llm-diff');
    });
});


it('shows the local start hint while paused and replaces it after starting', () => {
    const env = createHarness({ view: { translationProvider: 'local', isPaused: true } });
    env.renderer.render();
    expect(env.container.textContent).toBe('local_start_hint');
    env.view.isPaused = false;
    env.renderer.render();
    expect(env.container.textContent).toBe('Nothing to show');
    env.view.isPaused = true;
    env.view.translationProvider = 'soniox';
    env.renderer.render();
    expect(env.container.textContent).toBe('Nothing to show');
});

describe('SubtitleRenderer multi-language learning annotations', () => {
    const Furigana = require('../../static/js/furigana');
    const pinyinPro = require('../../static/pinyin-pro/pinyin-pro');
    const fs = require('node:fs');
    const path = require('node:path');
    const vm = require('node:vm');
    const ctx = {};
    vm.runInNewContext(
        fs.readFileSync(path.resolve(__dirname, '../../static/koroman/koroman.browser.js'), 'utf8'),
        ctx,
    );
    const koroman = ctx.koroman;

    function createRealServiceHarness(options = {}) {
        const escapeHtml = (text) => String(text)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;');
        const service = Furigana.createService({
            pinyinPro,
            koroman,
            escapeHtml,
        });
        service.setEnabled(options.enabled !== false);
        return createHarness({
            ...options,
            furiganaService: service,
        });
    }

    it('renders Chinese pinyin synchronously with subtitle-line--pinyin and handles cmn alias', () => {
        const page = createRealServiceHarness({
            tokens: [
                original('你好世界', { language: 'cmn', _sequenceIndex: 1 }),
                translation('こんにちは', { language: 'ja', source_language: 'cmn', _sequenceIndex: 2 }),
            ],
            view: {
                furiganaEnabled: true,
                learningLanguages: { ja: true, zh: true, ko: true },
            },
        });

        expect(page.renderer.render()).toMatchObject({ rendered: true, blocked: false });
        const origLine = page.container.querySelector('.original-line');
        const transLine = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(origLine.classList.contains('subtitle-line--furigana')).toBe(true);
        expect(origLine.classList.contains('subtitle-line--pinyin')).toBe(true);
        expect(origLine.classList.contains('subtitle-line--romanization')).toBe(false);
        expect(origLine.innerHTML).toContain('<ruby>你<rp>(</rp><rt>nǐ</rt><rp>)</rp></ruby>');
        expect(transLine.innerHTML).not.toContain('<ruby>');
    });

    it('renders Korean romanization synchronously with subtitle-line--romanization and never annotates translations', () => {
        const page = createRealServiceHarness({
            tokens: [
                original('한국어', { language: 'ko', _sequenceIndex: 1 }),
                translation('你好', { language: 'zh', source_language: 'ko', _sequenceIndex: 2 }),
            ],
            view: {
                furiganaEnabled: true,
                learningLanguages: { ja: true, zh: true, ko: true },
            },
        });

        expect(page.renderer.render()).toMatchObject({ rendered: true, blocked: false });
        const origLine = page.container.querySelector('.original-line');
        const transLine = page.container.querySelector('.subtitle-line:not(.original-line)');
        expect(origLine.classList.contains('subtitle-line--furigana')).toBe(true);
        expect(origLine.classList.contains('subtitle-line--romanization')).toBe(true);
        expect(origLine.innerHTML).toContain('<ruby>한국어<rp>(</rp><rt>hangugeo</rt><rp>)</rp></ruby>');
        expect(transLine.innerHTML).not.toContain('<ruby>');
    });

    it('gates ja/zh/ko independently via view.learningLanguages while master switch controls all', () => {
        const page = createRealServiceHarness({
            tokens: [
                original('你好', { language: 'zh', _sequenceIndex: 1 }),
            ],
            view: {
                furiganaEnabled: true,
                learningLanguages: { ja: true, zh: false, ko: true },
            },
        });

        page.renderer.render();
        let origLine = page.container.querySelector('.original-line');
        expect(origLine.classList.contains('subtitle-line--furigana')).toBe(false);
        expect(origLine.innerHTML).not.toContain('<ruby>');

        page.view.learningLanguages = { ja: true, zh: true, ko: true };
        page.renderer.invalidateAll();
        page.renderer.render();
        origLine = page.container.querySelector('.original-line');
        expect(origLine.innerHTML).toContain('<ruby>');

        page.view.furiganaEnabled = false;
        page.renderer.invalidateAll();
        page.renderer.render();
        origLine = page.container.querySelector('.original-line');
        expect(origLine.innerHTML).not.toContain('<ruby>');
    });

    it('falls back to plain line when zh/ko text produces no <ruby> tags', () => {
        const page = createRealServiceHarness({
            tokens: [original('OK 123', { language: 'zh', _sequenceIndex: 1 })],
            view: {
                furiganaEnabled: true,
                learningLanguages: { ja: true, zh: true, ko: true },
            },
        });

        page.renderer.render();
        const origLine = page.container.querySelector('.original-line');
        expect(origLine.classList.contains('subtitle-line--furigana')).toBe(false);
        expect(origLine.classList.contains('subtitle-line--pinyin')).toBe(false);
        expect(origLine.textContent).toContain('OK 123');
    });

    it('invokes onReadingAnnotationRendered for ja/zh/ko only when <ruby> actually renders', () => {
        const rendered = [];
        const page = createRealServiceHarness({
            onReadingAnnotationRendered: (lang) => rendered.push(lang),
            view: {
                furiganaEnabled: true,
                learningLanguages: { ja: true, zh: true, ko: true },
            },
        });

        // Plain kana/English cached without <ruby> for Japanese does not trigger
        page.furiganaService.cache.set('ありがとう', 'ありがとう');
        page.setTokens([original('ありがとう', { language: 'ja', llm_sentence_id: 's1', _sequenceIndex: 1 })]);
        page.renderer.render();
        expect(rendered).toEqual([]);

        // Japanese with <ruby> triggers 'ja'
        page.furiganaService.cache.set('日本語', '<ruby>日本語<rp>(</rp><rt>にほんご</rt><rp>)</rp></ruby>');
        page.setTokens([original('日本語', { language: 'ja', llm_sentence_id: 's2', _sequenceIndex: 2 })]);
        page.renderer.render();
        expect(rendered).toEqual(['ja']);

        // Chinese plain ASCII (no <ruby>) does not trigger; Hanzi triggers 'zh'
        page.setTokens([original('OK 123', { language: 'zh', llm_sentence_id: 's3', _sequenceIndex: 3 })]);
        page.renderer.render();
        expect(rendered).toEqual(['ja']);

        page.setTokens([original('你好', { language: 'zh', llm_sentence_id: 's4', _sequenceIndex: 4 })]);
        page.renderer.render();
        expect(rendered).toEqual(['ja', 'zh']);

        // Korean Hangul triggers 'ko'
        page.setTokens([original('한국어', { language: 'ko', llm_sentence_id: 's5', _sequenceIndex: 5 })]);
        page.renderer.render();
        expect(rendered).toEqual(['ja', 'zh', 'ko']);
    });
});

describe('SubtitleRenderer both-switches-off clickable hint', () => {
    const zhT = (key) => ({
        both_switches_off_hint: '请启用「{listen}」或「{speak}」',
        listen_popover_title: '翻译他人声音',
        listen_popover_title_asr: '识别他人声音',
        speak_popover_title: '翻译自己声音',
        speak_popover_title_asr: '识别自己声音',
        empty_state: '等待字幕…',
    }[key] || key);

    it('renders clickable buttons for listen and speak popovers and dispatches callbacks', () => {
        const onOpenListen = vi.fn();
        const onOpenSpeak = vi.fn();
        const page = createHarness({
            t: zhT,
            onOpenListen,
            onOpenSpeak,
            view: {
                bothSwitchesOff: true,
                listenTranslationEnabled: true,
                speakTranslationEnabled: true,
                controlsLocked: false,
            },
        });

        page.renderer.render();
        const emptyEl = page.container.querySelector('.empty-state');
        expect(emptyEl.textContent).toBe('请启用「翻译他人声音」或「翻译自己声音」');

        const listenBtn = emptyEl.querySelector('button[data-empty-action="listen"]');
        const speakBtn = emptyEl.querySelector('button[data-empty-action="speak"]');
        expect(listenBtn).not.toBeNull();
        expect(speakBtn).not.toBeNull();
        expect(listenBtn.textContent).toBe('翻译他人声音');
        expect(speakBtn.textContent).toBe('翻译自己声音');

        listenBtn.click();
        speakBtn.click();
        expect(onOpenListen).toHaveBeenCalledOnce();
        expect(onOpenSpeak).toHaveBeenCalledOnce();
    });

    it('uses ASR-only labels when translation is disabled', () => {
        const page = createHarness({
            t: zhT,
            onOpenListen: vi.fn(),
            onOpenSpeak: vi.fn(),
            view: {
                bothSwitchesOff: true,
                listenTranslationEnabled: false,
                speakTranslationEnabled: false,
                controlsLocked: false,
            },
        });

        page.renderer.render();
        expect(page.container.querySelector('button[data-empty-action="listen"]').textContent)
            .toBe('识别他人声音');
        expect(page.container.querySelector('button[data-empty-action="speak"]').textContent)
            .toBe('识别自己声音');
    });

    it('renders plain non-interactive text when controls are locked', () => {
        const onOpenListen = vi.fn();
        const onOpenSpeak = vi.fn();
        const page = createHarness({
            t: zhT,
            onOpenListen,
            onOpenSpeak,
            view: {
                bothSwitchesOff: true,
                controlsLocked: true,
            },
        });

        page.renderer.render();
        const emptyEl = page.container.querySelector('.empty-state');
        expect(emptyEl.textContent).toBe('请启用「翻译他人声音」或「翻译自己声音」');
        expect(emptyEl.querySelectorAll('button')).toHaveLength(0);
    });
});
