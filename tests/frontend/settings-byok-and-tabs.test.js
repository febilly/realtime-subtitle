const { createPageHarness, defaultFetchResponse } = require('./helpers/page-harness');

describe('Settings overhaul: BYOK centralization, tabs, tooltips, and trimmed OBS modal', () => {
    it('renames Output tab, shows inline Announcements tab in hosted mode, and gates OBS/Transcript tabs on feature packs', async () => {
        const page = await createPageHarness({
            page: 'settings',
            featurePacks: { vrchat: true, obs: true, transcript: true },
            uiConfig: { relay_available: true, mode: 'relay' },
            localStorage: {
                'subtitleServer.v1': JSON.stringify({ mode: 'relay', modeChosen: true, token: 'tok' }),
            },
            fetch: async (url, req = {}) => {
                if (url === '/account/announcements') {
                    return { ok: true, status: 200, json: async () => ({ announcements: [] }) };
                }
                return defaultFetchResponse(url, {
                    ...req,
                    featurePacks: { vrchat: true, obs: true, transcript: true },
                    uiConfig: { relay_available: true, mode: 'relay' },
                });
            },
        });
        try {
            const doc = page.document;
            expect(doc.getElementById('navOutputLabel').textContent).toBe('Display & appearance');
            expect(doc.getElementById('navObs').hidden).toBe(false);
            expect(doc.getElementById('navTranscript').hidden).toBe(false);
            expect(doc.getElementById('navAnnouncements').hidden).toBe(false);
            expect(doc.getElementById('listenGeminiDesc').textContent).toContain('covered by plan');
            expect(doc.getElementById('speakGeminiDesc').textContent).toContain('covered by plan');
            expect(doc.getElementById('listenSonioxDesc').textContent).toContain('uses hybrid translation mode by default');

            doc.getElementById('navAnnouncements').click();
            await page.flush(6);
            expect(doc.getElementById('pageAnnouncements').classList.contains('active')).toBe(true);
            expect(doc.getElementById('announcementsList').textContent).toContain('No announcements');

            doc.getElementById('navObs').click();
            expect(doc.getElementById('pageObs').classList.contains('active')).toBe(true);
            expect(doc.getElementById('obsSettingsPreviewFrame')).not.toBeNull();
        } finally {
            page.close();
        }
    });

    it('hides Announcements tab, updates Gemini copy, and preserves selected hybrid/accurate mode when LLM creds are missing in BYOK mode', async () => {
        const page = await createPageHarness({
            page: 'settings',
            translationUiMode: 'accurate',
            uiConfig: {
                provider: 'soniox',
                mode: 'direct',
                relay_available: true,
                translation_ui_mode: 'accurate',
                llm_refine_available: false,
            },
            fetch: async (url, req = {}) => defaultFetchResponse(url, {
                ...req,
                translationUiMode: 'accurate',
                uiConfig: {
                    provider: 'soniox',
                    mode: 'direct',
                    relay_available: true,
                    translation_ui_mode: 'accurate',
                    llm_refine_available: false,
                },
            }),
        });
        try {
            const doc = page.document;
            expect(doc.getElementById('navAnnouncements').hidden).toBe(true);
            expect(doc.getElementById('listenGeminiDesc').textContent).toContain('free tier available');
            expect(doc.getElementById('speakGeminiDesc').textContent).toContain('free tier available');

            // Selecting announcements section directly falls back to listen in BYOK mode.
            page.window.SettingsApp.selectSection('announcements');
            expect(doc.getElementById('pageListen').classList.contains('active')).toBe(true);
            expect(doc.getElementById('pageAnnouncements').classList.contains('active')).toBe(false);

            // Open translation mode dropdown: hybrid and accurate are disabled, yet accurate stays selected.
            doc.getElementById('listenCustomizeBtn').click();
            const trigger = doc.querySelector('#listenTranslationModeHost .custom-select-button');
            expect(trigger.textContent).toContain('Accurate');
            trigger.click();
            const options = Array.from(doc.querySelectorAll('.custom-select-option'));
            const byVal = Object.fromEntries(options.map((el) => [el.dataset.value, el]));
            expect(byVal.fast.getAttribute('aria-disabled')).not.toBe('true');
            expect(byVal.hybrid.getAttribute('aria-disabled')).toBe('true');
            expect(byVal.accurate.getAttribute('aria-disabled')).toBe('true');
            expect(byVal.off.getAttribute('aria-disabled')).not.toBe('true');
        } finally {
            page.close();
        }
    });

    it('adds hover reasons to disabled toggles and supports per-service BYOK test buttons', async () => {
        let testedPayload = null;
        const page = await createPageHarness({
            page: 'settings',
            uiConfig: {
                provider: 'local',
                mode: 'direct',
                env_key_present: { soniox: false, gemini: false },
            },
            fetch: async (url, req = {}) => {
                if (url === '/api/test-key') {
                    testedPayload = JSON.parse(req.body);
                    return { ok: true, status: 200, json: async () => ({ ok: true, latency_ms: 42 }) };
                }
                return defaultFetchResponse(url, {
                    ...req,
                    uiConfig: { provider: 'local', mode: 'direct', env_key_present: { soniox: false, gemini: false } },
                });
            },
        });
        try {
            const doc = page.document;
            expect(doc.getElementById('listenSpeakerLabelsTile').title).toContain('Soniox');
            expect(doc.getElementById('listenSleepSilenceTile').title).toContain('Self-hosted');

            const sonioxCard = doc.querySelector('#listenProviderSeg [data-val="soniox"]');
            expect(sonioxCard.getAttribute('aria-disabled')).toBe('true');
            expect(sonioxCard.title).toContain('Account');

            doc.getElementById('byokLlmBaseUrl').value = 'https://llm.example/v1';
            doc.getElementById('byokLlmBaseUrl').dispatchEvent(new page.window.Event('input'));
            doc.getElementById('byokLlmKey').value = 'sk-llm';
            doc.getElementById('byokLlmKey').dispatchEvent(new page.window.Event('input'));
            doc.getElementById('byokLlmModel').value = 'gpt-test';
            doc.getElementById('byokLlmModel').dispatchEvent(new page.window.Event('input'));
            doc.getElementById('byokLlmTestBtn').click();
            await page.flush(6);

            expect(testedPayload).toMatchObject({
                service: 'llm',
                base_url: 'https://llm.example/v1',
                api_key: 'sk-llm',
                model: 'gpt-test',
            });
            expect(doc.getElementById('byokLlmTestResult').hidden).toBe(false);
            expect(doc.getElementById('byokLlmTestResult').textContent).toContain('42');
        } finally {
            page.close();
        }
    });

    it('keeps only Add-to-OBS in main window OBS modal and shows off tooltip on Listen button', async () => {
        const page = await createPageHarness({
            localStorage: {
                listenEnabled: 'false',
                'featurePacks.v1': JSON.stringify({
                    version: 1,
                    confirmed: true,
                    enabled: { vrchat: true, obs: true, learning: false, transcript: false },
                }),
            },
            uiConfig: { listen_enabled: false, obs_desktop_available: true },
        });
        try {
            const doc = page.document;
            expect(doc.querySelector('#obsDialog #obsAddSection')).not.toBeNull();
            expect(doc.querySelector('#obsDialog #obsPreviewFrame')).toBeNull();
            expect(doc.getElementById('audioSourceButton').title).toContain('(off)');
            expect(doc.getElementById('audioSourceButton').classList.contains('listen-active')).toBe(false);
        } finally {
            page.close();
        }
    });
});
