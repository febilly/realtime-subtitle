const { createPageHarness, defaultFetchResponse } = require('./helpers/page-harness');

async function createSettingsPage(uiConfig, options = {}) {
    const featurePacks = options.featurePacks || { vrchat: true };
    return createPageHarness({
        page: 'settings',
        url: options.url || 'http://localhost:8765/settings',
        featurePacks,
        uiConfig,
        fetch: async (url, req = {}) => {
            const pathname = new URL(String(url), 'http://localhost/').pathname;
            if (pathname === '/soniox-usage-protection' && req?.method === 'POST') {
                const body = JSON.parse(req.body || '{}');
                return {
                    ok: true,
                    status: 200,
                    statusText: 'OK',
                    json: async () => ({ status: 'ok', ...body }),
                    text: async () => JSON.stringify({ status: 'ok', ...body }),
                };
            }
            return defaultFetchResponse(url, {
                ...req,
                uiConfig,
                featurePacks,
            });
        },
    });
}

describe('Soniox usage protection settings UI and main-window notice', () => {
    it.each([
        ['hosted + VRChat pack on', { mode: 'relay', relay_available: true, logged_in: true }, { vrchat: true }],
        ['hosted + VRChat pack off', { mode: 'relay', relay_available: true, logged_in: true }, { vrchat: false }],
        ['BYOK + VRChat pack on', { mode: 'direct', relay_available: true, env_key_present: { soniox: true, gemini: true } }, { vrchat: true }],
        ['BYOK + VRChat pack off', { mode: 'direct', relay_available: false, env_key_present: { soniox: true, gemini: true } }, { vrchat: false }],
    ])('shows usage protection card for Soniox in %s and hides for Gemini/Local', async (_label, cfg, featurePacks) => {
        const page = await createSettingsPage({
            provider: 'soniox',
            ...cfg,
        }, { featurePacks });
        try {
            const doc = page.document;
            const card = doc.getElementById('listenUsageProtectionCard');
            const sessionRange = doc.getElementById('listenMaxSessionDurationRange');
            const sessionOut = doc.getElementById('listenMaxSessionDurationOut');
            const sameLangRange = doc.getElementById('listenMaxSameLangDurationRange');
            const sameLangOut = doc.getElementById('listenMaxSameLangDurationOut');

            expect(card.hidden).toBe(false);
            // Unified scale 0..1350 (30 substeps per normal detent):
            // 180m -> 720 + (180 - 120) * 2 = 840; 30m -> 30 + (30 - 5) * 6 = 180
            expect(sessionRange.min).toBe('0');
            expect(sessionRange.max).toBe('1350');
            expect(sessionRange.step).toBe('1');
            expect(sessionRange.value).toBe('840');
            expect(sessionOut.textContent).toBe('180 min');
            expect(doc.getElementById('listenMaxSessionDurationDefaultMark').classList.contains('is-current')).toBe(true);

            expect(sameLangRange.min).toBe('0');
            expect(sameLangRange.max).toBe('1350');
            expect(sameLangRange.step).toBe('1');
            expect(sameLangRange.value).toBe('180');
            expect(sameLangOut.textContent).toBe('30 min');
            expect(doc.getElementById('listenMaxSameLangDurationDefaultMark').classList.contains('is-current')).toBe(true);

            // Switch to Gemini -> hidden.
            doc.getElementById('listenProviderGeminiBtn').click();
            expect(card.hidden).toBe(true);

            // Switch to Local -> hidden.
            doc.getElementById('listenProviderLocalBtn').click();
            expect(card.hidden).toBe(true);

            // Switch back to Soniox -> visible again.
            doc.getElementById('listenProviderSonioxBtn').click();
            expect(card.hidden).toBe(false);
        } finally {
            page.close();
        }
    });

    it('supports 15s test stop, 5m minimum on both sliders, progressive normal detents, and 1-minute Ctrl fine mode', async () => {
        const page = await createSettingsPage({
            provider: 'soniox',
            mode: 'direct',
            env_key_present: { soniox: true },
            soniox_max_session_seconds: 10800,
            soniox_max_same_lang_seconds: 1800,
        });
        try {
            const doc = page.document;
            const win = page.window;
            const sessionRange = doc.getElementById('listenMaxSessionDurationRange');
            const sessionOut = doc.getElementById('listenMaxSessionDurationOut');
            const sameLangRange = doc.getElementById('listenMaxSameLangDurationRange');
            const sameLangOut = doc.getElementById('listenMaxSameLangDurationOut');

            // Leftmost pos 0 -> 15 s (for testing) and default mark turns off.
            sessionRange.value = '0';
            sessionRange.dispatchEvent(new win.Event('input', { bubbles: true }));
            expect(sessionOut.textContent).toBe('15 s (for testing)');
            expect(doc.getElementById('listenMaxSessionDurationDefaultMark').classList.contains('is-current')).toBe(false);

            // First non-test detent (pos 30) on BOTH sliders is 5 min.
            sessionRange.value = '30';
            sessionRange.dispatchEvent(new win.Event('input', { bubbles: true }));
            expect(sessionOut.textContent).toBe('5 min');

            sameLangRange.value = '30';
            sameLangRange.dispatchEvent(new win.Event('input', { bubbles: true }));
            expect(sameLangOut.textContent).toBe('5 min');

            // Progressive normal detents without Ctrl: 120m (720) -> 135m (750), 240m (960) -> 270m (990).
            sessionRange.value = '720';
            sessionRange.dispatchEvent(new win.Event('input', { bubbles: true }));
            expect(sessionOut.textContent).toBe('120 min');
            sessionRange.value = '750';
            sessionRange.dispatchEvent(new win.Event('input', { bubbles: true }));
            expect(sessionOut.textContent).toBe('135 min');
            sessionRange.value = '960';
            sessionRange.dispatchEvent(new win.Event('input', { bubbles: true }));
            expect(sessionOut.textContent).toBe('240 min');
            sessionRange.value = '990';
            sessionRange.dispatchEvent(new win.Event('input', { bubbles: true }));
            expect(sessionOut.textContent).toBe('270 min');

            // Rightmost pos -> Unlimited (0).
            sessionRange.value = sessionRange.max;
            sessionRange.dispatchEvent(new win.Event('input', { bubbles: true }));
            expect(sessionOut.textContent).toBe('Unlimited');

            // Holding Ctrl switches temporarily to 1-minute granularity:
            // pos 42 -> 5 + (42 - 30) / 6 = 7 min; pos 722 -> 121 min; pos 961 -> 241 min.
            win.dispatchEvent(new win.KeyboardEvent('keydown', { key: 'Control', ctrlKey: true }));
            sessionRange.value = '722';
            sessionRange.dispatchEvent(new win.Event('input', { bubbles: true }));
            expect(sessionOut.textContent).toBe('121 min');

            sameLangRange.value = '42';
            sameLangRange.dispatchEvent(new win.Event('input', { bubbles: true }));
            expect(sameLangOut.textContent).toBe('7 min');

            // Releasing Ctrl preserves the fine-tuned 1-minute values without snapping back.
            win.dispatchEvent(new win.KeyboardEvent('keyup', { key: 'Control', ctrlKey: false }));
            expect(sessionOut.textContent).toBe('121 min');
            expect(sameLangOut.textContent).toBe('7 min');

            doc.getElementById('unsavedConfirmBtn').click();
            await page.flush(12);

            const post = page.fetchCalls.find(
                ([url, req]) => url === '/soniox-usage-protection' && req?.method === 'POST',
            );
            expect(post).toBeTruthy();
            expect(JSON.parse(post[1].body)).toEqual({
                max_session_seconds: 121 * 60,
                max_same_lang_seconds: 7 * 60,
            });
        } finally {
            page.close();
        }
    });

    it('highlights the targeted slider card when navigated via hash or WS settings_navigate', async () => {
        const page = await createSettingsPage({
            provider: 'soniox',
            mode: 'relay',
            relay_available: true,
            logged_in: true,
        }, {
            url: 'http://localhost:8765/settings#listen?focus=max_same_lang',
        });
        try {
            const doc = page.document;
            const sameLangCard = doc.getElementById('listenMaxSameLangDurationCard');
            const sessionCard = doc.getElementById('listenMaxSessionDurationCard');

            expect(sameLangCard.classList.contains('setting-highlight-flash')).toBe(true);
            expect(sessionCard.classList.contains('setting-highlight-flash')).toBe(false);

            await page.emitFrame({
                type: 'settings_navigate',
                section: 'listen',
                focus: 'max_session',
            });
            expect(sessionCard.classList.contains('setting-highlight-flash')).toBe(true);
            expect(sameLangCard.classList.contains('setting-highlight-flash')).toBe(false);
        } finally {
            page.close();
        }
    });

    it('shows a persistent bottom toast on usage-limit pause, deep-links to settings on click, and dismisses on resume', async () => {
        const page = await createPageHarness({
            page: 'index',
            uiConfig: {
                provider: 'soniox',
                mode: 'relay',
                relay_available: true,
                logged_in: true,
                settings_window_available: true,
            },
        });
        const timeoutSpy = vi.spyOn(page.window, 'setTimeout');
        try {
            const doc = page.document;
            timeoutSpy.mockClear();

            await page.emitFrame({
                type: 'recognition_paused',
                paused: true,
                reason: 'usage_limit',
                limit_kind: 'max_same_lang',
                listen_enabled: true,
                speak_enabled: false,
            });

            const toastContainer = doc.getElementById('toast');
            expect(toastContainer.hidden).toBe(false);
            const toast = toastContainer.querySelector('.toast');
            expect(toast).toBeTruthy();
            const actionBtn = toast.querySelector('.toast-action');
            expect(actionBtn).toBeTruthy();
            expect(doc.getElementById('pauseButton').classList.contains('is-paused')).toBe(true);

            const autoDismissTimers = timeoutSpy.mock.calls.filter(([, delay]) => delay === 10000);
            expect(autoDismissTimers).toHaveLength(0);

            actionBtn.click();
            await page.flush(4);
            const openCall = page.fetchCalls.find(
                ([url, req]) => url === '/open-settings' && req?.method === 'POST',
            );
            expect(openCall).toBeTruthy();
            expect(JSON.parse(openCall[1].body)).toEqual({
                section: 'listen',
                focus: 'max_same_lang',
            });

            await page.emitFrame({
                type: 'recognition_paused',
                paused: true,
                reason: 'usage_limit',
                limit_kind: 'max_session',
            });
            expect(toastContainer.hidden).toBe(false);

            await page.emitFrame({
                type: 'recognition_paused',
                paused: false,
            });
            expect(toastContainer.hidden).toBe(true);
            expect(doc.getElementById('pauseButton').classList.contains('is-paused')).toBe(false);
        } finally {
            timeoutSpy.mockRestore();
            page.close();
        }
    });
});
