(function (root) {
    'use strict';

    function create(options = {}) {
        const document = options.document || root.document;
        const window = options.window || root;
        const fetch = options.fetch || root.fetch.bind(root);
        const t = options.t || ((key) => key);
        const button = options.button;
        const ui = (options.settingsUI || root.SettingsUI).create({ document, window });
        let settings = null;
        let draft = null;
        let panel = null;
        let busy = false;
        let generation = 0;
        let pickers = [];
        let lists = {};
        let view = null;
        let captureError = '';
        let stateRequest = 0;
        let pendingStateRequests = 0;
        let monitorTimer = null;
        let monitorBusy = false;

        const clone = (value) => JSON.parse(JSON.stringify(value));
        const locked = () => options.isLocked && options.isLocked();
        const listenOnly = !!options.listenOnly;
        const vrchatPackEnabled = () => (typeof options.isVrchatPackEnabled === 'function' ? !!options.isVrchatPackEnabled() : false);
        const node = (tag, className, text) => {
            const result = document.createElement(tag);
            result.className = className;
            if (text) result.textContent = text;
            return result;
        };

        async function request(url, init) {
            const response = await fetch(url, init);
            const data = await response.json();
            if (!response.ok || data.status === 'error') throw new Error(data.message || `HTTP ${response.status}`);
            return data;
        }

        function accept(data) {
            captureError = data.capture_error || '';
            settings = data.settings || {
                desktop_enabled: data.source !== 'microphone', microphone_enabled: ['microphone', 'mix'].includes(data.source),
                desktop_mode: 'output', output_device_id: '', microphone_device_id: '', follow_vrchat_mic_mute: false, window: null, remember: false,
            };
            button.classList.toggle('audio-window-waiting', !!(settings.desktop_enabled
                && settings.desktop_mode === 'window' && settings.window
                && captureError === 'Selected audio window is unavailable'));
            if (typeof options.onApplied === 'function') options.onApplied(data.source);
        }

        async function fetchState() {
            const token = ++stateRequest;
            pendingStateRequests += 1;
            try {
                const data = await request('/audio-source', { cache: 'no-store' });
                if (token !== stateRequest || busy) return false;
                accept(data);
                return true;
            } catch (error) {
                (options.console || root.console).error('Failed to fetch audio capture settings:', error);
                return false;
            } finally {
                pendingStateRequests -= 1;
            }
        }

        function startMonitoring() {
            if (monitorTimer !== null) return;
            monitorTimer = window.setInterval(async () => {
                if (monitorBusy || pendingStateRequests || busy || !settings?.desktop_enabled || settings.desktop_mode !== 'window') return;
                monitorBusy = true;
                try {
                    await fetchState();
                } finally {
                    monitorBusy = false;
                }
            }, 1000);
        }

        function closePickers() {
            pickers.forEach((picker) => picker.close());
            pickers = [];
        }

        function hide() {
            if (busy) return false;
            generation += 1;
            closePickers();
            if (panel) panel.remove();
            panel = null;
            view = null;
            draft = null;
            document.removeEventListener('mousedown', outside, true);
            document.removeEventListener('keydown', escape, true);
            window.removeEventListener('resize', position, true);
            button.setAttribute('aria-expanded', 'false');
            button.focus();
            return true;
        }

        function outside(event) {
            if (panel && !panel.contains(event.target) && !button.contains(event.target)
                && !event.target.closest('.custom-select-menu')) hide();
        }

        function escape(event) {
            if (event.key === 'Escape') {
                if (document.querySelector('.custom-select-menu')) closePickers();
                else hide();
            }
        }

        function position() {
            if (!panel) return;
            ui.positionPopoverAtBaseline(panel, (baseline) => {
                const contents = baseline.querySelectorAll('.audio-source-options');
                if (contents[0]) {
                    contents[0].hidden = false;
                    contents[0].querySelectorAll('.field-hint').forEach((hint) => hint.remove());
                }
                if (contents[1]) contents[1].hidden = false;
                const err = baseline.querySelector('.audio-source-error');
                if (err) err.hidden = true;
            }, { verticalRatio: 0.15, minTop: 12 });
        }

        function clearError() {
            const message = panel && panel.querySelector('.audio-source-error');
            if (!message) return;
            message.textContent = '';
            message.hidden = true;
        }

        function error(key) {
            const message = panel.querySelector('.audio-source-error');
            message.textContent = t(key);
            message.hidden = false;
        }

        function registerPicker(select) {
            pickers.push(select);
            return select;
        }

        function unregisterPicker(select) {
            if (!select) return;
            if (typeof select.close === 'function') select.close();
            pickers = pickers.filter((entry) => entry !== select);
        }

        function createDevicePicker(key, data) {
            const entries = [{ value: '', label: data.default?.name
                ? t('microphone_device_default', { name: data.default.name }) : t('microphone_device_default_unknown') },
            ...(data.devices || []).map((item) => ({ value: item.id, label: item.name }))];
            if (draft[key] && !entries.some((entry) => entry.value === draft[key])) {
                entries.push({ value: draft[key], label: t('audio_device_missing') });
            }
            return registerPicker(ui.buildCustomSelect(entries, {
                value: draft[key],
                onChange: (value) => { draft[key] = value; },
                disabled: !data.available,
            }));
        }

        function renderDesktopPicker() {
            if (!view) return;
            unregisterPicker(view.desktopPicker);
            view.desktopPicker = null;
            while (view.desktopModes.nextSibling) {
                view.desktopModes.nextSibling.remove();
            }
            if (draft.desktop_mode === 'output') {
                view.desktopPicker = createDevicePicker('output_device_id', lists.outputs);
                view.desktopContent.appendChild(view.desktopPicker);
                return;
            }
            const entries = [{ value: '', label: t('audio_choose_window') },
                ...lists.windows.windows.map((item, index) => {
                    const executable = String(item.executable || '').split(/[\\/]/).pop();
                    return {
                        value: String(index),
                        label: `[${executable}] ${item.title}`,
                        priority: executable.toLowerCase() === 'vrchat.exe' ? 0 : 1,
                    };
                }).sort((first, second) => first.priority - second.priority
                    || first.label.toLowerCase().localeCompare(second.label.toLowerCase()))];
            const selected = lists.windows.windows.findIndex((item) => item.hwnd === draft.window?.hwnd
                && item.created === draft.window?.created);
            const missingWindow = selected < 0 ? draft.window : null;
            if (missingWindow) {
                const executable = String(missingWindow.executable || '').split(/[\\/]/).pop();
                entries.splice(1, 0, { value: 'missing', label: `[${executable}] ${missingWindow.title}` });
            }
            const value = selected >= 0 ? String(selected) : (missingWindow ? 'missing' : '');
            const windowPicker = registerPicker(ui.buildCustomSelect(entries, {
                value,
                onChange: (nextValue) => {
                    draft.window = nextValue === 'missing' ? missingWindow
                        : (nextValue === '' ? null : lists.windows.windows[Number(nextValue)]);
                    windowPicker.classList.toggle('audio-window-placeholder', nextValue === '' || nextValue === 'missing');
                },
                disabled: !lists.windows.available,
            }));
            windowPicker.classList.toggle('audio-window-placeholder', selected < 0);
            view.desktopPicker = windowPicker;
            view.desktopContent.appendChild(windowPicker);
            if (!lists.windows.available) {
                view.desktopContent.appendChild(node('p', 'field-hint', t('audio_window_unsupported')));
            }
        }

        function renderMicrophonePicker() {
            if (!view) return;
            unregisterPicker(view.micPicker);
            const nextPicker = createDevicePicker('microphone_device_id', lists.microphones);
            if (view.micPicker && view.micPicker.parentNode === view.micContent) {
                view.micContent.replaceChild(nextPicker, view.micPicker);
            } else {
                view.micContent.insertBefore(nextPicker, view.micContent.firstChild);
            }
            view.micPicker = nextPicker;
        }

        function syncVrchatMuteRow() {
            if (!view) return;
            const enabled = vrchatPackEnabled();
            if (!enabled) {
                if (view.followRow) {
                    view.followRow.remove();
                    view.followRow = null;
                    view.followToggle = null;
                }
                return;
            }
            if (!view.followRow) {
                const row = node('label', 'settings-row audio-follow-vrchat-mute-row');
                row.title = t('audio_follow_vrchat_mute_hint');
                const textWrap = node('span', 'settings-row-text');
                const labelText = node('span', 'audio-tooltip-underline', t('audio_follow_vrchat_mute'));
                labelText.id = 'audio-follow_vrchat_mic_mute-label';
                textWrap.appendChild(labelText);
                const followToggle = ui.buildToggleSwitch({
                    value: String(!!draft.follow_vrchat_mic_mute),
                    onChange: (value) => { draft.follow_vrchat_mic_mute = value === 'true'; },
                });
                followToggle.id = 'audio-follow_vrchat_mic_mute';
                followToggle.setAttribute('aria-labelledby', labelText.id);
                row.append(textWrap, followToggle);
                view.micContent.appendChild(row);
                view.followRow = row;
                view.followToggle = followToggle;
            } else if (view.followToggle) {
                view.followToggle.value = String(!!draft.follow_vrchat_mic_mute);
            }
        }

        function syncDesktopModeButtons() {
            if (!view) return;
            for (const option of view.desktopModeButtons) {
                const selected = option.dataset.desktopMode === draft.desktop_mode;
                option.classList.toggle('selected', selected);
                option.setAttribute('aria-pressed', String(selected));
            }
        }

        function syncControlsEnabled(disabled) {
            if (!panel || !view) return;
            panel.querySelectorAll('button, input').forEach((element) => { element.disabled = !!disabled; });
            if (!disabled) {
                if (view.desktopPicker) {
                    view.desktopPicker.disabled = draft.desktop_mode === 'output'
                        ? !lists.outputs.available
                        : !lists.windows.available;
                }
                if (view.micPicker) {
                    view.micPicker.disabled = !lists.microphones.available;
                }
            }
        }

        function section(labelKey, enabledKey) {
            const box = node('section', 'settings-card audio-source-section');
            const row = node('label', 'settings-row');
            const label = node('span', 'settings-row-text', t(labelKey));
            label.id = `audio-${enabledKey}-label`;
            const content = node('div', 'audio-source-options');
            content.hidden = !draft[enabledKey];
            const toggle = ui.buildToggleSwitch({ value: String(draft[enabledKey]), onChange: (value) => {
                draft[enabledKey] = value === 'true';
                content.hidden = !draft[enabledKey];
                clearError();
            } });
            toggle.id = `audio-${enabledKey}`;
            toggle.setAttribute('aria-labelledby', label.id);
            row.append(label, toggle);
            box.append(row, content);
            return { box, toggle, content };
        }

        function render() {
            if (view && panel.contains(view.desktopContent)) {
                if (view.listenMasterToggle && typeof options.isListenActive === 'function') {
                    view.listenMasterToggle.value = String(!!options.isListenActive());
                }
                if (view.desktopToggle) {
                    view.desktopToggle.value = String(draft.desktop_enabled);
                    view.desktopContent.hidden = !draft.desktop_enabled;
                }
                if (view.micToggle && view.micContent) {
                    view.micToggle.value = String(draft.microphone_enabled);
                    view.micContent.hidden = !draft.microphone_enabled;
                }
                view.rememberSwitch.value = String(draft.remember);
                syncDesktopModeButtons();
                renderDesktopPicker();
                if (!listenOnly) {
                    renderMicrophonePicker();
                    syncVrchatMuteRow();
                }
                syncControlsEnabled(busy);
                clearError();
                return;
            }
            closePickers();
            panel.replaceChildren();

            let listenMasterToggle = null;
            if (listenOnly) {
                const header = node('div', 'popover-header-row');
                header.appendChild(node('h2', 'lang-popover-title', t('listen_popover_title')));
                if (typeof options.onToggleListen === 'function') {
                    const active = typeof options.isListenActive === 'function' ? !!options.isListenActive() : true;
                    listenMasterToggle = ui.buildToggleSwitch({
                        value: String(active),
                        onChange: (val) => { void options.onToggleListen(val === 'true'); },
                    });
                    listenMasterToggle.id = 'listenMasterToggle';
                    listenMasterToggle.setAttribute('aria-label', t('listen_popover_title'));
                    header.appendChild(listenMasterToggle);
                }
                panel.appendChild(header);
            } else {
                panel.appendChild(node('h2', 'lang-popover-title', t('audio_capture_title')));
            }

            let desktopSection;
            if (listenOnly) {
                draft.desktop_enabled = true;
                draft.microphone_enabled = false;
                const box = node('section', 'settings-card audio-source-section');
                const content = node('div', 'audio-source-options');
                box.appendChild(content);
                desktopSection = { box, toggle: null, content };
            } else {
                desktopSection = section('audio_desktop_capture', 'desktop_enabled');
            }
            const desktopModes = node('div', 'segmented-control');
            const desktopModeButtons = [];
            for (const [mode, label] of [['output', 'audio_output_mode'], ['window', 'audio_window_mode']]) {
                const option = node('button', 'segmented-option', t(label));
                option.type = 'button';
                option.dataset.desktopMode = mode;
                option.id = `audio-desktop-mode-${mode}`;
                option.classList.toggle('selected', draft.desktop_mode === mode);
                option.setAttribute('aria-pressed', String(draft.desktop_mode === mode));
                option.addEventListener('click', () => {
                    if (draft.desktop_mode === mode) return;
                    draft.desktop_mode = mode;
                    syncDesktopModeButtons();
                    renderDesktopPicker();
                    clearError();
                });
                desktopModeButtons.push(option);
                desktopModes.appendChild(option);
            }
            desktopSection.content.appendChild(desktopModes);
            panel.appendChild(desktopSection.box);

            let micSection = null;
            if (!listenOnly) {
                micSection = section('audio_microphone_capture', 'microphone_enabled');
                panel.appendChild(micSection.box);
            }

            const remember = node('label', 'settings-row popover-remember');
            const rememberText = node('span', 'settings-row-text', t('remember_my_settings'));
            rememberText.id = 'rememberAudioSettingsLabel';
            const rememberSwitch = ui.buildToggleSwitch({ value: String(draft.remember),
                onChange: (value) => { draft.remember = value === 'true'; } });
            rememberSwitch.id = 'rememberAudioSettings';
            rememberSwitch.setAttribute('aria-labelledby', rememberText.id);
            remember.append(rememberText, rememberSwitch);
            panel.appendChild(remember);

            const message = node('p', 'field-hint audio-source-error');
            message.setAttribute('role', 'alert');
            message.hidden = true;
            panel.appendChild(message);

            const actions = node('div', 'lang-popover-actions');
            const refresh = node('button', 'secondary-button', t('audio_refresh_sources'));
            refresh.type = 'button';
            refresh.id = 'refreshAudioSources';
            refresh.addEventListener('click', () => { void refreshLists(); });
            const cancel = node('button', 'secondary-button', t('cancel'));
            cancel.type = 'button';
            cancel.addEventListener('click', hide);
            const apply = node('button', 'primary-button', t('apply'));
            apply.type = 'button';
            apply.id = 'applyAudioSettings';
            apply.addEventListener('click', () => { void applyDraft(); });
            actions.append(refresh, cancel, apply);
            panel.appendChild(actions);

            if (listenOnly && typeof options.onOpenMoreSettings === 'function') {
                const moreRow = node('div', 'popover-more-row');
                const moreBtn = node('button', 'link-button popover-more-button', t('popover_more_settings'));
                moreBtn.type = 'button';
                moreBtn.id = 'listenMoreSettingsButton';
                moreBtn.addEventListener('click', () => {
                    hide();
                    options.onOpenMoreSettings('listen');
                });
                moreRow.appendChild(moreBtn);
                panel.appendChild(moreRow);
            }

            view = {
                listenMasterToggle,
                desktopToggle: desktopSection.toggle,
                desktopContent: desktopSection.content,
                desktopModes,
                desktopModeButtons,
                desktopPicker: null,
                micToggle: micSection ? micSection.toggle : null,
                micContent: micSection ? micSection.content : null,
                micPicker: null,
                followRow: null,
                followToggle: null,
                rememberSwitch,
            };
            renderDesktopPicker();
            if (!listenOnly) {
                renderMicrophonePicker();
                syncVrchatMuteRow();
            }
        }

        async function refreshLists() {
            const token = ++generation;
            const empty = { available: false, devices: [], windows: [] };
            const results = await Promise.allSettled(['/output-devices', '/microphones', '/audio-windows'].map((url) => request(url)));
            if (!panel || token !== generation) return;
            [lists.outputs, lists.microphones, lists.windows] = results.map((result) => result.status === 'fulfilled' ? result.value : { ...empty });
            lists.windows.windows ||= [];
            render();
            if (results.some((result) => result.status === 'rejected')) error('audio_sources_load_failed');
            else if (captureError || (draft.desktop_enabled && draft.desktop_mode === 'window'
                && !lists.windows.windows.some((item) => item.hwnd === draft.window?.hwnd && item.created === draft.window?.created))) {
                error('audio_window_missing');
            }
        }

        async function show() {
            if (locked() || busy) return false;
            if (panel) return hide();
            document.querySelectorAll('.custom-tooltip.visible').forEach((el) => el.classList.remove('visible'));
            const token = ++generation;
            if (!await fetchState() || token !== generation || locked()) return false;
            draft = clone(settings);
            panel = node('div', 'lang-popover audio-source-popover');
            panel.setAttribute('role', 'dialog');
            panel.setAttribute('aria-label', t('audio_capture_title'));
            lists = { outputs: {}, microphones: {}, windows: { available: false, windows: [] } };
            document.body.appendChild(panel);
            render();
            position();
            button.setAttribute('aria-expanded', 'true');
            document.addEventListener('mousedown', outside, true);
            document.addEventListener('keydown', escape, true);
            window.addEventListener('resize', position, true);
            panel.querySelector('button').focus();
            await refreshLists();
            return true;
        }

        async function applyDraft() {
            if (busy || !draft || locked()) return false;
            if (!draft.desktop_enabled && !draft.microphone_enabled) {
                error('audio_source_required');
                return false;
            }
            if (draft.desktop_enabled && draft.desktop_mode === 'window' && !draft.window) {
                error('audio_window_required');
                return false;
            }
            busy = true;
            stateRequest += 1;
            syncControlsEnabled(true);
            try {
                accept(await request('/audio-source', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ settings: draft }),
                }));
                busy = false;
                hide();
                return true;
            } catch (failure) {
                busy = false;
                render();
                error(failure.message === 'Selected audio window is unavailable' ? 'audio_window_missing' : 'audio_apply_failed');
                return false;
            } finally {
                busy = false;
            }
        }

        function refreshView() {
            if (!panel) return;
            render();
            position();
        }

        return { show, hide, fetchState, startMonitoring, applyDraft, refreshView, getDraft: () => draft, isOpen: () => !!panel };
    }

    root.AudioSourceUI = { create };
    if (typeof module !== 'undefined') module.exports = { create };
})(typeof window !== 'undefined' ? window : globalThis);
