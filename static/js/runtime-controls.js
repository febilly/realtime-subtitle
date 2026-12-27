(function (root) {
    'use strict';

    const DISPLAY_MODES = ['both', 'original', 'translation'];
    const AUDIO_SOURCES = ['system', 'microphone', 'mix'];
    const VR_ATTACH_MODES = ['world', 'head', 'body'];
    const DEFAULT_VR_ATTACH_MODE = 'body';
    const VR_OVERLAY_ENABLED_KEY = 'vrOverlayEnabled';
    const VR_ATTACH_MODE_KEY = 'vrOverlayAttachMode';

    function normalizeVrAttachMode(mode) {
        const value = String(mode || '').trim().toLowerCase();
        return VR_ATTACH_MODES.includes(value) ? value : DEFAULT_VR_ATTACH_MODE;
    }

    function getNextDisplayMode(mode) {
        if (mode === 'both') return 'original';
        if (mode === 'original') return 'translation';
        return 'both';
    }

    function normalizeAudioSource(source) {
        const value = String(source || '').trim().toLowerCase();
        return AUDIO_SOURCES.includes(value) ? value : 'system';
    }

    function getNextAudioSource(source) {
        const current = normalizeAudioSource(source);
        const index = AUDIO_SOURCES.indexOf(current);
        return AUDIO_SOURCES[(index + 1) % AUDIO_SOURCES.length];
    }

    function create(options = {}) {
        const elements = options.elements || {};
        const displayModeButton = elements.displayModeButton || options.displayModeButton || null;
        const displayModeIcon = elements.displayModeIcon || options.displayModeIcon
            || (displayModeButton && typeof displayModeButton.querySelector === 'function'
                ? displayModeButton.querySelector('svg')
                : null);
        const pauseButton = elements.pauseButton || options.pauseButton || null;
        const pauseIcon = elements.pauseIcon || options.pauseIcon || null;
        const audioSourceButton = elements.audioSourceButton || options.audioSourceButton || null;
        const audioSourceIcon = elements.audioSourceIcon || options.audioSourceIcon || null;
        const overlayButton = elements.overlayButton || options.overlayButton || null;
        const vrOverlayButton = elements.vrOverlayButton || options.vrOverlayButton || null;
        const getState = typeof options.getState === 'function' ? options.getState : () => ({});
        const updateState = typeof options.updateState === 'function' ? options.updateState : () => {};
        const fetchRef = typeof options.fetch === 'function'
            ? options.fetch
            : (typeof root.fetch === 'function' ? root.fetch.bind(root) : null);
        const storage = options.storage || root.localStorage;
        const t = typeof options.t === 'function' ? options.t : (key) => key;
        const setControlIcon = typeof options.setControlIcon === 'function' ? options.setControlIcon : () => {};
        const renderSubtitles = typeof options.renderSubtitles === 'function' ? options.renderSubtitles : () => {};
        const sessionCostPause = typeof options.sessionCostPause === 'function' ? options.sessionCostPause : () => {};
        const consoleRef = options.console || root.console || { log() {}, warn() {}, error() {} };
        let initialized = false;
        let handlers = null;
        let overlayAvailable = options.overlayAvailable !== undefined ? !!options.overlayAvailable : true;
        let vrOverlayAvailable = !!options.vrOverlayAvailable;
        let vrOverlayOpen = !!options.vrOverlayOpen;
        let vrOverlayConnected = !!options.vrOverlayConnected;

        function state() {
            const current = getState();
            return current && typeof current === 'object' ? current : {};
        }

        function updatePauseButtonUi() {
            if (!pauseButton || !pauseIcon) return;
            const paused = !!state().isPaused;
            setControlIcon(pauseIcon, paused ? 'play' : 'pause');
            pauseButton.title = paused ? t('resume') : t('pause');
            pauseButton.classList.toggle('is-paused', paused);
        }

        function updateDisplayModeButton() {
            if (!displayModeButton) return;
            const displayMode = state().displayMode;
            let nextKey;
            let currentKey;
            let iconName;
            if (displayMode === 'both') {
                nextKey = 'display_mode_original';
                currentKey = 'display_mode_both';
                iconName = 'eye';
            } else if (displayMode === 'original') {
                nextKey = 'display_mode_translation';
                currentKey = 'display_mode_original';
                iconName = 'eye-original';
            } else {
                nextKey = 'display_mode_both';
                currentKey = 'display_mode_translation';
                iconName = 'eye-translation';
            }
            if (displayModeIcon) setControlIcon(displayModeIcon, iconName);
            if (displayModeButton.dataset) {
                displayModeButton.dataset.displayMode = displayMode || 'both';
            }
            const currentName = t(currentKey);
            const nextName = t(nextKey);
            displayModeButton.title = t('display_mode_format', { current: currentName, next: nextName });
        }

        function updateAudioSourceButton() {
            if (!audioSourceButton || !audioSourceIcon) return;
            const current = state();
            const audioSource = normalizeAudioSource(current.audioSource);
            updateState({ audioSource });
            const effectiveSource = current.vrchatPackEnabled ? 'system' : audioSource;
            let currentKey;
            if (effectiveSource === 'microphone') {
                setControlIcon(audioSourceIcon, 'mic');
                currentKey = 'audio_source_microphone';
            } else if (effectiveSource === 'mix') {
                setControlIcon(audioSourceIcon, 'blend');
                currentKey = 'audio_source_mix';
            } else {
                setControlIcon(audioSourceIcon, 'volume-2');
                currentKey = 'audio_source_system';
            }
            const currentName = t(currentKey);
            if (current.vrchatPackEnabled) {
                const translating = current.listenTranslationEnabled !== false;
                if (current.listenEnabled === false) {
                    audioSourceButton.title = t(translating ? 'listen_button_off_translate' : 'listen_button_off');
                } else if (current.isPaused) {
                    audioSourceButton.title = t(translating ? 'listen_button_paused_translate' : 'listen_button_paused');
                } else {
                    audioSourceButton.title = t(
                        translating ? 'listen_button_tooltip_translate' : 'listen_button_tooltip',
                        { current: currentName },
                    );
                }
            } else {
                audioSourceButton.title = t('audio_capture_tooltip', { current: currentName });
            }
        }

        function updateOverlayButton() {
            if (!overlayButton) return;
            if (!overlayAvailable) {
                overlayButton.style.display = 'none';
            }
            const overlayOpen = !!state().overlayOpen;
            overlayButton.title = overlayOpen ? t('overlay_close') : t('overlay_open');
            overlayButton.classList.toggle('active', overlayOpen);
        }

        function readStorage(key) {
            try {
                return storage.getItem(key);
            } catch (_) {
                return null;
            }
        }

        function writeStorage(key, value) {
            try {
                storage.setItem(key, value);
            } catch (error) {
                consoleRef.warn(`Unable to persist ${key}:`, error);
            }
        }

        function getVrAttachMode() {
            return normalizeVrAttachMode(readStorage(VR_ATTACH_MODE_KEY));
        }

        function isVrOverlayAvailable() {
            return vrOverlayAvailable;
        }

        function updateVrOverlayButton() {
            if (!vrOverlayButton) return;
            vrOverlayButton.style.display = vrOverlayAvailable && !state().lockManualControls ? '' : 'none';
            let key = 'vr_overlay_open';
            if (vrOverlayOpen) key = vrOverlayConnected ? 'vr_overlay_close' : 'vr_overlay_waiting';
            vrOverlayButton.title = t(key);
            vrOverlayButton.classList.toggle('active', vrOverlayOpen);
        }

        function applyVrOverlayState(result) {
            const open = result && (result.open !== undefined ? result.open : result.visible);
            vrOverlayOpen = !!open;
            vrOverlayConnected = vrOverlayOpen && !!(result && result.connected);
            updateVrOverlayButton();
        }

        async function postVrOverlay(payload) {
            const response = await fetchRef('/vr-overlay', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            return response.json();
        }

        // 页面加载时恢复上次的 VR 悬浮窗开关与位置模式。SteamVR 未运行也照常打开：
        // VR 悬浮窗进程会静默等待 SteamVR 启动，不报错。
        async function restoreVrOverlayState() {
            if (!vrOverlayButton || !fetchRef) return false;
            try {
                const response = await fetchRef('/vr-overlay');
                const result = await response.json();
                vrOverlayAvailable = !!(result && result.available !== false);
                if (!vrOverlayAvailable) {
                    updateVrOverlayButton();
                    return false;
                }
                applyVrOverlayState(result);
                if (state().lockManualControls) return true;
                if (state().vrchatPackEnabled === false) {
                    if (result.open) {
                        applyVrOverlayState(await postVrOverlay({ action: 'close' }));
                    }
                    return true;
                }
                const mode = getVrAttachMode();
                if (result.attach_mode !== mode) {
                    await postVrOverlay({ action: 'config', attach_mode: mode });
                }
                if (readStorage(VR_OVERLAY_ENABLED_KEY) === 'true' && !result.open) {
                    applyVrOverlayState(await postVrOverlay({ action: 'open' }));
                }
                return true;
            } catch (error) {
                consoleRef.error('Failed to restore VR overlay state:', error);
                return false;
            }
        }

        async function closeVrOverlayForPack() {
            if (state().lockManualControls || !fetchRef || !vrOverlayOpen) return false;
            try {
                const result = await postVrOverlay({ action: 'close' });
                if (result) applyVrOverlayState(result);
                return true;
            } catch (error) {
                consoleRef.error('Error closing VR subtitle overlay for disabled pack:', error);
                return false;
            }
        }

        async function toggleVrOverlay() {
            if (state().lockManualControls || state().vrchatPackEnabled === false || !fetchRef) return false;
            try {
                const result = await postVrOverlay({ action: vrOverlayOpen ? 'close' : 'open' });
                if (!result || result.available === false) {
                    vrOverlayAvailable = false;
                    updateVrOverlayButton();
                    return false;
                }
                applyVrOverlayState(result);
                writeStorage(VR_OVERLAY_ENABLED_KEY, vrOverlayOpen ? 'true' : 'false');
                return true;
            } catch (error) {
                consoleRef.error('Error toggling VR subtitle overlay:', error);
                return false;
            }
        }

        function syncVrOverlayState(frame) {
            applyVrOverlayState(frame);
            // 在 VR 里点了悬浮窗自己的关闭按钮：同样记为用户关闭，下次启动不再自动打开
            if (frame && frame.closed_from_overlay) writeStorage(VR_OVERLAY_ENABLED_KEY, 'false');
        }

        async function setVrAttachMode(mode) {
            const normalized = normalizeVrAttachMode(mode);
            writeStorage(VR_ATTACH_MODE_KEY, normalized);
            if (!fetchRef) return false;
            try {
                const result = await postVrOverlay({ action: 'config', attach_mode: normalized });
                return !!(result && result.status === 'ok');
            } catch (error) {
                consoleRef.error('Failed to set VR overlay position mode:', error);
                return false;
            }
        }

        async function resetVrOverlayPosition() {
            if (!fetchRef) return false;
            try {
                const result = await postVrOverlay({ action: 'reset_position' });
                return !!(result && result.status === 'ok');
            } catch (error) {
                consoleRef.error('Failed to reset VR overlay position:', error);
                return false;
            }
        }

        function cycleDisplayMode() {
            const displayMode = getNextDisplayMode(state().displayMode);
            updateState({ displayMode });
            storage.setItem('displayMode', displayMode);
            updateDisplayModeButton();
            renderSubtitles();
            consoleRef.log(`Display mode switched to: ${displayMode}`);
            return displayMode;
        }

        async function togglePause() {
            const current = state();
            if (current.lockManualControls || !fetchRef) return false;
            try {
                if (current.isPaused) {
                    const response = await fetchRef('/resume', { method: 'POST' });
                    if (response.ok) {
                        updateState({ isPaused: false });
                        updatePauseButtonUi();
                        renderSubtitles();
                        consoleRef.log('Recognition resumed');
                        return true;
                    }
                } else {
                    const response = await fetchRef('/pause', { method: 'POST' });
                    if (response.ok) {
                        updateState({ isPaused: true });
                        updatePauseButtonUi();
                        consoleRef.log('Recognition paused');
                        sessionCostPause();
                        return true;
                    }
                }
            } catch (error) {
                consoleRef.error('Error toggling pause state:', error);
            }
            return false;
        }

        async function fetchInitialAudioSource() {
            if (!fetchRef) return false;
            try {
                const response = await fetchRef('/audio-source');
                if (!response.ok) return false;
                const data = await response.json();
                if (data && typeof data.source === 'string') {
                    updateState({ audioSource: normalizeAudioSource(data.source) });
                    updateAudioSourceButton();
                }
                return true;
            } catch (error) {
                consoleRef.error('Failed to fetch current audio source:', error);
                return false;
            }
        }

        async function switchAudioSource() {
            if (state().lockManualControls || typeof options.showAudioSource !== 'function') return false;
            return options.showAudioSource();
        }

        async function refreshOverlayState() {
            if (!overlayButton || !fetchRef) return false;
            try {
                const response = await fetchRef('/overlay');
                const result = await response.json();
                if (!result || result.available === false) {
                    overlayAvailable = false;
                    overlayButton.style.display = 'none';
                    return false;
                }
                overlayAvailable = true;
                updateState({ overlayOpen: !!result.open });
                updateOverlayButton();
                return true;
            } catch (error) {
                consoleRef.error('Failed to query overlay state:', error);
                return false;
            }
        }

        async function toggleOverlay() {
            if (state().lockManualControls || !fetchRef) return false;
            try {
                const response = await fetchRef('/overlay', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ action: 'toggle' }),
                });
                const result = await response.json();
                if (result && result.available === false) {
                    if (overlayButton) overlayButton.style.display = 'none';
                    return false;
                }
                updateState({ overlayOpen: !!(result && result.open) });
                updateOverlayButton();
                return true;
            } catch (error) {
                consoleRef.error('Error toggling subtitle overlay:', error);
                return false;
            }
        }

        function syncPauseState(paused) {
            updateState({ isPaused: !!paused });
            updatePauseButtonUi();
            renderSubtitles();
        }

        function syncOverlayState(open) {
            updateState({ overlayOpen: !!open });
            updateOverlayButton();
        }

        function init(initOptions = {}) {
            if (initialized) return false;
            initialized = true;
            handlers = {
                displayMode: () => cycleDisplayMode(),
                pause: () => { void togglePause(); },
                audioSource: () => { void switchAudioSource(); },
                overlay: () => { void toggleOverlay(); },
                vrOverlay: () => { void toggleVrOverlay(); },
            };
            if (displayModeButton) displayModeButton.addEventListener('click', handlers.displayMode);
            if (pauseButton) pauseButton.addEventListener('click', handlers.pause);
            if (audioSourceButton) audioSourceButton.addEventListener('click', handlers.audioSource);
            if (overlayButton) overlayButton.addEventListener('click', handlers.overlay);
            if (vrOverlayButton) vrOverlayButton.addEventListener('click', handlers.vrOverlay);
            updateDisplayModeButton();
            updatePauseButtonUi();
            updateAudioSourceButton();
            updateOverlayButton();
            updateVrOverlayButton();
            if (overlayButton && initOptions.refreshOverlay !== false) void refreshOverlayState();
            return true;
        }

        function destroy() {
            if (!initialized || !handlers) return false;
            if (displayModeButton) displayModeButton.removeEventListener('click', handlers.displayMode);
            if (pauseButton) pauseButton.removeEventListener('click', handlers.pause);
            if (audioSourceButton) audioSourceButton.removeEventListener('click', handlers.audioSource);
            if (overlayButton) overlayButton.removeEventListener('click', handlers.overlay);
            if (vrOverlayButton) vrOverlayButton.removeEventListener('click', handlers.vrOverlay);
            initialized = false;
            handlers = null;
            return true;
        }

        return {
            init,
            destroy,
            cycleDisplayMode,
            togglePause,
            fetchInitialAudioSource,
            switchAudioSource,
            refreshOverlayState,
            toggleOverlay,
            syncPauseState,
            syncOverlayState,
            updatePauseButtonUi,
            updateDisplayModeButton,
            updateAudioSourceButton,
            updateOverlayButton,
            restoreVrOverlayState,
            closeVrOverlayForPack,
            toggleVrOverlay,
            syncVrOverlayState,
            setVrAttachMode,
            getVrAttachMode,
            isVrOverlayAvailable,
            resetVrOverlayPosition,
            updateVrOverlayButton,
        };
    }

    const api = {
        DISPLAY_MODES,
        AUDIO_SOURCES,
        VR_ATTACH_MODES,
        normalizeVrAttachMode,
        getNextDisplayMode,
        normalizeAudioSource,
        getNextAudioSource,
        create,
    };
    root.RuntimeControls = api;
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
