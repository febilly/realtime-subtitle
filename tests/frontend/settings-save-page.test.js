const { createPageHarness } = require('./helpers/page-harness');

function pathOf(url) {
    return new URL(String(url), 'http://localhost/').pathname;
}

function selectOption(page, id, value) {
    page.document.querySelector(`#${id} [data-val="${value}"]`).click();
}

describe('full-page settings save orchestration', () => {
    it('retries transient restart conflicts during save and restores the settings UI', async () => {
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                provider: 'soniox',
                env_key_present: { soniox: true, gemini: false },
                key_source: 'env',
                mode: 'direct',
                setup_required: false,
            },
            featurePacks: { vrchat: true },
        });
        const originalFetch = page.window.fetch;
        let listenPosts = 0;
        page.window.fetch = async (url, request = {}) => {
            if (pathOf(url) === '/listen/enabled' && request.method === 'POST') {
                listenPosts += 1;
                if (listenPosts === 1) {
                    return {
                        ok: false,
                        status: 503,
                        statusText: 'Service Unavailable',
                        json: async () => ({
                            status: 'error',
                            message: 'Recognition session is still shutting down; please retry.',
                        }),
                        text: async () => '',
                    };
                }
                return {
                    ok: true,
                    status: 200,
                    statusText: 'OK',
                    json: async () => ({ status: 'ok', enabled: false }),
                    text: async () => JSON.stringify({ status: 'ok', enabled: false }),
                };
            }
            return originalFetch(url, request);
        };
        const close = vi.spyOn(page.window, 'close').mockImplementation(() => {});
        try {
            const toggle = page.document.getElementById('listenEnabledToggle');
            toggle.checked = false;
            toggle.dispatchEvent(new page.window.Event('change'));
            page.document.getElementById('unsavedSaveBtn').click();
            await new Promise((resolve) => setTimeout(resolve, 120));
            await page.flush(12);

            expect(listenPosts).toBe(2);
            expect(close).not.toHaveBeenCalled();
            const toast = page.document.getElementById('settingsPageToast');
            expect(toast.hidden).toBe(false);
            expect(toast.textContent).not.toMatch(/shutting down|ignored|retry/i);
            expect(toast.classList.contains('error')).toBe(false);
            expect(page.document.getElementById('unsavedSaveBtn').disabled).toBe(false);
            expect(page.document.querySelector('.settings-shell').inert).toBe(false);
        } finally {
            close.mockRestore();
            page.close();
        }
    });

    it('saves a trimmed Gemini key in direct mode', async () => {
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                provider: 'soniox',
                env_key_present: { soniox: false, gemini: false },
                key_source: 'env',
                mode: 'direct',
                setup_required: false,
            },
        });
        const close = vi.spyOn(page.window, 'close').mockImplementation(() => {});
        try {
            const keyInput = page.document.getElementById('byokGeminiKey');
            keyInput.value = '  gemini-key  ';
            keyInput.dispatchEvent(new page.window.Event('input'));
            selectOption(page, 'listenProviderSeg', 'gemini');
            const beforeSave = page.fetchCalls.length;
            page.document.getElementById('unsavedConfirmBtn').click();
            await page.flush(12);

            const setupCall = page.fetchCalls.slice(beforeSave).find(([url]) => pathOf(url) === '/setup');
            expect(JSON.parse(setupCall[1].body)).toEqual({
                provider: 'gemini',
                mode: 'direct',
                api_key: 'gemini-key',
                ui_translation_mode: 'fast',
            });
            const provider = JSON.parse(page.window.localStorage.getItem('providerSettings.v1'));
            expect(provider).toMatchObject({
                providerOverride: 'gemini',
                keys: { gemini: 'gemini-key' },
            });
            expect(close).toHaveBeenCalledOnce();
        } finally {
            close.mockRestore();
            page.close();
        }
    });

    it('disables unconfigured direct providers with Account tooltip and blocks saving missing key', async () => {
        const initialProvider = { providerOverride: null, keys: {} };
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                provider: 'soniox',
                env_key_present: { soniox: false, gemini: false },
                key_source: 'env',
                mode: 'direct',
                setup_required: false,
            },
            localStorage: {
                'providerSettings.v1': JSON.stringify(initialProvider),
            },
        });
        const close = vi.spyOn(page.window, 'close').mockImplementation(() => {});
        try {
            const geminiBtn = page.document.querySelector('#listenProviderSeg [data-val="gemini"]');
            expect(geminiBtn.getAttribute('aria-disabled')).toBe('true');
            expect(geminiBtn.title).toContain('Account');
            geminiBtn.click();
            expect(page.document.querySelector('#listenProviderSeg .active').dataset.val).toBe('soniox');

            // Changing Soniox region forces /setup while Soniox key is missing -> rejected without closing
            const region = page.document.getElementById('byokSonioxRegion');
            region.value = 'eu';
            region.dispatchEvent(new page.window.Event('change'));
            const beforeSave = page.fetchCalls.length;
            page.document.getElementById('unsavedConfirmBtn').click();
            await page.flush(12);

            expect(page.fetchCalls.slice(beforeSave).some(([url]) => pathOf(url) === '/setup')).toBe(false);
            expect(close).not.toHaveBeenCalled();
            expect(page.document.getElementById('settingsPageToast').textContent)
                .toContain('Account');
        } finally {
            close.mockRestore();
            page.close();
        }
    });

    it('switches direct settings to relay login when the token is missing', async () => {
        const hostedConfig = {
            relay_available: true,
            server_url: 'https://relay.example',
            provider: 'soniox',
            env_key_present: { soniox: true, gemini: false },
            key_source: 'env',
            mode: 'direct',
            logged_in: false,
            setup_required: false,
        };
        const page = await createPageHarness({
            page: 'settings',
            initialUiConfig: hostedConfig,
            uiConfig: hostedConfig,
            localStorage: {
                'subtitleServer.v1': JSON.stringify({ mode: 'direct', modeChosen: true }),
            },
        });
        const close = vi.spyOn(page.window, 'close').mockImplementation(() => {});
        try {
            selectOption(page, 'accountModeSeg', 'relay');
            const beforeSave = page.fetchCalls.length;
            page.document.getElementById('unsavedConfirmBtn').click();
            await page.flush(12);

            expect(page.fetchCalls.slice(beforeSave).some(([url]) => pathOf(url) === '/setup')).toBe(false);
            expect(page.fetchCalls.slice(beforeSave).some(([url]) => pathOf(url) === '/settings/open-login')).toBe(true);
            expect(close).toHaveBeenCalledOnce();
        } finally {
            close.mockRestore();
            page.close();
        }
    });

    it('pushes a relay token without leaking a provider key or Soniox region', async () => {
        const hostedConfig = {
            relay_available: true,
            server_url: 'https://relay.example',
            provider: 'soniox',
            mode: 'relay',
            logged_in: true,
            setup_required: false,
        };
        const page = await createPageHarness({
            page: 'settings',
            initialUiConfig: hostedConfig,
            uiConfig: hostedConfig,
            localStorage: {
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay', modeChosen: true, token: 'relay-token',
                }),
                'providerSettings.v1': JSON.stringify({
                    providerOverride: 'soniox', sonioxRegion: 'eu', keys: { gemini: 'must-not-leak' },
                }),
            },
        });
        const close = vi.spyOn(page.window, 'close').mockImplementation(() => {});
        try {
            selectOption(page, 'listenProviderSeg', 'gemini');
            const beforeSave = page.fetchCalls.length;
            page.document.getElementById('unsavedConfirmBtn').click();
            await page.flush(12);

            const setupCall = page.fetchCalls.slice(beforeSave).find(([url]) => pathOf(url) === '/setup');
            expect(JSON.parse(setupCall[1].body)).toEqual({
                provider: 'gemini',
                mode: 'relay',
                token: 'relay-token',
                ui_translation_mode: 'fast',
            });
            const provider = JSON.parse(page.window.localStorage.getItem('providerSettings.v1'));
            expect(provider.providerOverride).toBe('gemini');
            expect(close).toHaveBeenCalledOnce();
        } finally {
            close.mockRestore();
            page.close();
        }
    });

    it('keeps local model switches as unsaved changes, supports discard, and restarts active local sessions on save', async () => {
        const makeLocalStatus = () => ({
            status: 'ok',
            config: {
                backend: 'local',
                server_url: 'ws://127.0.0.1:18775',
                remote_timeout_seconds: 30,
                asr_device: 'auto',
                asr_model: 'qwen3-asr',
                encoder_device: 'auto',
                translation_device: 'auto',
                translation_model: 'hymt3-1.8b',
                vad_silence_duration: 0.8,
                incremental_max_update_interval: 1.5,
            },
            models: {
                models_dir: 'D:/models',
                disk_free_bytes: 200e9,
                default_asr_model: 'qwen3-asr',
                asr_order: ['qwen3-asr', 'cohere-transcribe-2'],
                asr: {
                    'qwen3-asr': {
                        engine: 'qwen3-asr',
                        display_name: 'Qwen3-ASR 1.7B',
                        ready: true,
                        model_ready: true,
                        downloadable: true,
                        default: true,
                        disk_bytes: 2.0e9,
                        estimated_bytes: 2.03e9,
                        estimated_vram_bytes: 2.1e9,
                    },
                    'cohere-transcribe-2': {
                        engine: 'cohere-transcribe-2',
                        display_name: 'Cohere Transcribe 2.0 (Q5_K_M)',
                        ready: true,
                        model_ready: true,
                        downloadable: true,
                        default: false,
                        disk_bytes: 1.66e9,
                        estimated_bytes: 1.66e9,
                        estimated_vram_bytes: 1.9e9,
                    },
                },
                asr_selected: { engine: 'qwen3-asr', ready: true },
                default_translation_model: 'hymt3-1.8b',
                translation_order: ['hymt3-1.8b', 'hymt2'],
                translation: {
                    'hymt3-1.8b': {
                        engine: 'hymt3-1.8b',
                        display_name: 'Hy-MT3 1.8B',
                        ready: true,
                        model_ready: true,
                        downloadable: true,
                        default: true,
                        disk_bytes: 1.13e9,
                        estimated_bytes: 1.13e9,
                        estimated_vram_bytes: 1.35e9,
                    },
                    hymt2: {
                        engine: 'hymt2',
                        display_name: 'Hy-MT2 1.8B',
                        ready: true,
                        model_ready: true,
                        downloadable: true,
                        default: false,
                        disk_bytes: 1.1e9,
                        estimated_bytes: 1.1e9,
                        estimated_vram_bytes: 1.3e9,
                    },
                },
                translation_selected: { engine: 'hymt3-1.8b', ready: true, model_ready: true },
            },
            devices: [],
            selected_device: null,
        });

        const customCalls = [];
        const makeJsonResp = (payload) => ({
            ok: true, status: 200, statusText: 'OK',
            json: async () => payload, text: async () => JSON.stringify(payload),
        });
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                provider: 'local',
                mode: 'direct',
                setup_required: false,
                listen_enabled: true,
            },
            featurePacks: { vrchat: true },
            fetch: async (url, request = {}) => {
                const p = pathOf(url);
                const body = request.body ? JSON.parse(request.body) : null;
                customCalls.push({ path: p, method: request.method || 'GET', body });
                if (p === '/local-inference/status') return makeJsonResp(makeLocalStatus());
                if (p === '/speak/config') {
                    return makeJsonResp({
                        config: { enabled: true, asr_provider: 'local', mode: 'translate' },
                        status: { state: 'listening' },
                        env: { local_asr_ready: true, local_mt_ready: true },
                    });
                }
                if (p === '/ui-config') {
                    return makeJsonResp({
                        provider: 'local',
                        mode: 'direct',
                        setup_required: false,
                        listen_enabled: true,
                        languages: ['en', 'zh', 'ja'],
                        relay_available: false,
                        llm_refine_available: true,
                    });
                }
                if (p === '/feature-packs') return makeJsonResp({ packs: { vrchat: true } });
                if (p === '/audio-source') return makeJsonResp({ source: 'system' });
                if (p === '/microphones') return makeJsonResp({ available: false, devices: [] });
                if (p === '/osc-translation') return makeJsonResp({ enabled: false });
                if (p === '/local-store') return makeJsonResp({ store: {} });
                return makeJsonResp({ status: 'ok' });
            },
        });
        const close = vi.spyOn(page.window, 'close').mockImplementation(() => {});
        try {
            await page.flush(10);
            expect(page.document.getElementById('unsavedBar').hidden).toBe(true);
            expect(page.document.getElementById('localAsrName').textContent).toBe('Qwen3-ASR 1.7B');

            // Open manager and click Use on Cohere Transcribe 2.0
            page.document.getElementById('localManageModelsButton').click();
            await vi.waitFor(() => {
                expect(page.document.querySelector('[data-model-id="cohere-transcribe-2"]')).not.toBeNull();
            });
            const cohereUseBtn = () => [...page.document.querySelector('[data-model-id="cohere-transcribe-2"]').querySelectorAll('button')]
                .find((b) => b.classList.contains('primary-button'));
            cohereUseBtn().click();
            await page.flush(6);

            // Immediately marked unsaved; backend NOT called yet
            expect(page.document.getElementById('unsavedBar').hidden).toBe(false);
            expect(page.document.getElementById('localAsrName').textContent).toBe('Cohere Transcribe 2.0 (Q5_K_M)');
            expect(customCalls.some((c) => c.path === '/local-inference/models/select')).toBe(false);
            expect(customCalls.some((c) => c.path === '/setup')).toBe(false);

            // Close manager, discard -> reverts back to Qwen without hitting backend
            [...page.document.querySelectorAll('.local-model-dialog-actions button')][0].click();
            page.document.getElementById('unsavedDiscardBtn').click();
            await page.flush(6);
            expect(page.document.getElementById('unsavedBar').hidden).toBe(true);
            expect(page.document.getElementById('localAsrName').textContent).toBe('Qwen3-ASR 1.7B');
            expect(customCalls.some((c) => c.path === '/local-inference/models/select')).toBe(false);
            expect(customCalls.some((c) => c.path === '/setup')).toBe(false);

            // Switch again to Cohere and also tweak a timing slider to verify pending model is preserved
            page.document.getElementById('localManageModelsButton').click();
            await vi.waitFor(() => {
                expect(page.document.querySelector('[data-model-id="cohere-transcribe-2"]')).not.toBeNull();
            });
            cohereUseBtn().click();
            [...page.document.querySelectorAll('.local-model-dialog-actions button')][0].click();
            const vadSlider = page.document.getElementById('localVadSilenceDuration');
            vadSlider.value = '1.0';
            vadSlider.dispatchEvent(new page.window.Event('input'));
            await page.flush(6);
            expect(page.document.getElementById('unsavedBar').hidden).toBe(false);

            // Save without closing -> restarts active local Listen (/setup) and local Speak (/speak/config)
            const beforeSave = customCalls.length;
            page.document.getElementById('unsavedSaveBtn').click();
            await page.flush(12);

            const saveCalls = customCalls.slice(beforeSave);
            expect(saveCalls.some((c) => c.path === '/local-inference/models/select')).toBe(false);
            const setupCall = saveCalls.find((c) => c.path === '/setup' && c.method === 'POST');
            expect(setupCall).toBeTruthy();
            expect(setupCall.body.provider).toBe('local');
            expect(setupCall.body.local_config.asr_model).toBe('cohere-transcribe-2');
            expect(setupCall.body.local_config.vad_silence_duration).toBe(1.0);
            const speakCall = saveCalls.find((c) => c.path === '/speak/config' && c.method === 'POST');
            expect(speakCall).toBeTruthy();
            expect(speakCall.body.restart_stream).toBe(true);
            expect(page.document.getElementById('unsavedBar').hidden).toBe(true);
            expect(close).not.toHaveBeenCalled();
        } finally {
            close.mockRestore();
            page.close();
        }
    });

    it('saves inactive local model switch via /local-inference/config without restarting cloud providers', async () => {
        const makeLocalStatus = () => ({
            status: 'ok',
            config: {
                backend: 'local',
                server_url: 'ws://127.0.0.1:18775',
                remote_timeout_seconds: 30,
                asr_device: 'auto',
                asr_model: 'qwen3-asr',
                encoder_device: 'auto',
                translation_device: 'auto',
                translation_model: 'hymt3-1.8b',
                vad_silence_duration: 0.8,
                incremental_max_update_interval: 1.5,
            },
            models: {
                models_dir: 'D:/models',
                disk_free_bytes: 200e9,
                default_asr_model: 'qwen3-asr',
                asr_order: ['qwen3-asr', 'cohere-transcribe-2'],
                asr: {
                    'qwen3-asr': { engine: 'qwen3-asr', display_name: 'Qwen3-ASR 1.7B', ready: true, model_ready: true, downloadable: true, default: true },
                    'cohere-transcribe-2': { engine: 'cohere-transcribe-2', display_name: 'Cohere Transcribe 2.0', ready: true, model_ready: true, downloadable: true },
                },
                asr_selected: { engine: 'qwen3-asr', ready: true },
                default_translation_model: 'hymt3-1.8b',
                translation_order: ['hymt3-1.8b'],
                translation: {
                    'hymt3-1.8b': { engine: 'hymt3-1.8b', display_name: 'Hy-MT3 1.8B', ready: true, model_ready: true, downloadable: true, default: true },
                },
                translation_selected: { engine: 'hymt3-1.8b', ready: true, model_ready: true },
            },
            devices: [],
            selected_device: null,
        });
        const customCalls = [];
        const makeJsonResp = (payload) => ({
            ok: true, status: 200, statusText: 'OK',
            json: async () => payload, text: async () => JSON.stringify(payload),
        });
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                provider: 'soniox',
                env_key_present: { soniox: true },
                mode: 'direct',
                setup_required: false,
                listen_enabled: true,
            },
            featurePacks: { vrchat: true },
            fetch: async (url, request = {}) => {
                const p = pathOf(url);
                const body = request.body ? JSON.parse(request.body) : null;
                customCalls.push({ path: p, method: request.method || 'GET', body });
                if (p === '/local-inference/status') return makeJsonResp(makeLocalStatus());
                if (p === '/speak/config') {
                    return makeJsonResp({
                        config: { enabled: true, asr_provider: 'qwen', mode: 'translate' },
                        status: { state: 'listening' },
                        env: { local_asr_ready: true, local_mt_ready: true },
                    });
                }
                if (p === '/ui-config') {
                    return makeJsonResp({
                        provider: 'soniox',
                        env_key_present: { soniox: true },
                        mode: 'direct',
                        setup_required: false,
                        listen_enabled: true,
                        languages: ['en', 'zh', 'ja'],
                        relay_available: false,
                        llm_refine_available: true,
                    });
                }
                if (p === '/feature-packs') return makeJsonResp({ packs: { vrchat: true } });
                if (p === '/audio-source') return makeJsonResp({ source: 'system' });
                if (p === '/microphones') return makeJsonResp({ available: false, devices: [] });
                if (p === '/osc-translation') return makeJsonResp({ enabled: false });
                if (p === '/local-store') return makeJsonResp({ store: {} });
                return makeJsonResp({ status: 'ok' });
            },
        });
        try {
            await page.flush(10);

            page.document.getElementById('localManageModelsButton').click();
            await vi.waitFor(() => {
                expect(page.document.querySelector('[data-model-id="cohere-transcribe-2"]')).not.toBeNull();
            });
            [...page.document.querySelector('[data-model-id="cohere-transcribe-2"]').querySelectorAll('button')]
                .find((b) => b.classList.contains('primary-button')).click();
            [...page.document.querySelectorAll('.local-model-dialog-actions button')][0].click();
            await page.flush(6);
            expect(page.document.getElementById('unsavedBar').hidden).toBe(false);

            const beforeSave = customCalls.length;
            page.document.getElementById('unsavedSaveBtn').click();
            await page.flush(12);

            const saveCalls = customCalls.slice(beforeSave);
            expect(saveCalls.some((c) => c.path === '/local-inference/models/select')).toBe(false);
            expect(saveCalls.some((c) => c.path === '/setup')).toBe(false);
            expect(saveCalls.some((c) => c.path === '/speak/config' && c.method === 'POST')).toBe(false);
            const configCall = saveCalls.find((c) => c.path === '/local-inference/config' && c.method === 'POST');
            expect(configCall).toBeTruthy();
            expect(configCall.body.asr_model).toBe('cohere-transcribe-2');
            expect(page.document.getElementById('unsavedBar').hidden).toBe(true);
        } finally {
            page.close();
        }
    });

    it('defaults UI language to auto with detected label and applies changes immediately', async () => {
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                provider: 'soniox',
                env_key_present: { soniox: true, gemini: false },
                key_source: 'env',
                mode: 'direct',
                setup_required: false,
            },
        });
        try {
            const select = page.document.getElementById('outputUiLangSelect');
            const autoOpt = page.document.getElementById('optUiLangAuto');
            expect(select.closest('.settings-nav-footer')).not.toBeNull();
            expect(page.document.getElementById('outputUiLangLabel')).toBeNull();
            expect(select.getAttribute('aria-label')).toBe('Interface language');
            expect(select.value).toBe('auto');
            expect(autoOpt.textContent).toBe('Auto (currently English)');

            const beforeChange = page.fetchCalls.length;
            select.value = 'zh';
            select.dispatchEvent(new page.window.Event('change'));
            await page.flush(12);

            expect(page.document.getElementById('unsavedBar').hidden).toBe(true);
            const langCall = page.fetchCalls.slice(beforeChange).find(([url]) => pathOf(url) === '/ui-language');
            expect(langCall).toBeTruthy();
            expect(JSON.parse(langCall[1].body)).toEqual({ language: 'zh' });
            expect(page.window.localStorage.getItem('uiLanguage')).toBe('zh');
        } finally {
            page.close();
        }
    });

    it('debounces repeated close clicks on the unsaved modal for 500ms, then notifies and closes', async () => {
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                provider: 'soniox',
                env_key_present: { soniox: true, gemini: false },
                key_source: 'env',
                mode: 'direct',
                setup_required: false,
            },
            featurePacks: { vrchat: true },
        });
        const close = vi.spyOn(page.window, 'close').mockImplementation(() => {});
        const nowSpy = vi.spyOn(page.window.Date, 'now');
        const originalFetch = page.window.fetch;
        let discardedPosts = 0;
        page.window.fetch = async (url, request = {}) => {
            if (pathOf(url) === '/settings/unsaved-discarded' && request.method === 'POST') {
                discardedPosts += 1;
                return {
                    ok: true,
                    status: 200,
                    statusText: 'OK',
                    json: async () => ({ status: 'ok' }),
                    text: async () => JSON.stringify({ status: 'ok' }),
                };
            }
            return originalFetch(url, request);
        };
        try {
            let now = 1000;
            nowSpy.mockImplementation(() => now);

            const toggle = page.document.getElementById('listenEnabledToggle');
            toggle.checked = false;
            toggle.dispatchEvent(new page.window.Event('change'));
            expect(page.window.SettingsApp.isDirty()).toBe(true);

            // First close opens the modal.
            page.window.SettingsApp.requestClose();
            const modal = page.document.getElementById('unsavedCloseModal');
            expect(modal.hidden).toBe(false);
            expect(discardedPosts).toBe(0);
            expect(close).not.toHaveBeenCalled();

            // Clicking close again within 500ms does nothing.
            now = 1499;
            page.window.SettingsApp.requestClose();
            await page.flush(6);
            expect(modal.hidden).toBe(false);
            expect(discardedPosts).toBe(0);
            expect(close).not.toHaveBeenCalled();

            // Going back and reopening resets the 500ms debounce window.
            page.document.getElementById('unsavedCloseBackBtn').click();
            expect(modal.hidden).toBe(true);
            now = 2000;
            page.window.SettingsApp.requestClose();
            expect(modal.hidden).toBe(false);
            now = 2499;
            page.window.SettingsApp.requestClose();
            await page.flush(6);
            expect(modal.hidden).toBe(false);
            expect(discardedPosts).toBe(0);
            expect(close).not.toHaveBeenCalled();

            // Clicking close at or after 500ms notifies main window, discards, and closes.
            now = 2500;
            page.window.SettingsApp.requestClose();
            await page.flush(12);
            expect(discardedPosts).toBe(1);
            expect(modal.hidden).toBe(true);
            expect(page.window.SettingsApp.isDirty()).toBe(false);
            expect(close).toHaveBeenCalledTimes(1);
        } finally {
            nowSpy.mockRestore();
            close.mockRestore();
            page.close();
        }
    });
});
