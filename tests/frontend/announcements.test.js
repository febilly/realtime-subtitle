const { JSDOM } = require('jsdom');
const Announcements = require('../../static/js/announcements');
const Hosted = require('../../static/js/hosted');
const Update = require('../../static/js/hosted-update');

function setup() {
    const dom = new JSDOM('<!doctype html><body><button id="announcementsButton">notice</button></body>', { url: 'http://localhost/' });
    let rows = [{ id: 'uuid-1', title: 'Hello', content: '**bold** ==mark== [link](https://example.com) <script>bad()</script>', published_at: '2026-10-04T00:00:00Z', visible: true, popup: false, revision: 1 }];
    const fetch = vi.fn(async () => ({ ok: true, json: async () => ({ announcements: rows }) }));
    const client = Announcements.create({ fetch, storage: dom.window.localStorage, getDocument: () => dom.window.document, getLanguage: () => 'zh' });
    return { dom, doc: dom.window.document, fetch, client, setRows: next => { rows = next; }, getRows: () => rows };
}
describe('announcement size and color', () => {
    it('renders size and color spans and leaves unknown values as text', () => {
        const dom = new JSDOM('<!doctype html><body><div id="x"></div></body>');
        const el = dom.window.document.getElementById('x');
        Announcements.renderContent(el, '[size=large]大[color=red]红[/color]\n二[/size] [color=url(x)]坏[/color] [size=huge]未闭合');
        const spans = el.querySelectorAll('span');
        expect(spans).toHaveLength(2);
        expect(spans[0].style.fontSize).toBe('1.25em');
        expect(spans[1].style.color).toBe('rgb(229, 72, 77)');
        expect(spans[0].textContent).toBe('大红\n二');
        expect(el.textContent).toContain('[color=url(x)]坏[/color] [size=huge]未闭合');
        dom.window.close();
    });
});
describe('announcement list, local unread state and rich text', () => {
    it('shows a dot without auto-opening a non-popup announcement; opening clears it persistently', async () => {
        const page = setup();
        await page.client.check({ autoPopup: true });
        expect(page.client.hasUnread()).toBe(true);
        expect(page.doc.querySelector('[role=dialog]')).toBeNull();
        expect(page.doc.querySelector('.announcement-unread-dot').hidden).toBe(false);
        await page.client.open();
        expect(page.doc.querySelector('[role=dialog]')).not.toBeNull();
        expect(page.doc.querySelector('.announcement-close-button svg.announcement-close-icon')).not.toBeNull();
        expect(page.doc.querySelector('.announcement-close-button').textContent).toBe('');
        expect(page.client.hasUnread()).toBe(false);
        expect(page.doc.querySelector('.announcement-unread-dot').hidden).toBe(true);
        const body = page.doc.querySelector('.announcement-item');
        expect(body.querySelector('strong').textContent).toBe('bold');
        expect(body.querySelector('mark').textContent).toBe('mark');
        expect(body.querySelector('a').rel).toBe('noopener noreferrer');
        expect(body.querySelector('script')).toBeNull();
        expect(body.textContent).toContain('<script>bad()</script>');
        page.client.close();
        const another = Announcements.create({ fetch: page.fetch, storage: page.dom.window.localStorage, getDocument: () => page.doc });
        await another.check({ autoPopup: true });
        expect(another.hasUnread()).toBe(false);
        another.destroy(); page.client.destroy(); page.dom.window.close();
    });
    it('auto-opens only unread popup revisions, and Escape restores focus', async () => {
        const page = setup();
        page.setRows([{ ...page.getRows()[0], popup: true }]);
        const button = page.doc.getElementById('announcementsButton'); button.focus();
        await page.client.check({ autoPopup: true });
        expect(page.doc.querySelector('[role=dialog]')).not.toBeNull();
        page.doc.dispatchEvent(new page.dom.window.KeyboardEvent('keydown', { key: 'Escape' }));
        expect(page.doc.querySelector('[role=dialog]')).toBeNull();
        expect(page.doc.activeElement).toBe(button);
        await page.client.check({ autoPopup: true, force: true });
        expect(page.doc.querySelector('[role=dialog]')).toBeNull();
        page.setRows([{ ...page.getRows()[0], revision: 2 }]);
        await page.client.check({ autoPopup: true, force: true });
        expect(page.doc.querySelector('[role=dialog]')).not.toBeNull();
        page.client.destroy(); page.dom.window.close();
    });
    it('hides the button until there is at least one announcement', async () => {
        const page = setup();
        const button = page.doc.getElementById('announcementsButton');
        page.setRows([]);
        await page.client.check();
        expect(button.hidden).toBe(true);
        page.setRows([{ id: 'uuid-2', title: 'Hi', content: '', published_at: '2026-10-04T00:00:00Z', visible: true, popup: false, revision: 1 }]);
        await page.client.check({ force: true });
        expect(button.hidden).toBe(false);
        await page.client.open(); page.client.close();
        expect(button.hidden).toBe(false);
        page.setRows([]);
        await page.client.check({ force: true });
        expect(button.hidden).toBe(true);
        page.client.destroy(); page.dom.window.close();
    });
    it('removes hidden entries and coalesces concurrent checks', async () => {
        const page = setup();
        page.setRows([{ ...page.getRows()[0], visible: false, popup: true }]);
        await Promise.all([page.client.check({ autoPopup: true }), page.client.check({ autoPopup: true })]);
        expect(page.fetch).toHaveBeenCalledTimes(1);
        expect(page.client.hasUnread()).toBe(false);
        expect(page.doc.querySelector('[role=dialog]')).toBeNull();
        page.client.destroy(); page.dom.window.close();
    });
    it('does not show stale content after a failed refresh; retries without losing reads', async () => {
        const page = setup(); await page.client.open(); page.client.close();
        page.fetch.mockRejectedValueOnce(new Error('offline'));
        await page.client.open();
        expect(page.doc.querySelector('[role=alert]').textContent).toContain('公告加载失败');
        expect(page.doc.querySelector('.announcement-item')).toBeNull();
        await page.client.check({ force: true });
        expect(page.doc.querySelector('.announcement-item')).not.toBeNull();
        expect(page.client.hasUnread()).toBe(false);
        page.client.destroy(); page.dom.window.close();
    });
    it('keeps working when storage throws and maintains read state within the session', async () => {
        const page = setup();
        const client = Announcements.create({ fetch: page.fetch, getDocument: () => page.doc, storage: { getItem() { throw new Error('denied'); }, setItem() { throw new Error('full'); } } });
        await client.open(); client.close(); await client.check({ autoPopup: true });
        expect(client.hasUnread()).toBe(false);
        client.destroy(); page.client.destroy(); page.dom.window.close();
    });
    it('binds unread dots and the modal to a second UI document', async () => {
        const page = setup();
        const pip = new JSDOM('<!doctype html><body><button id="announcementsButton">notice</button></body>', { url: 'http://localhost/' });
        page.client.bind(pip.window.document);
        await page.client.check();
        expect(pip.window.document.querySelector('.announcement-unread-dot').hidden).toBe(false);
        await page.client.open(pip.window.document);
        expect(pip.window.document.querySelector('[role=dialog]')).not.toBeNull();
        expect(page.doc.querySelector('[role=dialog]')).toBeNull();
        expect(page.doc.querySelector('.announcement-unread-dot').hidden).toBe(true);
        page.client.destroy(); pip.window.close(); page.dom.window.close();
    });
    it('does not reopen a loading list after the user dismisses it', async () => {
        const page = setup(); let resolveFetch;
        page.fetch.mockImplementationOnce(() => new Promise(resolve => { resolveFetch = resolve; }));
        const pending = page.client.open();
        expect(page.doc.querySelector('[role=dialog]').textContent).toContain('正在加载');
        page.client.close();
        resolveFetch({ ok: true, json: async () => ({ announcements: page.getRows() }) });
        await pending;
        expect(page.doc.querySelector('[role=dialog]')).toBeNull();
        expect(page.client.hasUnread()).toBe(true);
        page.client.destroy(); page.dom.window.close();
    });
    it('supports combined bold and highlight without losing reads after temporary hiding', async () => {
        const page = setup(), original = { ...page.getRows()[0], content: '**==both==**' };
        page.setRows([original]); await page.client.open();
        expect(page.doc.querySelector('strong mark').textContent).toBe('both');
        page.client.close(); page.setRows([]); await page.client.open(); page.client.close();
        page.setRows([original]); await page.client.check({ force: true });
        expect(page.client.hasUnread()).toBe(false);
        page.client.destroy(); page.dom.window.close();
    });
    it('notifies onUnreadChange without requiring announcementsButton and refreshes on external read updates', async () => {
        const dom = new JSDOM('<!doctype html><body><button id="settingsButton"></button></body>', { url: 'http://localhost/' });
        const rows = [{ id: 'uuid-ext', title: 'Notice', content: 'Body', published_at: '2026-10-04T00:00:00Z', visible: true, popup: false, revision: 1 }];
        const fetch = vi.fn(async () => ({ ok: true, json: async () => ({ announcements: rows }) }));
        const states = [];
        const client = Announcements.create({
            fetch,
            storage: dom.window.localStorage,
            getStorageKey: () => 'announcementReads:v1:https://example.com',
            getDocument: () => dom.window.document,
            onUnreadChange: (pending) => states.push(pending),
        });
        await client.check({ autoPopup: true });
        expect(states).toEqual([false, true]);
        expect(dom.window.document.querySelector('[role=dialog]')).toBeNull();
        dom.window.localStorage.setItem('announcementReads:v1:https://example.com', JSON.stringify({ 'uuid-ext': 1 }));
        client.refreshRead();
        expect(states).toEqual([false, true, false]);
        client.destroy(); dom.window.close();
    });
    it('delegates unread popup announcements to onAutoPopup instead of opening the inline dialog', async () => {
        const dom = new JSDOM('<!doctype html><body></body>', { url: 'http://localhost/' });
        const rows = [
            { id: 'uuid-p', title: 'Popup', content: 'Urgent', published_at: '2026-10-04T00:00:00Z', visible: true, popup: true, revision: 3 },
            { id: 'uuid-n', title: 'Normal', content: 'Info', published_at: '2026-10-04T00:00:00Z', visible: true, popup: false, revision: 1 },
        ];
        const fetch = vi.fn(async () => ({ ok: true, json: async () => ({ announcements: rows }) }));
        const onAutoPopup = vi.fn();
        const client = Announcements.create({
            fetch,
            storage: dom.window.localStorage,
            getDocument: () => dom.window.document,
            onAutoPopup,
        });
        await client.check({ autoPopup: true });
        expect(dom.window.document.querySelector('[role=dialog]')).toBeNull();
        expect(onAutoPopup).toHaveBeenCalledTimes(1);
        expect(onAutoPopup.mock.calls[0][0].map((r) => r.id)).toEqual(['uuid-p']);
        client.destroy(); dom.window.close();
    });
    it('syncs announcementReads:v1:* keys across windows in local-store-sync.js', () => {
        const fs = require('fs');
        const path = require('path');
        const src = fs.readFileSync(path.resolve(__dirname, '../../static/local-store-sync.js'), 'utf8');
        expect(src).toContain("announcementReads:v1:");
    });
});

function updateSetup(overrides = {}) {
    const dom = new JSDOM('<!doctype html><body><div id="overlay" hidden></div><section id="dialog" hidden><button id="update"></button><button id="later"></button><button id="direct"></button></section></body>', { url: 'http://localhost/' });
    const doc = dom.window.document, order = [];
    const onChecked = vi.fn(() => { order.push('announcement'); });
    const onQuit = vi.fn(() => { order.push('quit'); });
    const state = { relayAvailable: true, connectionMode: 'relay', currentVersion: '1.0.0', latestVersion: '1.1.0', minimumVersion: '0.9.0', updateUrl: 'https://example.com/update', ...overrides };
    dom.window.open = vi.fn();
    const controller = Update.create({ Billing: Hosted.Billing, window: dom.window, storage: dom.window.localStorage, getState: () => state,
        showConfirm: vi.fn().mockResolvedValue(true), onSwitchDirect: async () => { order.push('direct'); }, onChecked, onQuit,
        elements: { overlay: doc.getElementById('overlay'), dialog: doc.getElementById('dialog'), updateButton: doc.getElementById('update'), laterButton: doc.getElementById('later'), directButton: doc.getElementById('direct') } });
    return { dom, doc, order, state, controller, onChecked, onQuit };
}
describe('announcement checks after update decisions', () => {
    it('waits for optional later before checking announcements', async () => {
        const page = updateSetup(); const pending = page.controller.ensure();
        expect(page.onChecked).not.toHaveBeenCalled();
        page.doc.getElementById('later').click();
        await expect(pending).resolves.toBe(true);
        expect(page.doc.getElementById('dialog').hidden).toBe(true);
        expect(page.onChecked).toHaveBeenCalledOnce();
        page.dom.window.close();
    });
    it('checks immediately after a completed no-update check', async () => {
        const page = updateSetup({ latestVersion: '1.0.0' });
        await page.controller.ensure(); expect(page.onChecked).toHaveBeenCalledOnce(); page.dom.window.close();
    });
    it('waits until the switch to direct mode has completed', async () => {
        const page = updateSetup({ minimumVersion: '1.1.0' }); const pending = page.controller.ensure();
        expect(page.order).toEqual([]); page.doc.getElementById('direct').click();
        await expect(pending).resolves.toBe(false); expect(page.order).toEqual(['direct', 'announcement']); page.dom.window.close();
    });
    it.each([['optional', {}], ['required', { minimumVersion: '1.1.0' }]])('quits without announcements after choosing an %s download', async (_label, overrides) => {
        const page = updateSetup(overrides); void page.controller.ensure();
        page.doc.getElementById('update').click(); await new Promise(resolve => setTimeout(resolve, 0));
        expect(page.order).toEqual(['quit']); expect(page.onChecked).not.toHaveBeenCalled();
        expect(page.doc.getElementById('dialog').hidden).toBe(false); page.dom.window.close();
    });
});
