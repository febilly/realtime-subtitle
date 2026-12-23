const { JSDOM } = require('jsdom');
const LanguageCatalog = require('../../static/js/language-catalog');
const LanguageUI = require('../../static/js/language-ui');
const SettingsUI = require('../../static/js/settings-ui');

function setup(overrides = {}) {
    const dom = new JSDOM('<!doctype html><body><button id="languages"></button></body>', { url: 'http://localhost/' });
    const state = {
        uiTranslationMode: 'one_way',
        backendTranslationMode: 'one_way',
        twoWaySupported: true,
        currentTranslationTargetLang: 'en',
        defaultTranslationTargetLang: 'en',
        backendTargetLang1: 'en',
        backendTargetLang2: 'zh',
        suppressTranslationDisplay: false,
        translationProvider: 'soniox',
        lockManualControls: false,
        ...overrides,
    };
    const restartRecognition = vi.fn();
    const setUiTranslationMode = vi.fn((mode) => { state.uiTranslationMode = mode; });
    const renderSubtitles = vi.fn();
    const catalog = LanguageCatalog.create(['en', 'zh', 'ja']);
    const controller = LanguageUI.create({
        settingsUI: SettingsUI,
        document: dom.window.document,
        window: dom.window,
        storage: dom.window.localStorage,
        button: dom.window.document.getElementById('languages'),
        t: (key) => key,
        catalog,
        getState: () => state,
        updateState: (patch) => Object.assign(state, patch),
        setUiTranslationMode,
        restartRecognition,
        renderSubtitles,
    });
    return {
        dom,
        catalog,
        state,
        controller,
        restartRecognition,
        setUiTranslationMode,
        renderSubtitles,
    };
}

describe('LanguageUI', () => {
    it.each([['zh', 'en'], ['en', 'ja']])('uses backend primary %s and secondary %s without remembered settings', (primary, secondary) => {
        const { dom, controller, restartRecognition } = setup({
            translationProvider: 'local', backendTargetLang1: primary, backendTargetLang2: secondary,
        });
        controller.show();
        expect(dom.window.document.querySelector('[data-role="langA"]').value).toBe(primary);
        expect(dom.window.document.querySelector('[data-role="langB"]').value).toBe(secondary);
        controller.setDraft({ mode: 'two_way' });
        controller.applyDraft();
        expect(restartRecognition).toHaveBeenCalledWith({
            translationMode: 'two_way', targetLang1: primary, targetLang2: secondary,
        });
        dom.window.close();
    });

    it('restores remembered two-way languages ahead of new backend system defaults', () => {
        const { dom, controller, state, restartRecognition } = setup({
            translationProvider: 'local', backendBootId: 'new-boot',
            backendTargetLang1: 'zh', backendTargetLang2: 'en',
        });
        dom.window.localStorage.setItem('translationLanguagePreferences.v1', JSON.stringify({
            mode: 'two_way', targetLang: 'zh', targetLang1: 'en', targetLang2: 'ja', remember: true,
        }));
        expect(controller.syncBackendMode()).toBe(true);
        expect(state).toMatchObject({ backendTargetLang1: 'en', backendTargetLang2: 'ja' });
        expect(restartRecognition).toHaveBeenCalledWith({
            auto: true, translationMode: 'two_way', targetLang1: 'en', targetLang2: 'ja',
        });
        expect(controller.syncBackendMode()).toBe(false);
        dom.window.close();
    });

    it('persists languages only after applying an opted-in draft, independently of audio', () => {
        const { dom, controller } = setup();
        const storage = dom.window.localStorage;
        storage.setItem('audioCapturePreferences.v1', 'untouched');
        controller.show();
        const rememberToggle = dom.window.document.getElementById('rememberLanguageSettings');
        expect(rememberToggle.closest('.settings-row').tagName).toBe('LABEL');
        rememberToggle.click();
        controller.hide();
        expect(storage.getItem('translationLanguagePreferences.v1')).toBeNull();
        controller.show();
        expect(dom.window.document.getElementById('rememberLanguageSettings').getAttribute('aria-checked')).toBe('false');
        controller.setDraft({ mode: 'one_way', targetLang: 'ja', remember: true });
        controller.applyDraft();
        expect(JSON.parse(storage.getItem('translationLanguagePreferences.v1'))).toMatchObject({ targetLang: 'ja', remember: true });
        controller.setDraft({ remember: false });
        controller.applyDraft();
        expect(storage.getItem('translationLanguagePreferences.v1')).toBeNull();
        expect(storage.getItem('audioCapturePreferences.v1')).toBe('untouched');
        dom.window.close();
    });

    it('restores a remembered target even when the backend already has the same translation mode', () => {
        const { dom, controller, state, restartRecognition } = setup({ backendBootId: 'boot-1' });
        dom.window.localStorage.setItem('translationLanguagePreferences.v1', JSON.stringify({
            mode: 'one_way', targetLang: 'ja', targetLang1: 'en', targetLang2: 'zh', remember: true,
        }));
        expect(controller.syncBackendMode()).toBe(true);
        expect(state.currentTranslationTargetLang).toBe('ja');
        expect(restartRecognition).toHaveBeenCalledWith({ auto: true, translationMode: 'one_way', targetLang: 'ja' });
        expect(controller.syncBackendMode()).toBe(false);
        dom.window.close();
    });

    it('does not restore old language values without an applied remember preference', () => {
        const { dom, controller, state, restartRecognition } = setup();
        dom.window.localStorage.setItem('uiTranslationMode', 'two_way');
        expect(controller.syncBackendMode()).toBe(false);
        expect(state.currentTranslationTargetLang).toBe('en');
        expect(restartRecognition).not.toHaveBeenCalled();
        dom.window.close();
    });
    it('disables the target picker and shows the settings hint while translation is off', () => {
        const page = setup({ translationDisabled: true });
        page.controller.init();
        page.controller.updateAvailability();
        const button = page.dom.window.document.getElementById('languages');
        expect(button.getAttribute('aria-disabled')).toBe('true');
        expect(button.title).toBe('translation_disabled_hint');
        expect(page.controller.show()).toBe(false);
        page.state.translationDisabled = false;
        page.controller.updateAvailability();
        expect(button.classList.contains('translation-disabled')).toBe(false);
        expect(page.controller.show()).toBe(true);
        page.controller.destroy();
    });
    it('seeds en/zh/ja/ko across Chinese script variants and respects saved choices', () => {
        const { dom, controller, catalog } = setup();
        catalog.setCodes(['ko', 'ja', 'zh-hans', 'en', 'fr']);
        expect(controller.getFavoriteLanguages()).toEqual(['en', 'zh', 'ja', 'ko']);
        dom.window.localStorage.setItem('favoriteLanguages', JSON.stringify(['fr', 'zh-hans']));
        expect(controller.getFavoriteLanguages()).toEqual(['fr', 'zh']);
        dom.window.close();
    });

    it('coerces supported language codes and seeds favorites', () => {
        const { dom, controller } = setup();
        expect(controller.coerceSupportedLanguageCode('JA', 'en')).toBe('ja');
        expect(controller.coerceSupportedLanguageCode('xx', 'zh')).toBe('zh');
        expect(controller.getFavoriteLanguages()).toEqual(['en', 'zh', 'ja']);
        dom.window.close();
    });

    it('falls back to seeded favorites when stored data contains non-string codes', () => {
        const { dom, controller } = setup();
        dom.window.localStorage.setItem('favoriteLanguages', JSON.stringify([123, null]));
        const warning = vi.spyOn(console, 'warn').mockImplementation(() => {});
        expect(controller.getFavoriteLanguages()).toEqual(['en', 'zh', 'ja']);
        expect(warning).toHaveBeenCalledOnce();
        warning.mockRestore();
        dom.window.close();
    });

    it('keeps menu scrolling separate from scrolling the enclosing settings page', () => {
        const { dom, controller } = setup();
        const picker = controller.buildPicker('en');
        const parent = dom.window.document.createElement('div');
        parent.appendChild(picker);
        dom.window.document.body.appendChild(parent);
        const trigger = picker.querySelector('button');
        trigger.click();
        const menu = dom.window.document.querySelector('.custom-select-menu');
        menu.dispatchEvent(new dom.window.Event('scroll'));
        expect(menu.hidden).toBe(false);
        parent.dispatchEvent(new dom.window.Event('scroll'));
        expect(menu.hidden).toBe(true);
        expect(trigger.getAttribute('aria-expanded')).toBe('false');
        dom.window.close();
    });

    it('builds a picker and dispatches change after selection', () => {
        const { dom, controller } = setup();
        const picker = controller.buildPicker('en');
        dom.window.document.body.appendChild(picker);
        const changed = vi.fn();
        picker.addEventListener('change', changed);
        picker.querySelector('.custom-select-button').click();
        const japanese = [...dom.window.document.querySelectorAll('.custom-select-option-btn')]
            .find((node) => node.textContent.includes('Japanese'));
        japanese.click();
        expect(picker.value).toBe('ja');
        expect(changed).toHaveBeenCalledOnce();
        dom.window.close();
    });

    it.each(['soniox', 'local'])('applies one-way and two-way drafts for %s', (provider) => {
        const { dom, controller, state, restartRecognition, setUiTranslationMode } = setup({
            translationProvider: provider,
        });
        controller.show();
        expect(dom.window.document.querySelector('[data-mode="two_way"]').hidden).toBe(false);
        controller.setDraft({ mode: 'one_way', targetLang: 'ja' });
        expect(controller.applyDraft()).toBe(true);
        expect(state.currentTranslationTargetLang).toBe('ja');
        expect(setUiTranslationMode).toHaveBeenLastCalledWith('one_way');
        expect(restartRecognition).toHaveBeenLastCalledWith({ translationMode: 'one_way', targetLang: 'ja' });

        controller.setDraft({ mode: 'two_way', targetLang1: 'ja', targetLang2: 'zh' });
        expect(controller.applyDraft()).toBe(true);
        expect(state).toMatchObject({ backendTargetLang1: 'ja', backendTargetLang2: 'zh' });
        expect(restartRecognition).toHaveBeenLastCalledWith({
            translationMode: 'two_way', targetLang1: 'ja', targetLang2: 'zh',
        });
        dom.window.close();
    });

    it('rolls back the recorded backend mode when the restart is refused', async () => {
        const { dom, controller, state, restartRecognition } = setup({ translationProvider: 'local' });
        restartRecognition.mockResolvedValueOnce(false);
        controller.setDraft({ mode: 'two_way', targetLang1: 'ja', targetLang2: 'zh' });
        expect(controller.applyDraft()).toBe(true);
        await vi.waitFor(() => expect(state.backendTranslationMode).toBe('one_way'));
        expect(state).toMatchObject({ backendTargetLang1: 'en', backendTargetLang2: 'zh' });

        // The next Apply must retry instead of treating two-way as already active.
        restartRecognition.mockResolvedValueOnce(true);
        controller.setDraft({ mode: 'two_way', targetLang1: 'ja', targetLang2: 'zh' });
        expect(controller.applyDraft()).toBe(true);
        expect(restartRecognition).toHaveBeenCalledTimes(2);
        await vi.waitFor(() => expect(state.backendTranslationMode).toBe('two_way'));
        dom.window.close();
    });

    it('restores local two-way translation and its language pair on startup', () => {
        const { dom, controller, restartRecognition } = setup({
            translationProvider: 'local', uiTranslationMode: 'two_way',
            backendTranslationMode: 'one_way', backendTargetLang1: 'ja', backendTargetLang2: 'zh',
        });
        expect(controller.syncBackendMode()).toBe(true);
        expect(restartRecognition).toHaveBeenCalledWith({
            auto: true, translationMode: 'two_way', targetLang1: 'ja', targetLang2: 'zh',
        });
        dom.window.close();
    });

    it('restarts when re-applying none while the backend still translates', () => {
        const { dom, controller, state, restartRecognition } = setup({ uiTranslationMode: 'none' });
        controller.setDraft({ mode: 'none' });
        controller.applyDraft();
        expect(restartRecognition).toHaveBeenCalledWith({ translationMode: 'none' });
        expect(state.backendTranslationMode).toBe('none');

        controller.setDraft({ mode: 'none' });
        controller.applyDraft();
        expect(restartRecognition).toHaveBeenCalledOnce();
        dom.window.close();
    });

    it('pushes the saved translation mode to a backend that booted with another', () => {
        const { dom, controller, state, restartRecognition } = setup({
            uiTranslationMode: 'none',
            backendBootId: 'boot-1',
        });
        expect(controller.syncBackendMode()).toBe(true);
        expect(restartRecognition).toHaveBeenCalledWith({ auto: true, translationMode: 'none' });
        expect(state.backendTranslationMode).toBe('none');
        expect(controller.syncBackendMode()).toBe(false);

        state.backendTranslationMode = 'one_way';
        expect(controller.syncBackendMode()).toBe(false);
        expect(restartRecognition).toHaveBeenCalledOnce();
        dom.window.close();
    });

    it('does not push the translation mode for Gemini, locked or unconfigured backends', () => {
        for (const overrides of [
            { translationProvider: 'gemini' },
            { lockManualControls: true },
            { setupRequired: true },
        ]) {
            const { dom, controller, restartRecognition } = setup({ uiTranslationMode: 'none', ...overrides });
            expect(controller.syncBackendMode()).toBe(false);
            expect(restartRecognition).not.toHaveBeenCalled();
            dom.window.close();
        }
    });

    it('suppresses restart for Gemini none mode and rerenders locally', () => {
        const { dom, controller, restartRecognition, renderSubtitles } = setup({ translationProvider: 'gemini' });
        controller.setDraft({ mode: 'none' });
        controller.applyDraft();
        expect(restartRecognition).not.toHaveBeenCalled();
        expect(renderSubtitles).toHaveBeenCalledOnce();
        dom.window.close();
    });

    it('binds one popover toggle and respects locked controls', () => {
        const unlocked = setup();
        expect(unlocked.controller.init()).toBe(true);
        unlocked.dom.window.document.getElementById('languages').click();
        expect(unlocked.controller.isOpen()).toBe(true);
        unlocked.dom.window.document.getElementById('languages').click();
        expect(unlocked.controller.isOpen()).toBe(false);
        unlocked.dom.window.close();

        const locked = setup({ lockManualControls: true });
        locked.controller.init();
        locked.dom.window.document.getElementById('languages').click();
        expect(locked.controller.isOpen()).toBe(false);
        locked.dom.window.close();
    });

    it('closes a portal picker before closing the popover on Escape', () => {
        const { dom, controller } = setup();
        controller.init();
        controller.show();
        dom.window.document.querySelector('.custom-select-button').click();
        const menu = dom.window.document.querySelector('.custom-select-menu');
        expect(menu.hidden).toBe(false);

        dom.window.document.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'Escape' }));
        expect(menu.hidden).toBe(true);
        expect(controller.isOpen()).toBe(true);

        dom.window.document.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'Escape' }));
        expect(controller.isOpen()).toBe(false);
        dom.window.close();
    });

    it('invalidates cached DOM and rebuilds it from the latest provider list', () => {
        const { dom, controller } = setup();
        controller.init();
        controller.show();
        dom.window.document.querySelector('.custom-select-button').click();
        expect(dom.window.document.body.textContent).toContain('Japanese');

        expect(controller.setLanguageCodes(['fr'])).toBe(true);
        expect(dom.window.document.querySelector('.lang-popover')).toBeNull();
        controller.show();
        dom.window.document.querySelector('.custom-select-button').click();
        expect(dom.window.document.body.textContent).toContain('French');
        expect(dom.window.document.body.textContent).not.toContain('Japanese');
        expect(controller.setLanguageCodes([])).toBe(false);
        dom.window.close();
    });

    it('keeps direct show calls idempotent without leaking document listeners', () => {
        const { dom, controller } = setup();
        const addListener = vi.spyOn(dom.window.document, 'addEventListener');
        const removeListener = vi.spyOn(dom.window.document, 'removeEventListener');

        expect(controller.show()).toBe(true);
        expect(controller.show()).toBe(true);
        controller.hide();

        const tracked = (calls) => calls.filter(([type]) => type === 'mousedown' || type === 'keydown');
        expect(tracked(addListener.mock.calls)).toHaveLength(2);
        expect(tracked(removeListener.mock.calls)).toHaveLength(2);
        dom.window.close();
    });

    it('shows 1 section without VRChat pack and always 2 sections (Listen + Speak) with VRChat pack, each gated by its own API', () => {
        const dom = new JSDOM('<!doctype html><body><button id="languages"></button></body>', { url: 'http://localhost/' });
        let vrchatOn = false;
        const providerLanguages = {
            soniox: ['en', 'zh', 'ja'],
            gemini: ['zh-hans', 'zh-hant', 'en', 'fil'],
            local: ['zh', 'en', 'ja'],
        };
        const state = {
            uiTranslationMode: 'one_way',
            backendTranslationMode: 'one_way',
            twoWaySupported: true,
            currentTranslationTargetLang: 'en',
            defaultTranslationTargetLang: 'en',
            backendTargetLang1: 'en',
            backendTargetLang2: 'zh',
            suppressTranslationDisplay: false,
            translationProvider: 'soniox',
            lockManualControls: false,
        };
        let speakCfg = {
            enabled: false,
            asr_provider: 'qwen',
            mode: 'translate',
            target_language: 'en',
            fallback_language: '',
            smart_target_primary: false,
        };
        const restartRecognition = vi.fn();
        const applySpeakPatch = vi.fn((patch) => {
            speakCfg = { ...speakCfg, ...patch };
            return Promise.resolve({ config: speakCfg });
        });
        const catalog = LanguageCatalog.create(providerLanguages.soniox);
        const controller = LanguageUI.create({
            settingsUI: SettingsUI,
            document: dom.window.document,
            window: dom.window,
            storage: dom.window.localStorage,
            button: dom.window.document.getElementById('languages'),
            t: (key) => key,
            catalog,
            getState: () => state,
            updateState: (patch) => Object.assign(state, patch),
            setUiTranslationMode: (mode) => { state.uiTranslationMode = mode; },
            restartRecognition,
            renderSubtitles: vi.fn(),
            isVrchatPackEnabled: () => vrchatOn,
            getSpeakConfig: () => speakCfg,
            getSpeakLanguages: (provider) => LanguageCatalog.getSpeakLanguages(provider, providerLanguages),
            applySpeakPatch,
        });

        try {
            // VRChat pack OFF -> single Listen section only
            controller.show();
            expect(dom.window.document.querySelector('.lang-popover--dual')).toBeNull();
            expect(dom.window.document.querySelector('.speak-lang-section')).toBeNull();
            controller.hide();

            // VRChat pack ON -> ALWAYS both Listen and Speak sections (even though speakCfg.enabled === false)
            vrchatOn = true;
            controller.show();
            expect(dom.window.document.querySelector('.lang-popover--dual')).not.toBeNull();
            expect(dom.window.document.querySelector('.listen-lang-section')).not.toBeNull();
            expect(dom.window.document.querySelector('.speak-lang-section')).not.toBeNull();
            expect(dom.window.document.querySelector('[data-role="listenProviderBadge"]').textContent).toBe('Soniox');
            expect(dom.window.document.querySelector('[data-role="speakProviderBadge"]').textContent).toBe('Qwen');
            // Qwen Speak shows both target and fallback pickers
            expect(dom.window.document.querySelector('[data-role="speakTarget"]')).not.toBeNull();
            expect(dom.window.document.querySelector('[data-role="speakFallback"]')).not.toBeNull();

            // Changing Speak target language only -> patches Speak without restarting Listen
            const speakTarget = dom.window.document.querySelector('[data-role="speakTarget"]');
            speakTarget.value = 'ja';
            speakTarget.dispatchEvent(new dom.window.Event('change'));
            controller.applyDraft();
            expect(applySpeakPatch).toHaveBeenCalledWith({ target_language: 'ja' });
            expect(restartRecognition).not.toHaveBeenCalled();

            // Switching Speak ASR provider to Gemini -> uses Gemini's 78-language list (including fil / zh-hans) and hides fallback
            speakCfg = { ...speakCfg, asr_provider: 'gemini', target_language: 'zh-hans' };
            controller.show();
            expect(dom.window.document.querySelector('[data-role="speakProviderBadge"]').textContent).toBe('Gemini');
            expect(dom.window.document.querySelector('[data-role="speakFallback"]')).toBeNull();
            dom.window.document.querySelector('[data-role="speakTarget"] .custom-select-button').click();
            expect(dom.window.document.querySelector('.custom-select-menu').textContent).toContain('Filipino');
            controller.hide();
        } finally {
            dom.window.close();
        }
    });
});
