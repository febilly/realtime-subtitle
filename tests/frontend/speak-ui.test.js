const { JSDOM } = require('jsdom');
const SettingsUI = require('../../static/js/settings-ui.js');
const AudioSourceUI = require('../../static/js/audio-source-ui.js');
const LanguageCatalog = require('../../static/js/language-catalog.js');
const LanguageUI = require('../../static/js/language-ui.js');
const SpeakUI = require('../../static/js/speak-ui.js');
const TokenStream = require('../../static/js/token-stream.js');
const Segmentation = require('../../static/js/segmentation.js');
const RenderModel = require('../../static/js/render-model.js');
const RenderHtml = require('../../static/js/render-html.js');
const RefineState = require('../../static/js/refine-state.js');
const SubtitleSession = require('../../static/js/subtitle-session.js');
const SubtitleRenderer = require('../../static/js/subtitle-renderer.js');

function buildSpeakDom() {
    return new JSDOM(`<!doctype html><html><body>
        <div id="subtitleContainer">
            <div class="empty-state">Waiting...</div>
        </div>
        <button id="speakBar" class="speak-bar" type="button" hidden>
            <span class="speak-bar-status-dot"></span>
            <span id="speakBarStatusText"></span>
        </button>
        <button id="audioSourceButton" type="button"></button>
        <button id="speakButton" type="button"></button>
    </body></html>`, { url: 'http://127.0.0.1:8080/' });
}

describe('SpeakUI single-line status bar and symmetric popover', () => {
    it('keeps the online engine preference when the offline runtime uses local ASR', () => {
        const dom = buildSpeakDom();
        const storage = dom.window.localStorage;
        storage.setItem('speakSettings.v1', JSON.stringify({ asr_provider: 'gemini' }));
        const ui = SpeakUI.create({
            document: dom.window.document, window: dom.window, storage, settingsUI: SettingsUI,
            isOffline: () => true,
        });
        ui.handleWsFrame({ type: 'speak_config', config: { asr_provider: 'local', target_language: 'ko' } });
        expect(ui.getConfig().asr_provider).toBe('local');
        expect(JSON.parse(storage.getItem('speakSettings.v1'))).toMatchObject({
            asr_provider: 'gemini', target_language: 'ko',
        });
        dom.window.close();
    });

    it('renders symmetric popover with starred pickers, toggles Speak, applies changes, and opens more settings', async () => {
        const dom = buildSpeakDom();
        const { document } = dom.window;
        let currentCfg = {
            enabled: false,
            asr_provider: 'qwen',
            mode: 'translate',
            microphone_device_id: '',
            target_language: 'ja',
            fallback_language: '',
        };
        const fetchMock = vi.fn(async (url, init) => {
            if (url === '/microphones') {
                return {
                    ok: true,
                    json: async () => ({
                        available: true,
                        default: { id: 'mic-0', name: 'Default Mic' },
                        devices: [{ id: 'mic-1', name: 'USB Mic' }],
                    }),
                };
            }
            if (url === '/speak/config' && init?.method === 'POST') {
                currentCfg = { ...currentCfg, ...JSON.parse(init.body) };
            }
            return {
                ok: true,
                json: async () => ({
                    status: 'ok',
                    config: currentCfg,
                    status_info: {},
                    env: { dashscope_env_present: false, llm_env_present: false },
                }),
            };
        });
        const catalog = LanguageCatalog.create();
        const languageUi = LanguageUI.create({
            document,
            window: dom.window,
            storage: dom.window.localStorage,
            t: (key) => key,
            catalog,
            getState: () => ({ currentTranslationTargetLang: 'zh', defaultTranslationTargetLang: 'zh' }),
        });
        const onMore = vi.fn();
        const onSpeakUpdate = vi.fn();
        const speakUi = SpeakUI.create({
            document,
            window: dom.window,
            fetch: fetchMock,
            storage: dom.window.localStorage,
            t: (key) => key,
            settingsUI: SettingsUI,
            languageUI: languageUi,
            button: document.getElementById('speakButton'),
            speakBar: document.getElementById('speakBar'),
            onOpenMoreSettings: onMore,
            onSpeakUpdate,
        });
        speakUi.init();

        await speakUi.showPopover();
        expect(speakUi.isOpen()).toBe(true);
        expect(document.getElementById('speakMasterToggle')).not.toBeNull();
        expect(document.getElementById('speakShowOriginalPopoverToggle')).not.toBeNull();
        expect(document.getElementById('speakFollowMutePopoverToggle')).not.toBeNull();
        expect(document.getElementById('speakFollowMutePopoverLabel').closest('label').getAttribute('title'))
            .toBe('settings_speak_follow_mute_tooltip');
        expect(document.querySelector('#speakFollowMutePopoverLabel .audio-tooltip-underline')).not.toBeNull();
        expect(document.getElementById('applySpeakSettings')).not.toBeNull();
        expect(document.querySelector('.speak-env-warning')).toBeNull();

        // Click master switch and chatbox switches -> drafted only (does NOT apply immediately), popover stays open
        document.getElementById('speakMasterToggle').click();
        document.getElementById('speakShowOriginalPopoverToggle').click();
        document.getElementById('speakFollowMutePopoverToggle').click();
        await new Promise((r) => setTimeout(r, 0));
        expect(currentCfg.enabled).toBe(false);
        expect(currentCfg.show_original_in_chatbox).toBeUndefined();
        expect(currentCfg.follow_vrchat_mute).toBeUndefined();
        expect(speakUi.isOpen()).toBe(true);

        // Clicking Apply commits the switches and closes the popover
        document.getElementById('applySpeakSettings').click();
        await new Promise((r) => setTimeout(r, 0));
        expect(currentCfg.enabled).toBe(true);
        expect(currentCfg.show_original_in_chatbox).toBe(false);
        expect(currentCfg.follow_vrchat_mute).toBe(true);
        expect(speakUi.isOpen()).toBe(false);
        expect(document.getElementById('speakBar').hidden).toBe(false);

        // Speak update forwards to unified subtitle pipeline callback
        speakUi.handleWsFrame({
            type: 'speak_update',
            utterance_id: 'spk-1',
            source: '你好',
            translation: 'こんにちは',
            source_language: 'zh',
            target_language: 'ja',
            is_final: true,
        });
        expect(onSpeakUpdate).toHaveBeenCalledTimes(1);

        // Reopen popover and verify "More settings ->" opens settings on the 'speak' tab
        await speakUi.showPopover();
        document.getElementById('speakMoreSettingsButton').click();
        expect(onMore).toHaveBeenCalledWith('speak');
        expect(speakUi.isOpen()).toBe(false);
        dom.window.close();
    });

    it('renders own speech via unified SubtitleSession/SubtitleRenderer without greying out in hybrid mode', () => {
        const dom = buildSpeakDom();
        const { document } = dom.window;
        const container = document.getElementById('subtitleContainer');
        const session = SubtitleSession.create({
            TokenStream,
            RenderModel,
            RefineState,
            translationUiMode: 'hybrid',
        });
        session.noteHybridBoundary();
        const renderer = SubtitleRenderer.create({
            document,
            container,
            session,
            scroll: { capture: () => ({}), restoreAfterEmpty: () => {}, completeRender: () => {}, reset: () => {} },
            furiganaService: { getCached: () => undefined, request: () => {}, clearPending: () => {} },
            RenderModel,
            RenderHtml,
            Segmentation,
            t: (key) => (key === 'speak_me_badge' ? '我' : key),
            escapeHtml: (s) => String(s),
            getViewState: () => ({
                displayMode: 'both',
                translationUiMode: 'hybrid',
                translateMode: true,
                speakerDiarizationEnabled: true,
                hideSpeakerLabels: false,
                flowDirection: 'up',
            }),
        });

        session.applySpeakUpdate({
            utterance_id: 'spk-99',
            source: '好呀，我马上过去！',
            source_language: 'zh',
            translation: 'いいですね、すぐ行きます！',
            target_language: 'ja',
            is_final: true,
        });
        renderer.render();

        const selfBadge = container.querySelector('.speaker-label.speaker-self');
        expect(selfBadge).not.toBeNull();
        expect(selfBadge.textContent).toBe('我');
        expect(container.textContent).toContain('好呀，我马上过去！');
        expect(container.textContent).toContain('いいですね、すぐ行きます！');
        // Finalized own speech is NOT greyed out by Listen's hybrid interim class
        expect(container.querySelector('.subtitle-line--stt-interim')).toBeNull();

        // Clearing the session removes Speak rows and resets speak order/revision tracking
        session.clear();
        renderer.clearSession();
        expect(session.buildRenderTokens()).toEqual([]);
        expect(session.getDebugState().localSegments).toEqual([]);

        const reapplied = session.applySpeakUpdate({
            utterance_id: 'spk-99',
            source: '重启后的新发言',
            source_language: 'zh',
            translation: 'New line after restart',
            target_language: 'en',
            is_final: true,
        });
        expect(reapplied.changed).toBe(true);
        expect(session.getDebugState().localSegments[0].revision).toBe(1);
        dom.window.close();
    });

    it('uses translate vs recognize titles for button, status bar, and popover based on mode and translation availability', async () => {
        const dom = buildSpeakDom();
        const { document } = dom.window;
        let translationDisabled = false;
        const button = document.getElementById('speakButton');
        const speakBar = document.getElementById('speakBar');
        const speakUi = SpeakUI.create({
            document,
            window: dom.window,
            fetch: async (url) => ({
                ok: true,
                json: async () => (url === '/microphones'
                    ? { available: true, default: null, devices: [] }
                    : { status: 'ok', config: speakUi.getConfig(), status_info: {}, env: {} }),
            }),
            storage: dom.window.localStorage,
            t: (key) => key,
            settingsUI: SettingsUI,
            button,
            speakBar,
            isTranslationDisabled: () => translationDisabled,
        });
        speakUi.init();

        expect(button.title).toBe('speak_button_off_translate');
        speakUi.handleWsFrame({ type: 'speak_config', config: { enabled: true, mode: 'translate' } });
        expect(button.title).toBe('speak_button_on_translate');
        expect(speakBar.querySelector('#speakBarStatusText').textContent).toBe('speak_popover_title · speak_status_listening');

        await speakUi.showPopover();
        expect(document.querySelector('.speak-popover .lang-popover-title').textContent).toBe('speak_popover_title');
        expect(document.querySelector('.speak-popover').getAttribute('aria-label')).toBe('speak_popover_title');

        speakUi.handleWsFrame({ type: 'speak_config', config: { mode: 'asr_only' } });
        expect(button.title).toBe('speak_button_on');
        expect(speakBar.querySelector('#speakBarStatusText').textContent).toBe('speak_popover_title_asr · speak_status_listening');
        expect(document.querySelector('.speak-popover .lang-popover-title').textContent).toBe('speak_popover_title_asr');
        expect(document.querySelector('.speak-popover').getAttribute('aria-label')).toBe('speak_popover_title_asr');
        expect(document.getElementById('speakShowOriginalPopoverToggle').disabled).toBe(true);
        expect(document.getElementById('speakShowOriginalPopoverToggle').closest('.popover-osc-row').getAttribute('aria-disabled')).toBe('true');
        expect(document.getElementById('speakShowOriginalPopoverToggle').closest('.popover-osc-row').title).toBe('disabled_reason_asr_only');
        expect(document.getElementById('speakFollowMutePopoverToggle').disabled).toBe(false);

        speakUi.handleWsFrame({ type: 'speak_status', paused: true, state: 'paused' });
        expect(button.title).toBe('speak_button_paused');
        speakUi.handleWsFrame({ type: 'speak_status', paused: false, muted_by_vrchat: true, state: 'muted' });
        expect(button.title).toBe('speak_button_muted');
        speakUi.handleWsFrame({ type: 'speak_status', muted_by_vrchat: false, state: 'error', error: 'boom' });
        expect(button.title).toBe('speak_button_error');

        translationDisabled = true;
        speakUi.handleWsFrame({ type: 'speak_config', config: { enabled: false, mode: 'translate' } });
        speakUi.handleWsFrame({ type: 'speak_status', state: 'idle', error: '' });
        expect(button.title).toBe('speak_button_off');
        expect(document.querySelector('.speak-popover .lang-popover-title').textContent).toBe('speak_popover_title_asr');

        speakUi.hidePopover();
        dom.window.close();
    });
});

describe('AudioSourceUI merged listen popover', () => {
    it('renders Listen switch, merged translation section, Listen OSC switch, and More settings link', async () => {
        const dom = buildSpeakDom();
        const { document } = dom.window;
        const onToggleListen = vi.fn();
        const onMore = vi.fn();
        const setOsc = vi.fn();
        const catalog = LanguageCatalog.create();
        const languageUi = LanguageUI.create({
            document,
            window: dom.window,
            storage: dom.window.localStorage,
            t: (key) => key,
            catalog,
            getState: () => ({ currentTranslationTargetLang: 'zh', defaultTranslationTargetLang: 'zh', twoWaySupported: true }),
        });
        const ui = AudioSourceUI.create({
            document,
            window: dom.window,
            t: (key) => key,
            settingsUI: SettingsUI,
            languageUI: languageUi,
            getLanguageState: () => ({ translationDisabled: false, twoWaySupported: true, defaultTranslationTargetLang: 'zh' }),
            getOscEnabled: () => false,
            setOscEnabled: setOsc,
            button: document.getElementById('audioSourceButton'),
            listenOnly: true,
            isVrchatPackEnabled: () => true,
            isListenActive: () => true,
            onToggleListen,
            onOpenMoreSettings: onMore,
            fetch: async (url) => {
                if (url === '/audio-source') {
                    return {
                        ok: true,
                        json: async () => ({
                            status: 'ok',
                            source: 'system',
                            settings: {
                                desktop_enabled: true, microphone_enabled: false, desktop_mode: 'output',
                                output_device_id: '', microphone_device_id: '', window: null, remember: false,
                            },
                        }),
                    };
                }
                return { ok: true, json: async () => ({ available: true, devices: [], windows: [] }) };
            },
        });

        await ui.show();
        expect(document.getElementById('listenMasterToggle')).not.toBeNull();
        expect(document.getElementById('audio-microphone_enabled')).toBeNull();
        expect(document.querySelector('.listen-lang-section')).toBeNull();
        expect(document.getElementById('listenOscPopoverToggle')).not.toBeNull();
        expect(document.getElementById('listenMoreSettingsButton')).not.toBeNull();

        // Cancel discards a switch without touching the active capture.
        document.getElementById('listenMasterToggle').click();
        document.getElementById('applyAudioSettings').previousElementSibling.click();
        expect(onToggleListen).not.toHaveBeenCalled();
        expect(ui.isOpen()).toBe(false);

        await ui.show();
        const toggle = document.getElementById('listenMasterToggle');
        expect(toggle.getAttribute('aria-checked')).toBe('true');
        toggle.click();
        expect(onToggleListen).not.toHaveBeenCalled();
        expect(ui.isOpen()).toBe(true);

        // A failed Apply keeps the draft available for retry.
        onToggleListen.mockRejectedValueOnce(new Error('unavailable'));
        expect(await ui.applyDraft()).toBe(false);
        expect(ui.isOpen()).toBe(true);
        expect(toggle.getAttribute('aria-checked')).toBe('false');
        expect(onToggleListen).toHaveBeenCalledWith(false);
        onToggleListen.mockClear();
        document.getElementById('applyAudioSettings').click();
        await new Promise((r) => setTimeout(r, 0));
        expect(onToggleListen).toHaveBeenCalledTimes(1);
        expect(onToggleListen).toHaveBeenCalledWith(false);
        expect(ui.isOpen()).toBe(false);

        // Reopen and verify "More settings ->" opens settings on the 'listen' tab
        await ui.show();
        document.getElementById('listenMoreSettingsButton').click();
        expect(onMore).toHaveBeenCalledWith('listen');
        dom.window.close();
    });

    it('shows immediate busy state and optimistic button/bar feedback when applying Speak toggle, and rolls back on failure', async () => {
        const dom = buildSpeakDom();
        const { document } = dom.window;
        let resolveReq;
        let rejectReq;
        const fetchMock = vi.fn(async (url, init = {}) => {
            if (url === '/speak/config' && init.method === 'POST') {
                return new Promise((resolve, reject) => {
                    resolveReq = resolve;
                    rejectReq = reject;
                });
            }
            if (url === '/speak/config') {
                return {
                    ok: true,
                    json: async () => ({
                        status: 'ok',
                        config: { enabled: false, mode: 'translate' },
                        status: { enabled: false, state: 'idle', paused: false, muted_by_vrchat: false, error: '' },
                        env: {},
                    }),
                };
            }
            return { ok: true, json: async () => ({ available: true, default: null, devices: [] }) };
        });
        const onToast = vi.fn();
        const speakUi = SpeakUI.create({
            document,
            window: dom.window,
            fetch: fetchMock,
            storage: dom.window.localStorage,
            t: (key) => key,
            settingsUI: SettingsUI,
            button: document.getElementById('speakButton'),
            speakBar: document.getElementById('speakBar'),
            onToast,
        });
        speakUi.init();
        await speakUi.showPopover();
        document.getElementById('speakMasterToggle').click();
        const applyBtn = document.getElementById('applySpeakSettings');
        applyBtn.click();

        // Immediately before the POST resolves: button is busy, sidebar button and status bar reflect connecting.
        const busyBtn = document.getElementById('applySpeakSettings');
        expect(busyBtn.disabled).toBe(true);
        expect(busyBtn.classList.contains('is-busy')).toBe(true);
        expect(busyBtn.getAttribute('aria-busy')).toBe('true');
        expect(document.getElementById('speakButton').classList.contains('speak-active')).toBe(true);
        expect(document.getElementById('speakBar').hidden).toBe(false);
        expect(document.getElementById('speakBarStatusText').textContent).toContain('speak_status_connecting');

        // Failure rolls back optimistic visuals and clears busy state.
        rejectReq(new Error('boom'));
        await new Promise((r) => setTimeout(r, 0));
        await new Promise((r) => setTimeout(r, 0));
        expect(document.getElementById('speakButton').classList.contains('speak-active')).toBe(false);
        expect(document.getElementById('speakBar').hidden).toBe(true);
        expect(document.getElementById('applySpeakSettings').disabled).toBe(false);
        expect(document.getElementById('applySpeakSettings').classList.contains('is-busy')).toBe(false);
        expect(onToast).toHaveBeenCalledWith('boom', 'error');

        // Success applies real config and closes popover.
        document.getElementById('applySpeakSettings').click();
        expect(document.getElementById('applySpeakSettings').classList.contains('is-busy')).toBe(true);
        resolveReq({
            ok: true,
            json: async () => ({
                status: 'ok',
                config: { enabled: true, mode: 'translate' },
                status: { enabled: true, state: 'listening', paused: false, muted_by_vrchat: false, error: '' },
                env: {},
            }),
        });
        await new Promise((r) => setTimeout(r, 0));
        await new Promise((r) => setTimeout(r, 0));
        expect(speakUi.isOpen()).toBe(false);
        expect(document.getElementById('speakButton').classList.contains('speak-active')).toBe(true);
        expect(document.getElementById('speakBar').hidden).toBe(false);
        dom.window.close();
    });

    it('shows immediate busy spinner and optimistic Listen state on AudioSourceUI Apply, rolling back on failure', async () => {
        const dom = new JSDOM('<!doctype html><html><body><button id="audioSourceButton" type="button"></button></body></html>');
        const { document } = dom.window;
        let rejectToggle;
        const onListenOptimistic = vi.fn();
        const onToggleListen = vi.fn(() => new Promise((_, reject) => { rejectToggle = reject; }));
        const ui = AudioSourceUI.create({
            document,
            window: dom.window,
            t: (key) => key,
            settingsUI: SettingsUI,
            button: document.getElementById('audioSourceButton'),
            listenOnly: true,
            isVrchatPackEnabled: () => true,
            isListenActive: () => true,
            onListenOptimistic,
            onToggleListen,
            fetch: async (url) => {
                if (url === '/audio-source') {
                    return {
                        ok: true,
                        json: async () => ({
                            source: 'system',
                            settings: {
                                desktop_enabled: true, microphone_enabled: false, desktop_mode: 'output',
                                output_device_id: '', microphone_device_id: '', window: null, remember: true,
                            },
                        }),
                    };
                }
                return { ok: true, json: async () => ({ available: true, devices: [], windows: [] }) };
            },
        });
        await ui.show();
        document.getElementById('listenMasterToggle').click();
        const applyBtn = document.getElementById('applyAudioSettings');
        applyBtn.click();

        expect(applyBtn.disabled).toBe(true);
        expect(applyBtn.classList.contains('is-busy')).toBe(true);
        expect(applyBtn.getAttribute('aria-busy')).toBe('true');
        expect(onListenOptimistic).toHaveBeenCalledWith(false);

        rejectToggle(new Error('fail'));
        await new Promise((r) => setTimeout(r, 0));
        await new Promise((r) => setTimeout(r, 0));
        expect(onListenOptimistic).toHaveBeenLastCalledWith(null);
        expect(document.getElementById('applyAudioSettings').disabled).toBe(false);
        expect(document.getElementById('applyAudioSettings').classList.contains('is-busy')).toBe(false);
        expect(ui.isOpen()).toBe(true);
        dom.window.close();
    });
});
