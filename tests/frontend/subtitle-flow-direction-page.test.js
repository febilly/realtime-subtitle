const { createPageHarness } = require('./helpers/page-harness');

function selectedFlow(page) {
    return page.document.querySelector('#listenFlowDirSeg .active').dataset.val;
}

describe('subtitle flow in standalone settings', () => {
    it('defaults to upward flow and persists a new choice on save', async () => {
        const page = await createPageHarness({ page: 'settings' });
        try {
            expect(selectedFlow(page)).toBe('up');
            page.document.querySelector('#listenFlowDirSeg [data-val="down"]').click();
            expect(page.window.localStorage.getItem('subtitleFlowDirection')).toBeNull();

            const close = vi.spyOn(page.window, 'close').mockImplementation(() => {});
            page.document.getElementById('unsavedConfirmBtn').click();
            await page.flush();
            expect(page.window.localStorage.getItem('subtitleFlowDirection')).toBe('down');
            expect(close).toHaveBeenCalledOnce();
            close.mockRestore();
        } finally {
            page.close();
        }
    });

    it('restores a saved downward flow', async () => {
        const page = await createPageHarness({ page: 'settings', localStorage: { subtitleFlowDirection: 'down' } });
        try {
            expect(selectedFlow(page)).toBe('down');
        } finally {
            page.close();
        }
    });
});
