const { createPageHarness, defaultFetchResponse } = require('./helpers/page-harness');

describe('full-page audio window startup recovery', () => {
    it('updates the sidebar and open audio panel when another window changes capture', async () => {
        let source = 'system';
        const page = await createPageHarness({
            localStorage: {
                'featurePacks.v1': JSON.stringify({ version: 1, confirmed: true, enabled: { vrchat: false } }),
            },
            fetch: async (url, options) => {
                if (url === '/audio-source') return { ok: true, json: async () => ({ source }) };
                return defaultFetchResponse(url, options);
            },
        });
        try {
            const doc = page.document;
            doc.getElementById('audioSourceButton').click();
            await page.flush(6);
            const mic = doc.getElementById('audio-microphone_enabled');
            expect(mic.getAttribute('aria-checked')).toBe('false');
            source = 'mix';
            await page.emitFrame({ type: 'audio_source_changed' });
            expect(doc.querySelector('#audioSourceIcon use').getAttribute('href')).toMatch(/#blend$/);
            expect(mic.getAttribute('aria-checked')).toBe('true');
            expect(doc.querySelector('.audio-mix-hint').hidden).toBe(false);
            mic.click();
            source = 'microphone';
            await page.emitFrame({ type: 'audio_source_changed' });
            expect(doc.querySelector('#audioSourceIcon use').getAttribute('href')).toMatch(/#mic$/);
            expect(mic.getAttribute('aria-checked')).toBe('false');
            doc.getElementById('applyAudioSettings').previousElementSibling.click();
            expect(page.fetchCalls.some(([url, req]) => url === '/audio-source' && req?.method === 'POST')).toBe(false);
        } finally {
            page.close();
        }
    });

    it('hides the master toggle without the VRChat pack so unified capture stays enabled', async () => {
        const page = await createPageHarness({
            localStorage: {
                listenEnabled: 'false',
                'featurePacks.v1': JSON.stringify({ version: 1, confirmed: true, enabled: { vrchat: false } }),
            },
            uiConfig: { listen_enabled: false },
            fetch: async (url, options) => {
                if (url === '/listen/enabled') return { ok: true, json: async () => ({ enabled: true }) };
                return defaultFetchResponse(url, options);
            },
        });
        try {
            const doc = page.document;
            doc.getElementById('audioSourceButton').click();
            await page.flush(6);
            expect(doc.getElementById('listenMasterToggle')).toBeNull();
            expect(doc.getElementById('audio-microphone_enabled')).not.toBeNull();
            doc.getElementById('applyAudioSettings').click();
            await page.flush();
            expect(page.fetchCalls.some(([url]) => url === '/listen/enabled')).toBe(false);
        } finally {
            page.close();
        }
    });

    it.each([false, true])(
        'keeps startup recovery silent and flashes only while waiting (%j)', async (missing) => {
            const page = await createPageHarness({
                localStorage: {
                    'subtitleServer.v1': JSON.stringify({ mode: 'direct', modeChosen: true }),
                },
                fetch: async (url, options = {}) => {
                    if (url === '/audio-source') return { ok: true, json: async () => ({
                        source: 'system',
                        capture_error: missing ? 'Selected audio window is unavailable' : '',
                        settings: {
                            desktop_enabled: true, microphone_enabled: false, desktop_mode: 'window',
                            output_device_id: '', microphone_device_id: '', remember: true,
                            window: { pid: 42, hwnd: '84', created: '100', executable: 'C:\\player.exe', title: 'Player' },
                        },
                    }) };
                    if (url === '/audio-windows') return { ok: true, json: async () => ({ available: true, windows: [] }) };
                    return defaultFetchResponse(url, options);
                },
            });
            try {
                expect(page.document.querySelector('.audio-source-popover')).toBeNull();
                expect(page.document.getElementById('audioSourceButton').classList.contains('audio-window-waiting')).toBe(missing);
                expect(page.fetchCalls.filter(([url, init]) => url === '/audio-source' && init?.method === 'POST')).toHaveLength(0);
            } finally {
                page.close();
            }
        },
    );

    it('uses listen-only desktop popover on main window while moving mic controls to speak popover', async () => {
        const { MESSAGES } = require('../../static/i18n.js');
        expect(MESSAGES.zh.audio_follow_vrchat_mute).toBe('跟随VRChat中麦克风静音状态');
        expect(MESSAGES.zh.audio_follow_vrchat_mute_hint).toBe('请在VRChat中使用切换麦。请勿使用按键麦。');

        const page = await createPageHarness({
            localStorage: {
                'subtitleServer.v1': JSON.stringify({ mode: 'direct', modeChosen: true }),
                'featurePacks.v1': JSON.stringify({
                    version: 1,
                    confirmed: true,
                    isUpgrade: false,
                    enabled: { vrchat: true, learning: false, obs: false, transcript: false },
                }),
            },
            fetch: async (url, options = {}) => {
                if (url === '/audio-source') return { ok: true, json: async () => ({
                    source: 'system',
                    settings: {
                        desktop_enabled: true, microphone_enabled: false, desktop_mode: 'output',
                        output_device_id: '', microphone_device_id: '', follow_vrchat_mic_mute: false,
                        window: null, remember: false,
                    },
                }) };
                if (url === '/audio-windows') return { ok: true, json: async () => ({ available: true, windows: [] }) };
                return defaultFetchResponse(url, options);
            },
        });
        try {
            page.document.getElementById('audioSourceButton').click();
            await page.flush(6);
            // Listen popover is listen-only: master Listen toggle + desktop output/window + More Settings, no mic section
            expect(page.document.getElementById('listenMasterToggle')).not.toBeNull();
            expect(page.document.getElementById('listenMoreSettingsButton')).not.toBeNull();
            expect(page.document.getElementById('audio-follow_vrchat_mic_mute')).toBeNull();

            // Speak button opens the dedicated Microphone / Speak popover
            page.document.getElementById('speakButton').click();
            await page.flush(4);
            expect(page.document.getElementById('speakMasterToggle')).not.toBeNull();
            expect(page.document.getElementById('speakMoreSettingsButton')).not.toBeNull();
        } finally {
            page.close();
        }
    });

    it('opens the corresponding Listen or Speak popover when clicking links in the both-switches-off empty state', async () => {
        const page = await createPageHarness({
            localStorage: {
                listenEnabled: 'false',
                'subtitleServer.v1': JSON.stringify({ mode: 'direct', modeChosen: true }),
                'featurePacks.v1': JSON.stringify({
                    version: 1,
                    confirmed: true,
                    isUpgrade: false,
                    enabled: { vrchat: true, learning: false, obs: false, transcript: false },
                }),
            },
            uiConfig: { listen_enabled: false, speak_enabled: false },
            fetch: async (url, options = {}) => {
                if (url === '/audio-source') return { ok: true, json: async () => ({
                    source: 'system',
                    settings: {
                        desktop_enabled: true, microphone_enabled: false, desktop_mode: 'output',
                        output_device_id: '', microphone_device_id: '', follow_vrchat_mic_mute: false,
                        window: null, remember: false,
                    },
                }) };
                if (url === '/audio-windows') return { ok: true, json: async () => ({ available: true, windows: [] }) };
                return defaultFetchResponse(url, options);
            },
        });
        try {
            const doc = page.document;
            const listenLink = doc.querySelector('.empty-state button[data-empty-action="listen"]');
            const speakLink = doc.querySelector('.empty-state button[data-empty-action="speak"]');
            expect(listenLink).not.toBeNull();
            expect(speakLink).not.toBeNull();

            listenLink.click();
            await page.flush(6);
            expect(doc.querySelector('.audio-source-popover')).not.toBeNull();
            expect(doc.querySelector('.speak-popover')).toBeNull();

            speakLink.click();
            await page.flush(6);
            expect(doc.querySelector('.audio-source-popover')).toBeNull();
            expect(doc.querySelector('.speak-popover')).not.toBeNull();
        } finally {
            page.close();
        }
    });
});
