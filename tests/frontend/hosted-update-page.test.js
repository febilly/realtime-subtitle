const { createPageHarness, defaultFetchResponse } = require('./helpers/page-harness');

describe('full-page hosted update wiring', () => {
    it('does not show an update dialog later in the same launch when a newer version appears', async () => {
        let latestVersion = '1.0.0';
        const intervalCallbacks = [];
        const uiConfigVersions = [];
        const page = await createPageHarness({
            setupWindow(win) {
                const origSetInterval = win.setInterval.bind(win);
                win.setInterval = (cb, ms, ...args) => {
                    if (ms === 60000) intervalCallbacks.push(cb);
                    return origSetInterval(cb, ms, ...args);
                };
            },
            localStorage: {
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay',
                    modeChosen: true,
                    token: 'relay-token',
                }),
            },
            fetch: async (url, request = {}) => {
                if (url === '/ui-config') uiConfigVersions.push(latestVersion);
                return defaultFetchResponse(url, {
                    ...request,
                    translationUiMode: 'hybrid',
                    uiConfig: {
                        relay_available: true,
                        server_url: 'https://relay.example',
                        mode: 'relay',
                        logged_in: true,
                        client_version: '1.0.0',
                        client_latest_version: latestVersion,
                        client_minimum_version: '0.9.0',
                        client_update_url: 'https://example.com/update',
                    },
                });
            },
        });
        try {
            expect(page.document.getElementById('clientUpdateDialog').hidden).toBe(true);
            expect(intervalCallbacks.length).toBeGreaterThan(0);

            latestVersion = '1.2.0';
            page.window.dispatchEvent(new page.window.StorageEvent('storage', {
                key: 'subtitleServer.v1',
                newValue: page.window.localStorage.getItem('subtitleServer.v1'),
            }));
            await page.flush(4);
            expect(uiConfigVersions).toContain('1.2.0');

            for (const cb of intervalCallbacks) cb();
            await page.flush(4);

            expect(page.document.getElementById('clientUpdateDialog').hidden).toBe(true);
        } finally {
            page.close();
        }
    });
    it('confirms a forced update escape and delegates the direct-mode transition', async () => {
        const page = await createPageHarness({
            uiConfig: {
                relay_available: true,
                server_url: 'https://relay.example',
                mode: 'relay',
                logged_in: true,
                client_version: '1.0.0',
                client_latest_version: '1.1.0',
                client_minimum_version: '1.1.0',
            },
            localStorage: {
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay',
                    modeChosen: true,
                    token: 'relay-token',
                }),
            },
        });
        try {
            expect(page.document.getElementById('clientUpdateDirectButton').hidden).toBe(false);
            page.document.getElementById('clientUpdateDirectButton').click();
            await page.flush(2);
            expect(page.document.getElementById('confirmDialog').hidden).toBe(false);

            page.document.getElementById('confirmOkButton').click();
            await page.flush(4);

            const server = JSON.parse(page.window.localStorage.getItem('subtitleServer.v1'));
            expect(server).toMatchObject({ mode: 'direct', modeChosen: true });
        } finally {
            page.close();
        }
    });

    it('shows and dismisses an optional relay update reminder', async () => {
        const page = await createPageHarness({
            uiConfig: {
                relay_available: true,
                server_url: 'https://relay.example',
                mode: 'relay',
                logged_in: true,
                client_version: '1.0.0',
                client_latest_version: '1.1.0',
                client_minimum_version: '0.9.0',
                client_update_url: 'https://example.com/update',
                client_update_notes: 'Release notes',
            },
            localStorage: {
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay',
                    modeChosen: true,
                    token: 'relay-token',
                }),
            },
        });
        try {
            expect(page.document.getElementById('clientUpdateOverlay').hidden).toBe(false);
            expect(page.document.getElementById('clientUpdateDialog').hidden).toBe(false);
            expect(page.document.getElementById('clientUpdateCurrent').textContent).toBe('1.0.0');
            expect(page.document.getElementById('clientUpdateLatest').textContent).toBe('1.1.0');
            expect(page.document.getElementById('clientUpdateNotes').textContent).toBe('Release notes');

            page.document.getElementById('clientUpdateLaterButton').click();
            await page.flush(4);
            expect(page.document.getElementById('clientUpdateDialog').hidden).toBe(true);
            expect(Number(page.window.localStorage.getItem('clientUpdateReminderLastShown')))
                .toBeGreaterThan(0);
        } finally {
            page.close();
        }
    });
});
