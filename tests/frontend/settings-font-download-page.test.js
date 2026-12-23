const { createPageHarness, defaultFetchResponse } = require('./helpers/page-harness');

function pathOf(url) {
    return new URL(String(url), 'http://localhost/').pathname;
}

function jsonResponse(body) {
    return {
        ok: true,
        status: 200,
        statusText: 'OK',
        json: async () => body,
        text: async () => JSON.stringify(body),
    };
}

describe('settings Noto Sans CJK font download', () => {
    it('keeps the switch usable when the font is missing and asks before downloading', async () => {
        const uiConfig = {
            provider: 'soniox',
            mode: 'direct',
            setup_required: false,
            relay_available: false,
            lock_manual_controls: false,
            custom_font_available: false,
        };
        let downloading = false;
        const page = await createPageHarness({
            page: 'settings',
            uiConfig,
            localStorage: {
                'featurePacks.v1': JSON.stringify({
                    version: 1,
                    confirmed: true,
                    enabled: { vrchat: true, learning: false, obs: false, transcript: false },
                }),
            },
            fetch: async (url, options = {}) => {
                const pathname = pathOf(url);
                if (pathname === '/subtitle-font/download' && options.method === 'POST') {
                    downloading = true;
                    return jsonResponse({
                        status: 'ok',
                        already: false,
                        download: { active: true, stage: 'download', done: 0, total: 1000, available: false },
                    });
                }
                if (pathname === '/subtitle-font/download/progress') {
                    if (downloading) {
                        return jsonResponse({
                            status: 'ok',
                            download: { active: false, stage: 'done', done: 1000, total: 1000, available: true },
                        });
                    }
                    return jsonResponse({
                        status: 'ok',
                        download: { active: false, stage: 'idle', available: false },
                    });
                }
                return defaultFetchResponse(url, { ...options, uiConfig, translationUiMode: 'hybrid' });
            },
        });
        try {
            const doc = page.document;
            const toggle = doc.getElementById('outputCjkFontToggle');
            const tile = doc.getElementById('outputCjkFontTile');
            expect(toggle.disabled).toBe(false);
            expect(tile.classList.contains('is-disabled')).toBe(false);
            expect(tile.title).toBe('');

            toggle.click();
            await page.flush();
            expect(toggle.checked).toBe(false);
            expect(doc.getElementById('fontDownloadModal').hidden).toBe(false);

            doc.getElementById('fontDownloadConfirmBtn').click();
            await page.flush();
            await page.flush();

            expect(toggle.checked).toBe(true);
            expect(doc.getElementById('fontDownloadModal').hidden).toBe(true);
            expect(doc.getElementById('unsavedBar').hidden).toBe(false);
            expect(page.fetchCalls.some(([url, options]) => (
                pathOf(url) === '/subtitle-font/download' && options?.method === 'POST'
            ))).toBe(true);
        } finally {
            page.close();
        }
    });
});
