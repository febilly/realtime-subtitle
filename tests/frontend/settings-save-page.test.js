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
            });
            const provider = JSON.parse(page.window.localStorage.getItem('providerSettings.v1'));
            expect(provider.providerOverride).toBe('gemini');
            expect(close).toHaveBeenCalledOnce();
        } finally {
            close.mockRestore();
            page.close();
        }
    });
});
