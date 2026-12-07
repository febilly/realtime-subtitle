const { JSDOM } = require('jsdom');
const SettingsUI = require('../../static/js/settings-ui.js');
const AudioSourceUI = require('../../static/js/audio-source-ui.js');
const SpeakUI = require('../../static/js/speak-ui.js');

function buildSpeakDom() {
    return new JSDOM(`
        <div id="subtitleContainer"><div class="empty-state">Waiting</div></div>
        <button id="speakButton" type="button"><span class="source-status-dot"></span></button>
        <section id="speakBar" hidden>
            <div class="speak-bar-header">
                <span class="speak-bar-status-dot"></span>
                <span id="speakBarStatusText"></span>
                <span class="speak-meter">
                    <span class="speak-meter-bar"></span>
                    <span class="speak-meter-bar"></span>
                    <span class="speak-meter-bar"></span>
                </span>
                <span class="speak-bar-timer" hidden></span>
                <button id="speakBarSettingsButton" type="button"></button>
                <button id="speakBarCollapseButton" type="button"></button>
            </div>
            <div id="speakBarBody">
                <div id="speakBarSource"></div>
                <div id="speakBarTranslation"></div>
                <span id="speakBarOscBadge" hidden></span>
                <div id="speakQuickLangs"></div>
            </div>
        </section>
    `, { url: 'http://localhost' });
}

describe('SpeakUI popover and bottom speak bar', () => {
    it('renders Yakutan simple mode popover, toggles Speak, and jumps to more settings', async () => {
        const dom = buildSpeakDom();
        const { document } = dom.window;
        let currentCfg = {
            enabled: false,
            asr_provider: 'qwen',
            local_translation_model: 'local',
            mode: 'translate',
            microphone_device_id: '',
            target_language: 'ja',
            secondary_target_language: '',
            fallback_language: 'en',
            smart_target_primary: false,
            quick_languages: ['ja', 'en', 'ko', 'zh'],
        };
        const fetchMock = vi.fn(async (url, init = {}) => {
            if (url === '/microphones') {
                return { ok: true, json: async () => ({ available: true, default: { id: 'm1', name: 'Mic 1' }, devices: [{ id: 'm1', name: 'Mic 1' }] }) };
            }
            if (url === '/speak/config' && init.method === 'POST') {
                currentCfg = { ...currentCfg, ...JSON.parse(init.body) };
            }
            if (url === '/speak/target-language' && init.method === 'POST') {
                currentCfg = { ...currentCfg, ...JSON.parse(init.body) };
            }
            return {
                ok: true,
                json: async () => ({
                    status: 'ok',
                    config: currentCfg,
                    status_info: {},
                    env: { dashscope_env_present: false, deepseek_env_present: false },
                }),
            };
        });
        const onMore = vi.fn();
        const speakUi = SpeakUI.create({
            document,
            window: dom.window,
            fetch: fetchMock,
            storage: dom.window.localStorage,
            t: (key) => key,
            settingsUI: SettingsUI,
            button: document.getElementById('speakButton'),
            speakBar: document.getElementById('speakBar'),
            subtitleContainer: document.getElementById('subtitleContainer'),
            onOpenMoreSettings: onMore,
        });
        speakUi.init();

        await speakUi.showPopover();
        expect(speakUi.isOpen()).toBe(true);
        expect(document.getElementById('speakMasterToggle')).not.toBeNull();
        expect(document.querySelector('.speak-env-warning')).not.toBeNull();

        // Click master switch to enable Speak
        document.getElementById('speakMasterToggle').click();
        await new Promise((r) => setTimeout(r, 0));
        expect(currentCfg.enabled).toBe(true);
        expect(document.getElementById('speakBar').hidden).toBe(false);

        // Quick target language chip switches via /speak/target-language
        const enChip = document.querySelector('.speak-lang-chip[data-lang="en"]');
        expect(enChip).not.toBeNull();
        enChip.click();
        await new Promise((r) => setTimeout(r, 0));
        expect(fetchMock).toHaveBeenCalledWith(
            '/speak/target-language',
            expect.objectContaining({ method: 'POST' }),
        );

        // "More settings ->" opens settings on the 'speak' tab
        document.getElementById('speakMoreSettingsButton').click();
        expect(onMore).toHaveBeenCalledWith('speak');
        expect(speakUi.isOpen()).toBe(false);
        dom.window.close();
    });

    it('updates speak bar and inline self timeline on speak_update WebSocket frames', () => {
        const dom = buildSpeakDom();
        const { document } = dom.window;
        const speakUi = SpeakUI.create({
            document,
            window: dom.window,
            fetch: vi.fn(),
            storage: dom.window.localStorage,
            t: (key) => key,
            settingsUI: SettingsUI,
            button: document.getElementById('speakButton'),
            speakBar: document.getElementById('speakBar'),
            subtitleContainer: document.getElementById('subtitleContainer'),
        });
        speakUi.init();

        speakUi.handleWsFrame({
            type: 'speak_update',
            utterance_id: 'spk-1',
            source: '你好',
            translation: 'こんにちは',
            is_final: true,
            sent_to_osc: true,
        });

        expect(document.getElementById('speakBar').hidden).toBe(false);
        expect(document.getElementById('speakBarSource').textContent).toBe('你好');
        expect(document.getElementById('speakBarTranslation').textContent).toBe('こんにちは');
        const bubble = document.querySelector('.speak-timeline-entry[data-utterance-id="spk-1"]');
        expect(bubble).not.toBeNull();
        expect(bubble.querySelector('.speak-timeline-translation').textContent).toBe('こんにちは');
        dom.window.close();
    });
});

describe('AudioSourceUI listenOnly mode', () => {
    it('hides microphone section and renders top Listen switch + More settings link', async () => {
        const dom = new JSDOM('<button id="audio"></button>', { url: 'http://localhost' });
        const { document } = dom.window;
        const fetchMock = vi.fn(async (url) => {
            if (url === '/audio-source') {
                return { ok: true, json: async () => ({ source: 'system', settings: { desktop_enabled: true, microphone_enabled: false, desktop_mode: 'output', output_device_id: '', microphone_device_id: '', window: null, remember: false } }) };
            }
            if (url === '/audio-windows') return { ok: true, json: async () => ({ available: true, windows: [] }) };
            return { ok: true, json: async () => ({ available: true, devices: [] }) };
        });
        const onToggleListen = vi.fn();
        const onOpenMore = vi.fn();
        const ui = AudioSourceUI.create({
            document,
            window: dom.window,
            fetch: fetchMock,
            settingsUI: SettingsUI,
            t: (k) => k,
            button: document.getElementById('audio'),
            listenOnly: true,
            isListenActive: () => true,
            onToggleListen,
            onOpenMoreSettings: onOpenMore,
        });
        await ui.show();
        expect(document.getElementById('listenMasterToggle')).not.toBeNull();
        expect(document.getElementById('audio-microphone_enabled')).toBeNull();
        document.getElementById('listenMasterToggle').click();
        expect(onToggleListen).toHaveBeenCalledWith(false);
        document.getElementById('listenMoreSettingsButton').click();
        expect(onOpenMore).toHaveBeenCalledWith('listen');
        dom.window.close();
    });
});
