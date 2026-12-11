const { createPageHarness } = require('./helpers/page-harness');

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
