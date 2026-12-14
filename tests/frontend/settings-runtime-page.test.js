const { createPageHarness } = require('./helpers/page-harness');

describe('standalone runtime settings', () => {
    it('applies draft changes through their backend endpoints on save', async () => {
        const page = await createPageHarness({
            page: 'settings',
            autoRestartEnabled: true,
            uiConfig: {
                capabilities: { segment_mode: true },
                osc_sensitive_filter_enabled: true,
                interrupt_repair_enabled: true,
            },
        });
        const close = vi.spyOn(page.window, 'close').mockImplementation(() => {});
        try {
            const doc = page.document;
            for (const id of ['listenAutoRestartToggle', 'listenSpeakerLabelsToggle', 'sharedSensitiveFilterToggle',
                'sharedSensitiveNoticeToggle', 'listenInterruptRepairToggle']) {
                doc.getElementById(id).click();
            }
            const segSelect = doc.getElementById('listenSegmentModeSelect');
            segSelect.value = 'endpoint';
            segSelect.dispatchEvent(new page.window.Event('change'));
            doc.querySelector('#listenTranslationModeHost .custom-select-button').click();
            const fastOpt = [...doc.querySelectorAll('body > .custom-select-menu .custom-select-option')]
                .find((opt) => opt.dataset.value === 'fast');
            fastOpt.click();
            const before = page.fetchCalls.length;
            doc.getElementById('unsavedConfirmBtn').click();
            await page.flush();
            const paths = page.fetchCalls.slice(before)
                .filter(([url, request]) => request?.method === 'POST' && url !== '/local-store')
                .map(([url]) => url);
            expect(paths).toEqual([
                '/translation-mode', '/speaker-labels', '/segment-mode', '/interrupt-repair',
                '/osc-sensitive-filter', '/osc-sensitive-filter-notice',
            ]);
            expect(page.window.localStorage.getItem('autoRestartEnabled')).toBe('false');
            expect(page.window.localStorage.getItem('segmentMode')).toBe('endpoint');
            expect(page.window.localStorage.getItem('translationUiMode')).toBe('fast');
            expect(close).toHaveBeenCalledOnce();
        } finally {
            close.mockRestore();
            page.close();
        }
    });
});
