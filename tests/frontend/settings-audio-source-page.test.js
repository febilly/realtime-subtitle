const { createPageHarness, defaultFetchResponse } = require('./helpers/page-harness');

const target = { pid: 42, hwnd: '9', created: '123', executable: 'player.exe', title: 'Player' };
const mic = { id: 'usb-1', name: 'USB mic' };

async function openSettings({ provider = 'soniox', vrchat = false, source = 'system' } = {}) {
    let settings = {
        desktop_enabled: source !== 'microphone', microphone_enabled: source !== 'system',
        desktop_mode: 'output', microphone_device_id: '', output_device_id: 'speaker-1',
        window: null, remember: false,
    };
    const page = await createPageHarness({
        page: 'settings',
        fetch: async (url, request = {}) => {
            const res = defaultFetchResponse(url, {
                ...request, featurePacks: { vrchat },
                uiConfig: { provider, env_key_present: { gemini: true, soniox: true } },
            });
            if (url === '/microphones') res.json = async () => ({ available: true, devices: [mic] });
            if (url === '/output-devices') res.json = async () => ({
                available: true, devices: [{ id: 'speaker-1', name: 'Speaker' }],
            });
            if (url === '/audio-windows') res.json = async () => ({ available: true, windows: [target] });
            if (url === '/audio-source') {
                if (request.method === 'POST') settings = JSON.parse(request.body).settings;
                res.json = async () => ({ settings });
            }
            if (url === '/listen/enabled') res.json = async () => JSON.parse(request.body);
            return res;
        },
    });
    const get = (id) => page.document.getElementById(id);
    const choose = (value) => page.document.querySelector('#listenInputSeg [data-val="' + value + '"]').click();
    const select = (id, value) => {
        get(id).value = value;
        get(id).dispatchEvent(new page.window.Event('change', { bubbles: true }));
    };
    const confirm = async () => {
        get('unsavedConfirmBtn').click();
        await page.flush();
    };
    const writes = () => page.fetchCalls
        .filter(([url, req]) => req?.method === 'POST' && url !== '/local-store')
        .map(([url]) => url);
    return { ...page, get, choose, select, confirm, writes, settings: () => settings };
}

describe('Shared audio input without VRChat', () => {
    it('syncs the quick panel selection and restores the latest source after discarding a draft', async () => {
        const p = await openSettings();
        try {
            const activeSource = () => p.document.querySelector('#listenInputSeg .active').dataset.val;
            const changeFromQuickPanel = async (desktop, microphone) => {
                Object.assign(p.settings(), { desktop_enabled: desktop, microphone_enabled: microphone });
                await p.emitFrame({ type: 'audio_source_changed' });
            };
            await changeFromQuickPanel(true, true);
            expect(activeSource()).toBe('mix');
            expect(p.get('unsavedBar').hidden).toBe(true);
            p.choose('microphone');
            await changeFromQuickPanel(true, false);
            expect(activeSource()).toBe('microphone');
            p.get('unsavedDiscardBtn').click();
            expect(activeSource()).toBe('system');
            expect(p.writes()).toEqual([]);
        } finally { p.close(); }
    });

    it('saves without closing from the Save button while Confirm saves and closes', async () => {
        const p = await openSettings();
        const close = vi.spyOn(p.window, 'close').mockImplementation(() => {});
        try {
            p.choose('microphone');
            p.select('listenMicSelect', mic.id);
            expect(p.get('unsavedBar').hidden).toBe(false);
            expect(p.get('unsavedSaveBtn').textContent).toBe('Save');

            p.get('unsavedSaveBtn').click();
            await p.flush();

            expect(p.writes()).toEqual(['/audio-source']);
            expect(close).not.toHaveBeenCalled();
            expect(p.get('unsavedBar').hidden).toBe(true);

            p.get('listenRememberToggle').click();
            expect(p.get('unsavedBar').hidden).toBe(false);
            p.get('unsavedConfirmBtn').click();
            await p.flush();

            expect(close).toHaveBeenCalledOnce();
        } finally {
            close.mockRestore();
            p.close();
        }
    });

    it.each(['soniox', 'gemini', 'local'])('uses the selected mic on %s only after confirmation', async (provider) => {
        const p = await openSettings({ provider });
        try {
            expect(p.get('navSpeak').hidden).toBe(true);
            expect(p.get('listenInputSeg').hidden).toBe(false);
            p.choose('microphone');
            expect(p.get('listenDesktopField').hidden).toBe(true);
            p.select('listenMicSelect', mic.id);
            p.get('listenRememberToggle').click();
            expect(p.writes()).toEqual([]);
            p.get('unsavedDiscardBtn').click();
            expect(p.get('listenMicField').hidden).toBe(true);
            expect(p.get('listenRememberToggle').checked).toBe(false);
            p.get('listenModeWindowBtn').click();
            p.choose('microphone');
            p.select('listenMicSelect', mic.id);
            p.get('listenRememberToggle').click();
            await p.confirm();
            expect(p.writes()).toEqual(['/audio-source']);
            expect(p.settings()).toMatchObject({
                microphone_device_id: mic.id, microphone_enabled: true, desktop_enabled: false, remember: true,
            });
        } finally { p.close(); }
    });

    it('validates a window only for desktop capture and sends its full identity with a mixed source', async () => {
        const p = await openSettings();
        try {
            p.choose('mix');
            p.get('listenModeWindowBtn').click();
            expect(p.get('listenMixHint').hidden).toBe(false);
            await p.confirm();
            expect(p.writes()).toEqual([]);
            p.select('listenSourceSelect', '0');
            p.select('listenMicSelect', mic.id);
            p.get('listenRefreshSourcesBtn').click();
            await p.flush();
            expect(p.get('listenSourceSelect').value).toBe('0');
            expect(p.get('listenMicSelect').value).toBe(mic.id);
            await p.confirm();
            expect(p.writes()).toEqual(['/audio-source']);
            expect(p.settings()).toMatchObject({
                desktop_enabled: true, microphone_enabled: true, microphone_device_id: mic.id,
                desktop_mode: 'window', window: target, output_device_id: 'speaker-1',
            });
        } finally { p.close(); }
    });

    it('switches providers and updates shared audio without touching listen switch when VRChat is off', async () => {
        const p = await openSettings();
        try {
            expect(p.get('listenMasterPill').hidden).toBe(true);
            p.choose('mix');
            p.document.querySelector('#listenProviderSeg [data-val="gemini"]').click();
            await p.confirm();
            expect(p.writes()).toEqual(['/audio-source', '/setup']);
            const setupCall = p.fetchCalls.find(([url]) => url === '/setup');
            expect(JSON.parse(setupCall[1].body)).toMatchObject({
                provider: 'gemini',
                ui_translation_mode: 'fast',
            });
            expect(p.fetchCalls.filter(([url]) => url === '/listen/enabled')).toHaveLength(0);
        } finally { p.close(); }
    });

    it('removes the shared mic before enabling split streams while preserving saved Listen switch state', async () => {
        const p = await openSettings({ source: 'microphone' });
        try {
            const pack = p.document.querySelector('#aboutPacksList input');
            expect(p.get('listenMasterPill').hidden).toBe(true);
            pack.click();
            expect(p.get('listenInputSeg').hidden).toBe(true);
            expect(p.get('listenMasterPill').hidden).toBe(false);
            expect(p.get('listenEnabledToggle').checked).toBe(true);
            pack.click();
            expect(p.get('listenMasterPill').hidden).toBe(true);
            expect(p.writes()).toEqual([]);
            pack.click();
            await p.confirm();
            expect(p.writes()).toEqual(['/audio-source', '/feature-packs']);
            expect(p.settings().microphone_enabled).toBe(false);
        } finally { p.close(); }
    });

    it('stops the independent stream before enabling mixed capture', async () => {
        const p = await openSettings({ vrchat: true });
        try {
            expect(p.get('listenInputSeg').hidden).toBe(true);
            p.document.querySelector('#aboutPacksList input').click();
            p.choose('mix');
            await p.confirm();
            expect(p.writes()).toEqual(['/feature-packs', '/audio-source']);
            expect(p.settings().microphone_enabled).toBe(true);
        } finally { p.close(); }
    });
});
