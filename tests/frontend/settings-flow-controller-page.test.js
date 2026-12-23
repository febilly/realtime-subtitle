const { createPageHarness, defaultFetchResponse } = require('./helpers/page-harness');

describe('standalone settings flow', () => {
    it('opens the dedicated window from the gear without rendering a drawer', async () => {
        const page = await createPageHarness();
        try {
            page.document.getElementById('settingsButton').click();
            expect(page.openedSettings()).toEqual(['listen']);
            expect(page.document.getElementById('settingsOverlay')).toBeNull();
            expect(page.document.getElementById('settingsPanel')).toBeNull();
        } finally {
            page.close();
        }
    });

    it('opens standalone settings when startup requires a direct provider key', async () => {
        const page = await createPageHarness({
            uiConfig: { relay_available: false, setup_required: true },
        });
        try {
            expect(page.openedSettings()).toContain('listen');
        } finally {
            page.close();
        }
    });

    it('opens the Listen and Speak sections from their audio controls', async () => {
        const page = await createPageHarness({
            localStorage: {
                'featurePacks.v1': JSON.stringify({ version: 1, confirmed: true, enabled: { vrchat: true } }),
            },
        });
        try {
            const doc = page.document;
            doc.getElementById('audioSourceButton').click();
            await page.flush();
            doc.getElementById('listenMoreSettingsButton').click();
            doc.getElementById('speakButton').click();
            await page.flush();
            doc.getElementById('speakMoreSettingsButton').click();
            expect(page.openedSettings()).toEqual(['listen', 'speak']);
        } finally {
            page.close();
        }
    });

    it('opens the standalone page synchronously in browser-only mode', async () => {
        const open = vi.fn(() => ({ focus: vi.fn() }));
        const page = await createPageHarness({
            initialUiConfig: { settings_window_available: false },
            setupWindow: (window) => { window.open = open; },
        });
        try {
            page.document.getElementById('settingsButton').click();
            expect(open).toHaveBeenCalledWith('/settings#listen', 'realtime-subtitle-settings', expect.any(String));
            expect(page.openedSettings()).toEqual([]);
        } finally {
            page.close();
        }
    });

    it('keeps the draft on returning to settings and discards it when asked to close', async () => {
        const page = await createPageHarness({ page: 'settings' });
        const close = vi.spyOn(page.window, 'close').mockImplementation(() => {});
        try {
            const doc = page.document;
            const toggle = doc.getElementById('listenAutoRestartToggle');
            const modal = doc.getElementById('unsavedCloseModal');
            const original = toggle.checked;
            toggle.click();
            page.window.SettingsApp.requestClose();
            expect(modal.hidden).toBe(false);
            doc.getElementById('unsavedCloseBackBtn').click();
            expect(modal.hidden).toBe(true);
            expect(toggle.checked).toBe(!original);
            expect(close).not.toHaveBeenCalled();

            page.window.SettingsApp.requestClose();
            doc.getElementById('unsavedCloseDiscardBtn').click();
            expect(toggle.checked).toBe(original);
            expect(page.window.localStorage.getItem('autoRestartEnabled')).toBe(String(original));
            expect(close).toHaveBeenCalledOnce();
        } finally {
            close.mockRestore();
            page.close();
        }
    });
});


describe('Listen and Speak preferences', () => {
    it('discards switches without applying them and stops Listen only on confirmation', async () => {
        const page = await createPageHarness({ page: 'settings', featurePacks: { vrchat: true } });
        try {
            const doc = page.document;
            const listen = doc.getElementById('listenEnabledToggle');
            const speak = doc.getElementById('speakEnabledToggle');
            const writes = () => page.fetchCalls.filter(([url, req]) =>
                req?.method === 'POST' && ['/listen/enabled', '/speak/config', '/feature-packs'].includes(url));
            listen.click();
            speak.click();
            doc.querySelector('#aboutPacksList input').click();
            await page.flush();
            expect(writes()).toEqual([]);
            doc.getElementById('unsavedDiscardBtn').click();
            expect(listen.checked).toBe(true);
            expect(speak.checked).toBe(false);
            expect(writes()).toEqual([]);
            listen.click();
            expect(writes()).toEqual([]);
            doc.getElementById('unsavedConfirmBtn').click();
            await page.flush();
            expect(writes()).toHaveLength(1);
            expect(writes()[0][0]).toBe('/listen/enabled');
            expect(JSON.parse(writes()[0][1].body)).toEqual({ enabled: false });
        } finally {
            page.close();
        }
    });

    it('keeps speaker labels in place, limits them to Soniox and separates model and pack settings', async () => {
        const page = await createPageHarness({
            page: 'settings',
            featurePacks: { vrchat: true },
            uiConfig: { provider: 'gemini', mode: 'relay', relay_available: true, speaker_diarization_enabled: false },
        });
        try {
            const doc = page.document;
            const labels = doc.getElementById('listenSpeakerLabelsToggle');
            expect(labels.disabled).toBe(true);
            expect(labels.closest('[hidden]')).toBeNull();
            expect(doc.getElementById('listenSleepSilenceRange').closest('details')).toBeNull();
            expect(doc.getElementById('accountByokSection').hidden).toBe(true);
            expect(doc.getElementById('speakQwenPills')).toBeNull();
            doc.querySelector('#listenProviderSeg [data-val="soniox"]').click();
            expect(labels.disabled).toBe(false);
            doc.getElementById('listenProviderLocalBtn').click();
            expect(labels.disabled).toBe(true);
            doc.getElementById('navModels').click();
            expect(doc.querySelector('.settings-page.active #localInferenceSection')).toBeTruthy();
            doc.getElementById('navPacks').click();
            expect(doc.querySelector('.settings-page.active #aboutPacksList')).toBeTruthy();
            expect([...doc.querySelectorAll('#speakAsrProviderSeg button')].map(el => el.dataset.val))
                .toEqual(['qwen', 'gemini', 'self_hosted']);
        } finally {
            page.close();
        }
    });

    it('does not apply newly hidden mic, OSC or VR switches when disabling VRChat', async () => {
        const page = await createPageHarness({
            page: 'settings',
            fetch: async (url, request) => {
                const response = defaultFetchResponse(url, { ...request, featurePacks: { vrchat: true } });
                if (url === '/vr-overlay') response.json = async () => ({ available: true });
                return response;
            },
        });
        try {
            const doc = page.document;
            for (const id of ['speakEnabledToggle', 'listenOscToggle', 'outputListenVrToggle']) {
                doc.getElementById(id).click();
            }
            const pack = doc.querySelector('#aboutPacksList input');
            pack.click();
            expect(doc.getElementById('navSpeak').hidden).toBe(true);
            pack.click();
            expect(doc.getElementById('speakEnabledToggle').checked).toBe(true);
            pack.click();
            const writes = () => page.fetchCalls.filter(([url, req]) => req?.method === 'POST'
                && ['/speak/config', '/feature-packs', '/osc-translation', '/vr-overlay'].includes(url));
            expect(writes()).toHaveLength(0);
            doc.getElementById('unsavedConfirmBtn').click();
            await page.flush();
            expect(writes().map(([url]) => url)).toEqual(['/feature-packs']);
        } finally {
            page.close();
        }
    });

    it('tracks the draft provider for language variants and Soniox-only settings', async () => {
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                provider: 'gemini', translation_target_lang: 'zh-hant',
                env_key_present: { soniox: true, gemini: true },
                provider_languages: { gemini: ['zh-hans', 'zh-hant', 'en'], soniox: ['en', 'zh'] },
                capabilities: { segment_mode: false }, interrupt_repair_supported: false,
            },
        });
        try {
            const doc = page.document;
            const pickerValue = () => doc.querySelector('#listenTargetLangHost .custom-select').value;
            expect(pickerValue()).toBe('zh-hant');
            for (const provider of ['soniox', 'gemini']) {
                doc.querySelector('#listenProviderSeg [data-val="' + provider + '"]').click();
                expect(doc.getElementById('listenSegmentModeRow').hidden).toBe(provider !== 'soniox');
                expect(doc.getElementById('listenInterruptRepairRow').hidden).toBe(provider !== 'soniox');
                expect(pickerValue()).toBe(provider === 'soniox' ? 'zh' : 'zh-hant');
            }
        } finally {
            page.close();
        }
    });

    it('keeps pickers mounted on live state changes and gates inactive controls', async () => {
        const page = await createPageHarness({ page: 'settings', featurePacks: { vrchat: true } });
        try {
            const doc = page.document;
            const picker = doc.querySelector('#speakTargetLangHost button');
            const target = doc.querySelector('#listenTargetLangHost button');
            await page.emitFrame({ type: 'speak_status', state: 'speaking', enabled: true });
            await page.emitFrame({ type: 'recognition_paused', paused: true });
            expect(doc.querySelector('#speakTargetLangHost button')).toBe(picker);
            expect(doc.querySelector('#listenTargetLangHost button')).toBe(target);
            expect(doc.getElementById('speakEnabledToggle').checked).toBe(true);
            expect(doc.getElementById('outputVrAttachSelect').disabled).toBe(true);
            expect(doc.getElementById('outputVrResetBtn').disabled).toBe(true);
            const vadToggle = doc.getElementById('speakVadEnabledToggle');
            expect(vadToggle.disabled).toBe(true);
            expect(vadToggle.checked).toBe(true);
            expect(doc.getElementById('speakVadThresholdRange').disabled).toBe(false);
            expect(doc.getElementById('speakTailProtectionRange').disabled).toBe(false);
            expect(doc.getElementById('speakVadSilenceRange').disabled).toBe(false);
            for (const [id, markId, outId, nonDefault, expectedOut] of [
                ['speakVadSilenceRange', 'speakVadSilenceDefaultMark', 'speakVadSilenceOut', '1.2', '1.2 s'],
                ['speakVadThresholdRange', 'speakVadThresholdDefaultMark', 'speakVadThresholdOut', '0.7', '0.70'],
                ['speakTailProtectionRange', 'speakTailProtectionDefaultMark', 'speakTailProtectionOut', '300', '300 ms'],
            ]) {
                const slider = doc.getElementById(id);
                const mark = doc.getElementById(markId);
                expect(slider.closest('.slider-card.range-field')).not.toBeNull();
                expect(slider.closest('.range-track')).not.toBeNull();
                expect(mark.classList.contains('is-current')).toBe(true);
                slider.value = nonDefault;
                slider.dispatchEvent(new page.window.Event('input', { bubbles: true }));
                expect(doc.getElementById(outId).textContent).toBe(expectedOut);
                expect(mark.classList.contains('is-current')).toBe(false);
                expect(slider.parentElement.style.getPropertyValue('--fill')).toMatch(/%$/);
            }
            doc.getElementById('speakAsrSelfHostedBtn').click();
            expect(doc.getElementById('speakMoreDetails').hidden).toBe(false);
            expect(doc.getElementById('speakMoreSliderGrid').hidden).toBe(false);
            expect(vadToggle.disabled).toBe(true);
            expect(vadToggle.checked).toBe(true);
            expect(doc.getElementById('speakTailProtectionRange').disabled).toBe(false);
            expect(doc.getElementById('speakVadSilenceRange').disabled).toBe(true);
            expect(doc.getElementById('speakVadThresholdRange').disabled).toBe(true);
            expect(doc.getElementById('speakHotwordsEnabledToggle').disabled).toBe(true);
            expect(doc.getElementById('speakHotwordsInput').disabled).toBe(true);
        } finally {
            page.close();
        }
    });

    it('locks both providers to the local deployment when offline', async () => {
        const page = await createPageHarness({
            page: 'settings', featurePacks: { vrchat: true },
            uiConfig: { provider: 'local', offline_mode: true },
        });
        try {
            const doc = page.document;
            expect(doc.querySelectorAll('#speakAsrProviderSeg button[aria-disabled="true"]')).toHaveLength(2);
            expect(doc.getElementById('listenSleepSilenceRange').disabled).toBe(true);
            expect(doc.querySelector('#speakAsrProviderSeg .active').dataset.val).toBe('self_hosted');
            expect(doc.getElementById('speakQwenPills')).toBeNull();
            expect(doc.getElementById('accountByokSection').hidden).toBe(true);
        } finally {
            page.close();
        }
    });

    it('saves a remote mic without switching the cloud Listen provider', async () => {
        const page = await createPageHarness({
            page: 'settings',
            fetch: async (url, request) => {
                const response = defaultFetchResponse(url, { ...request, featurePacks: { vrchat: true } });
                if (url === '/speak/config') response.json = async () => ({
                    config: { enabled: true, asr_provider: 'qwen' },
                });
                if (url === '/local-inference/status') response.json = async () => ({
                    config: { backend: 'remote', server_url: 'ws://127.0.0.1:18775' },
                });
                return response;
            },
        });
        try {
            const doc = page.document;
            doc.getElementById('navSpeak').click();
            doc.getElementById('speakAsrSelfHostedBtn').click();
            expect(doc.getElementById('deploymentTag').classList.contains('active')).toBe(true);
            const address = doc.getElementById('localRemoteServerUrl');
            address.value = 'ws://127.0.0.1:18877';
            address.dispatchEvent(new page.window.Event('input', { bubbles: true }));
            doc.getElementById('unsavedConfirmBtn').click();
            await page.flush();
            const posts = page.fetchCalls.filter(([, req]) => req?.method === 'POST');
            const getBody = (path) => JSON.parse(posts.find(([url]) => url === path)[1].body);
            expect(getBody('/local-inference/config').server_url).toBe('ws://127.0.0.1:18877');
            expect(getBody('/speak/config').asr_provider).toBe('remote');
            expect(posts.some(([url]) => url === '/setup')).toBe(false);
        } finally {
            page.close();
        }
    });
});
