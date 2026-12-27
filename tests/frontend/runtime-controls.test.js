const { JSDOM } = require('jsdom');
const RuntimeControls = require('../../static/js/runtime-controls');

function jsonResponse(data, options = {}) {
    return {
        ok: options.ok !== false,
        status: options.status || (options.ok === false ? 500 : 200),
        json: vi.fn().mockResolvedValue(data),
    };
}

function setup(overrides = {}) {
    const dom = new JSDOM(`<!doctype html><body>
        <button id="display"><svg id="displayIcon"></svg></button>
        <button id="pause"><svg id="pauseIcon"></svg></button>
        <button id="audio"><svg id="audioIcon"></svg></button>
        <button id="overlay"></button>
        <button id="vr" style="display: none;"></button>
    </body>`, { url: 'http://localhost/' });
    const document = dom.window.document;
    const state = {
        displayMode: 'both',
        isPaused: false,
        audioSource: 'system',
        overlayOpen: false,
        lockManualControls: false,
        ...(overrides.state || {}),
    };
    const fetch = overrides.fetch || vi.fn().mockResolvedValue(jsonResponse({ open: false, available: true }));
    const setControlIcon = vi.fn();
    const renderSubtitles = vi.fn();
    const sessionCostPause = vi.fn();
    const logger = { log: vi.fn(), warn: vi.fn(), error: vi.fn() };
    const controller = RuntimeControls.create({
        elements: {
            displayModeButton: document.getElementById('display'),
            displayModeIcon: document.getElementById('displayIcon'),
            pauseButton: document.getElementById('pause'),
            pauseIcon: document.getElementById('pauseIcon'),
            audioSourceButton: document.getElementById('audio'),
            audioSourceIcon: document.getElementById('audioIcon'),
            overlayButton: document.getElementById('overlay'),
            vrOverlayButton: document.getElementById('vr'),
        },
        getState: () => state,
        updateState: (patch) => Object.assign(state, patch),
        fetch,
        showAudioSource: overrides.showAudioSource,
        storage: dom.window.localStorage,
        t: (key, params) => params ? `${key}:${params.current}>${params.next}` : key,
        setControlIcon,
        renderSubtitles,
        sessionCostPause,
        console: logger,
    });
    return {
        dom, document, state, fetch, setControlIcon, renderSubtitles,
        sessionCostPause, logger, controller,
    };
}

describe('RuntimeControls', () => {
    it('normalizes and cycles display/audio modes in the existing order', () => {
        expect(RuntimeControls.getNextDisplayMode('both')).toBe('original');
        expect(RuntimeControls.getNextDisplayMode('original')).toBe('translation');
        expect(RuntimeControls.getNextDisplayMode('translation')).toBe('both');
        expect(RuntimeControls.getNextDisplayMode('bogus')).toBe('both');
        expect(RuntimeControls.normalizeAudioSource(' MIX ')).toBe('mix');
        expect(RuntimeControls.normalizeAudioSource('bogus')).toBe('system');
        expect(RuntimeControls.getNextAudioSource('system')).toBe('microphone');
        expect(RuntimeControls.getNextAudioSource('microphone')).toBe('mix');
        expect(RuntimeControls.getNextAudioSource('mix')).toBe('system');
    });

    it('cycles display mode, persists it, updates title, and rerenders', () => {
        const page = setup();
        page.controller.init({ refreshOverlay: false });
        const button = page.document.getElementById('display');
        const icon = page.document.getElementById('displayIcon');
        page.controller.updateDisplayModeButton();
        expect(page.setControlIcon).toHaveBeenLastCalledWith(icon, 'eye');
        button.click();
        expect(page.state.displayMode).toBe('original');
        expect(page.dom.window.localStorage.getItem('displayMode')).toBe('original');
        expect(button.title).toBe('display_mode_format:display_mode_original>display_mode_translation');
        expect(page.setControlIcon).toHaveBeenLastCalledWith(icon, 'eye-original');
        button.click();
        expect(page.state.displayMode).toBe('translation');
        expect(page.setControlIcon).toHaveBeenLastCalledWith(icon, 'eye-translation');
        button.click();
        expect(page.state.displayMode).toBe('both');
        expect(page.setControlIcon).toHaveBeenLastCalledWith(icon, 'eye');
        expect(page.renderSubtitles).toHaveBeenCalledTimes(3);
        page.dom.window.close();
    });

    it('blocks pause, audio source, and overlay endpoints while manual controls are locked', async () => {
        const page = setup({ state: { lockManualControls: true } });
        page.controller.init({ refreshOverlay: false });
        page.document.getElementById('pause').click();
        page.document.getElementById('audio').click();
        page.document.getElementById('overlay').click();
        await Promise.resolve();
        expect(page.fetch).not.toHaveBeenCalled();
        expect(page.state).toMatchObject({ isPaused: false, audioSource: 'system', overlayOpen: false });
        page.dom.window.close();
    });

    it('updates pause state only after successful pause/resume endpoints', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse({}))
            .mockResolvedValueOnce(jsonResponse({}, { ok: false, status: 503 }))
            .mockResolvedValueOnce(jsonResponse({}));
        const page = setup({ fetch });
        expect(await page.controller.togglePause()).toBe(true);
        expect(fetch).toHaveBeenNthCalledWith(1, '/pause', { method: 'POST' });
        expect(page.state.isPaused).toBe(true);
        expect(page.sessionCostPause).toHaveBeenCalledOnce();
        expect(await page.controller.togglePause()).toBe(false);
        expect(page.state.isPaused).toBe(true);
        expect(await page.controller.togglePause()).toBe(true);
        expect(fetch).toHaveBeenNthCalledWith(3, '/resume', { method: 'POST' });
        expect(page.state.isPaused).toBe(false);
        page.dom.window.close();
    });

    it('opens the selector without cycling or changing live capture', async () => {
        const showAudioSource = vi.fn().mockResolvedValue(true);
        const page = setup({ showAudioSource });
        expect(await page.controller.switchAudioSource()).toBe(true);
        expect(showAudioSource).toHaveBeenCalledOnce();
        expect(page.fetch).not.toHaveBeenCalled();
        expect(page.state.audioSource).toBe('system');
        page.dom.window.close();
    });

    it.each([['system', 'volume-2'], ['microphone', 'mic'], ['mix', 'blend']])(
        'keeps the existing %s toolbar icon when VRChat pack is off', (audioSource, icon) => {
            const page = setup({ state: { audioSource, vrchatPackEnabled: false } });
            page.controller.updateAudioSourceButton();
            expect(page.setControlIcon).toHaveBeenLastCalledWith(page.document.getElementById('audioIcon'), icon);
            page.dom.window.close();
        },
    );

    it.each(['system', 'microphone', 'mix'])(
        'always shows the speaker icon for %s when VRChat pack is enabled', (audioSource) => {
            const page = setup({ state: { audioSource, vrchatPackEnabled: true, listenEnabled: true } });
            page.controller.updateAudioSourceButton();
            expect(page.setControlIcon).toHaveBeenLastCalledWith(page.document.getElementById('audioIcon'), 'volume-2');
            expect(page.document.getElementById('audio').title).toContain('audio_source_system');
            page.dom.window.close();
        },
    );

    it('uses backend capture settings and ignores legacy automatic persistence', async () => {
        const fetch = vi.fn().mockResolvedValue(jsonResponse({ source: 'mix' }));
        const page = setup({ fetch });
        page.dom.window.localStorage.setItem('audioSource', 'microphone');
        expect(await page.controller.fetchInitialAudioSource()).toBe(true);
        expect(fetch).toHaveBeenCalledWith('/audio-source');
        expect(page.state.audioSource).toBe('mix');
        expect(page.dom.window.localStorage.getItem('audioSource')).toBe('microphone');
        page.dom.window.close();
    });

    it('synchronizes overlay frames and handles available/unavailable endpoint results', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse({ available: true, open: true }))
            .mockResolvedValueOnce(jsonResponse({ available: false }));
        const page = setup({ fetch });
        page.controller.syncOverlayState(true);
        const button = page.document.getElementById('overlay');
        expect(page.state.overlayOpen).toBe(true);
        expect(button.classList.contains('active')).toBe(true);
        expect(button.title).toBe('overlay_close');
        expect(await page.controller.toggleOverlay()).toBe(true);
        expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ action: 'toggle' });
        expect(page.state.overlayOpen).toBe(true);
        expect(await page.controller.refreshOverlayState()).toBe(false);
        expect(button.style.display).toBe('none');
        page.controller.syncOverlayState(false);
        expect(button.classList.contains('active')).toBe(false);
        expect(button.title).toBe('overlay_open');
        page.dom.window.close();
    });

    it('restores the remembered VR overlay switch and position mode on load', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse({ available: true, open: false, attach_mode: 'world' }))
            .mockResolvedValueOnce(jsonResponse({ status: 'ok', attach_mode: 'body' }))
            .mockResolvedValueOnce(jsonResponse({ status: 'ok', open: true, connected: false }));
        const page = setup({ fetch });
        page.dom.window.localStorage.setItem('vrOverlayEnabled', 'true');
        page.dom.window.localStorage.setItem('vrOverlayAttachMode', 'body');

        expect(await page.controller.restoreVrOverlayState()).toBe(true);
        expect(fetch.mock.calls.map((c) => c[1] && JSON.parse(c[1].body))).toEqual([
            undefined,
            { action: 'config', attach_mode: 'body' },
            { action: 'open' },
        ]);
        const button = page.document.getElementById('vr');
        expect(button.style.display).toBe('');
        expect(button.classList.contains('active')).toBe(true);
        // SteamVR not running yet: no error, just a waiting hint
        expect(button.title).toBe('vr_overlay_waiting');

        page.controller.syncVrOverlayState({ visible: true, connected: true });
        expect(button.title).toBe('vr_overlay_close');
        page.dom.window.close();
    });

    it('remembers VR overlay toggles, including closes from inside VR', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse({ available: true, open: false, attach_mode: 'body' }))
            .mockResolvedValueOnce(jsonResponse({ status: 'ok', available: true, open: true }));
        const page = setup({ fetch });
        const storage = page.dom.window.localStorage;
        await page.controller.restoreVrOverlayState();
        expect(fetch).toHaveBeenCalledTimes(1);

        expect(await page.controller.toggleVrOverlay()).toBe(true);
        expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({ action: 'open' });
        expect(storage.getItem('vrOverlayEnabled')).toBe('true');

        // the initial state frame on connect must not clear the remembered switch
        page.controller.syncVrOverlayState({ visible: false, connected: false });
        expect(storage.getItem('vrOverlayEnabled')).toBe('true');
        page.controller.syncVrOverlayState({ visible: false, connected: false, closed_from_overlay: true });
        expect(storage.getItem('vrOverlayEnabled')).toBe('false');
        page.dom.window.close();
    });

    it('keeps the VR button hidden when SteamVR support is unavailable', async () => {
        const fetch = vi.fn().mockResolvedValueOnce(jsonResponse({ available: false }));
        const page = setup({ fetch });
        page.dom.window.localStorage.setItem('vrOverlayEnabled', 'true');
        expect(await page.controller.restoreVrOverlayState()).toBe(false);
        expect(page.document.getElementById('vr').style.display).toBe('none');
        expect(fetch).toHaveBeenCalledTimes(1);
        expect(RuntimeControls.normalizeVrAttachMode('nope')).toBe('body');
        page.dom.window.close();
    });

    it('synchronizes recognition pause frames without calling an endpoint', () => {
        const page = setup();
        page.controller.syncPauseState(true);
        expect(page.state.isPaused).toBe(true);
        expect(page.document.getElementById('pause').classList.contains('is-paused')).toBe(true);
        expect(page.document.getElementById('pause').title).toBe('resume');
        expect(page.fetch).not.toHaveBeenCalled();
        page.dom.window.close();
    });

    it('switches audio source button tooltip between translate, recognize, and audio sources', () => {
        const page = setup({ state: { vrchatPackEnabled: true, listenTranslationEnabled: true, listenEnabled: true, isPaused: false } });
        const button = page.document.getElementById('audio');
        page.controller.updateAudioSourceButton();
        expect(button.title).toBe('listen_button_tooltip_translate:audio_source_system>undefined');

        page.state.isPaused = true;
        page.controller.updateAudioSourceButton();
        expect(button.title).toBe('listen_button_paused_translate');

        page.state.listenEnabled = false;
        page.controller.updateAudioSourceButton();
        expect(button.title).toBe('listen_button_off_translate');

        page.state.listenTranslationEnabled = false;
        page.controller.updateAudioSourceButton();
        expect(button.title).toBe('listen_button_off');

        page.state.listenEnabled = true;
        page.controller.updateAudioSourceButton();
        expect(button.title).toBe('listen_button_paused');

        page.state.isPaused = false;
        page.controller.updateAudioSourceButton();
        expect(button.title).toBe('listen_button_tooltip:audio_source_system>undefined');

        page.state.vrchatPackEnabled = false;
        page.controller.updateAudioSourceButton();
        expect(button.title).toBe('audio_capture_tooltip:audio_source_system>undefined');
        page.dom.window.close();
    });
});
