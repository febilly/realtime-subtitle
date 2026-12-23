(function (root) {
    'use strict';

    const DEFAULT_PROVIDER_KEY_URLS = Object.freeze({
        soniox: 'https://console.soniox.com/api-keys',
        gemini: 'https://aistudio.google.com/apikey',
    });

    function create(options = {}) {
        const policy = options.policy || root.SettingsPolicy;
        const billing = options.billing || (root.Hosted && root.Hosted.Billing);
        if (!policy) throw new TypeError('SettingsPanel.create requires SettingsPolicy');
        if (!billing) throw new TypeError('SettingsPanel.create requires Hosted.Billing');
        const documentRef = options.document || root.document;
        const fetchRef = typeof options.fetch === 'function'
            ? options.fetch
            : (typeof root.fetch === 'function' ? root.fetch.bind(root) : null);
        const t = typeof options.t === 'function' ? options.t : (key) => key;
        const buildCustomSelect = options.buildCustomSelect;
        if (typeof buildCustomSelect !== 'function') {
            throw new TypeError('SettingsPanel.create requires buildCustomSelect');
        }
        const loadProviderSettings = options.loadProviderSettings || (() => ({}));
        const saveProviderSettings = options.saveProviderSettings || (() => {});
        const freePoolsSummary = typeof options.freePoolsSummary === 'function'
            ? options.freePoolsSummary
            : () => '';
        const getState = typeof options.getState === 'function' ? options.getState : () => ({});
        const providerKeyUrls = options.providerKeyUrls || DEFAULT_PROVIDER_KEY_URLS;
        const actions = options.actions || {};
        const showConfirm = typeof options.showConfirm === 'function'
            ? options.showConfirm
            : () => Promise.resolve(false);
        const elements = options.elements || {};
        const listeners = [];
        let initialized = false;
        let forcedOpen = false;
        let saving = false;
        let initialSnapshot = null;
        let relayPricing = null;
        let sonioxRegionPicker = null;
        let providerModelPicker = null;
        // Provider whose models providerModelPicker currently lists.
        let providerModelPickerProvider = null;
        const localPickers = {
            backend: null,
            asrDevice: null,
            encoderDevice: null,
            translationDevice: null,
        };
        const mirroredSelectHosts = new WeakSet();
        let lastLocalDevices = [];
        let lastLocalModels = {};
        let selectedAsrModel = '';
        let selectedTranslationModel = '';
        let localStatusLoaded = false;
        let localDraftDirty = false;
        let lastLocalConfig = {};
        // Provider the panel showed before the current radio change; a
        // declined local-model download switches the radio back to it.
        let lastProvider = null;
        let providerChangeSeq = 0;
        let lastLocalBackend = 'local';
        let localBackendChangeSeq = 0;
        let lastRemoteStatus = null;

        function state() {
            const value = getState();
            return value && typeof value === 'object' ? value : {};
        }

        function call(name, ...args) {
            return typeof actions[name] === 'function' ? actions[name](...args) : undefined;
        }

        function setText(id, key) {
            const element = documentRef && documentRef.getElementById(id);
            if (element) element.textContent = t(key);
        }

        function updateButtonVisibility() {
            const current = state();
            if (elements.settingsButton) {
                elements.settingsButton.style.display = current.lockManualControls ? 'none' : '';
            }
            if (elements.overlayButton && current.lockManualControls) {
                elements.overlayButton.style.display = 'none';
            }
        }

        function setSaving(nextSaving) {
            saving = !!nextSaving;
            if (!elements.saveButton) return;
            elements.saveButton.disabled = saving;
            elements.saveButton.textContent = t(saving ? 'saving' : 'save');
        }

        function setError(message) {
            if (elements.errorElement) {
                elements.errorElement.textContent = message || '';
            }
        }

        function getDesiredProvider() {
            if (state().offlineMode) return 'local';
            const settings = loadProviderSettings();
            return settings.providerOverride || state().translationProvider || 'soniox';
        }

        function setProvider(provider) {
            if (!elements.form) return;
            elements.form.querySelectorAll('input[name="provider"]').forEach((radio) => {
                radio.checked = radio.value === provider;
            });
            updateProviderAvailability();
        }

        function updateProviderAvailability() {
            const offline = !!state().offlineMode;
            if (elements.form) elements.form.querySelectorAll('input[name="provider"]').forEach((radio) => {
                radio.disabled = offline;
            });
            const fieldset = documentRef && documentRef.getElementById('providerFieldset');
            if (fieldset) fieldset.title = offline ? t('offline_api_locked_hint') : '';
        }

        function getSelectedProvider() {
            if (elements.form) {
                const checked = elements.form.querySelector('input[name="provider"]:checked');
                if (checked) return checked.value;
            }
            return getDesiredProvider();
        }

        function getProviderDisplayName(provider) {
            if (provider === 'gemini') return t('provider_gemini');
            if (provider === 'local') return t('speak_asr_self_hosted');
            return t('provider_soniox');
        }

        function formatRate(value) {
            return billing.formatRate(value);
        }

        function getProviderDescription(provider) {
            if (provider === 'local') return t('speak_engine_self_hosted_desc');
            if (getMode() === 'relay') {
                const info = relayPricing && relayPricing[provider];
                if (!info) return t('provider_relay_desc_loading');
                const summary = freePoolsSummary(info.free_pools);
                if (summary) return `${t('provider_relay_desc_free')} (${summary})`;
                const pricePerSecond = Number(info.price_per_second) || 0;
                return t('provider_relay_desc', {
                    price: formatRate(pricePerSecond),
                    minutePrice: formatRate(pricePerSecond * 60),
                });
            }
            return t(`provider_${provider}_desc`);
        }

        async function fetchRelayPricing() {
            if (!state().relayAvailable) return false;
            try {
                const response = await fetchRef('/account/pricing');
                if (!response.ok) return false;
                const data = await response.json();
                relayPricing = (data && data.pricing) || {};
                if (elements.panel && !elements.panel.hidden) {
                    updateApiKeyField(getSelectedProvider());
                }
                return true;
            } catch (error) {
                return false;
            }
        }

        function getDesiredSonioxRegion() {
            const current = state();
            const settings = loadProviderSettings();
            return policy.normalizeSonioxRegion(
                settings.sonioxRegion || current.backendSonioxRegion || 'us',
            );
        }

        function getSelectedSonioxRegion() {
            if (state().backendSonioxCustomUrl) return null;
            if (sonioxRegionPicker && sonioxRegionPicker.value) {
                return policy.normalizeSonioxRegion(sonioxRegionPicker.value);
            }
            return getDesiredSonioxRegion();
        }

        function renderSonioxRegionPicker(selectedRegion) {
            if (!elements.sonioxRegionPickerHost) return;
            elements.sonioxRegionPickerHost.innerHTML = '';
            if (state().backendSonioxCustomUrl) {
                sonioxRegionPicker = buildCustomSelect([
                    { value: 'custom', label: t('soniox_region_custom') },
                ], { value: 'custom', disabled: true });
                elements.sonioxRegionPickerHost.appendChild(sonioxRegionPicker);
                return;
            }
            const value = policy.normalizeSonioxRegion(selectedRegion);
            const selectOptions = policy.SONIOX_REGIONS.map((region) => ({
                value: region,
                label: t(`soniox_region_${region}`),
            }));
            sonioxRegionPicker = buildCustomSelect(selectOptions, { value });
            elements.sonioxRegionPickerHost.appendChild(sonioxRegionPicker);
        }

        function updateSonioxRegion(provider) {
            const relay = getMode() === 'relay';
            if (elements.sonioxRegionSection) {
                elements.sonioxRegionSection.hidden = relay || provider !== 'soniox';
            }
            if (!relay && provider === 'soniox') {
                renderSonioxRegionPicker(getDesiredSonioxRegion());
            }
        }

        function getDesiredProviderModel(provider) {
            const providerModels = state().providerModels;
            const defaultModel = typeof policy.defaultProviderModel === 'function'
                ? policy.defaultProviderModel(providerModels, provider)
                : policy.latestProviderModel(providerModels, provider);
            return policy.savedProviderModel(loadProviderSettings(), provider, providerModels)
                || defaultModel
                || policy.backendProviderModel(providerModels, provider);
        }

        function getSelectedProviderModel(provider) {
            if (!policy.MODEL_PROVIDERS.includes(provider)) return null;
            if (providerModelPicker && providerModelPickerProvider === provider && providerModelPicker.value) {
                return providerModelPicker.value;
            }
            return getDesiredProviderModel(provider);
        }

        function renderProviderModelPicker(provider, selectedModel) {
            if (!elements.providerModelPickerHost) return;
            if (providerModelPicker && typeof providerModelPicker.close === 'function') {
                providerModelPicker.close();
            }
            elements.providerModelPickerHost.innerHTML = '';
            providerModelPicker = null;
            providerModelPickerProvider = null;
            const options = policy.providerModelOptions(state().providerModels, provider);
            if (!options.length) return;
            const lang = (root.I18N && root.I18N.lang) || 'en';
            const selectOptions = options.map((option) => ({
                value: option.id,
                label: typeof policy.formatProviderModelLabel === 'function'
                    ? policy.formatProviderModelLabel(option, { t, lang })
                    : (option.latest
                        ? t('provider_model_latest', { model: option.label || option.id })
                        : (option.label || option.id)),
            }));
            const value = options.some((option) => option.id === selectedModel)
                ? selectedModel
                : options[0].id;
            providerModelPicker = buildCustomSelect(selectOptions, { value });
            providerModelPickerProvider = provider;
            elements.providerModelPickerHost.appendChild(providerModelPicker);
        }

        function updateProviderModel(provider) {
            const options = policy.MODEL_PROVIDERS.includes(provider)
                ? policy.providerModelOptions(state().providerModels, provider)
                : [];
            if (elements.providerModelSection) {
                elements.providerModelSection.hidden = options.length < 2;
            }
            if (options.length) {
                renderProviderModelPicker(provider, getDesiredProviderModel(provider));
            }
        }

        function updateApiKeyField(provider) {
            const settings = loadProviderSettings();
            const current = state();
            const override = settings.keys && settings.keys[provider];
            const providerName = getProviderDisplayName(provider);
            if (elements.apiKeyLabel) {
                elements.apiKeyLabel.textContent = `${providerName} ${t('api_key')}`;
            }
            if (elements.apiKeyInput) {
                elements.apiKeyInput.value = override || '';
                if (override) {
                    elements.apiKeyInput.placeholder = '';
                } else if (current.envKeyPresent && current.envKeyPresent[provider]) {
                    elements.apiKeyInput.placeholder = t('api_key_placeholder_env_configured', {
                        provider: providerName,
                    });
                } else {
                    elements.apiKeyInput.placeholder = t('api_key_placeholder_env_missing', {
                        provider: providerName,
                    });
                }
            }
            if (elements.apiKeySourceHint) elements.apiKeySourceHint.textContent = '';
            if (elements.providerDescription) {
                elements.providerDescription.textContent = getProviderDescription(provider);
            }
            if (elements.apiKeyGetLink) {
                const url = providerKeyUrls[provider];
                const parent = elements.apiKeyGetLink.parentElement;
                if (url) {
                    elements.apiKeyGetLink.textContent = t('api_key_get_link', { provider: providerName });
                    elements.apiKeyGetLink.href = url;
                    if (parent) parent.hidden = false;
                } else {
                    elements.apiKeyGetLink.textContent = '';
                    elements.apiKeyGetLink.removeAttribute('href');
                    if (parent) parent.hidden = true;
                }
            }
        }

        function localDeviceOptions(devices) {
            const options = [
                { value: 'auto', label: t('local_device_auto') },
                { value: 'cpu', label: 'CPU' },
            ];
            for (const device of Array.isArray(devices) ? devices : []) {
                const index = Number(device && device.index);
                if (!Number.isInteger(index) || index < 0) continue;
                const name = String(device.description || device.name || `GPU ${index}`);
                options.push({ value: `vulkan:${index}`, label: `GPU ${index} · ${name}` });
            }
            return options;
        }

        function isNativeSelect(element) {
            return !!(element && String(element.tagName || '').toUpperCase() === 'SELECT');
        }

        function ensureMirroredPickerHost(host, pickerKey) {
            if (!host || isNativeSelect(host) || mirroredSelectHosts.has(host)) return;
            mirroredSelectHosts.add(host);
            Object.defineProperty(host, 'value', {
                configurable: true,
                get: () => {
                    const picker = localPickers[pickerKey];
                    return picker && typeof picker.value === 'string' ? picker.value : '';
                },
                set: (next) => {
                    const picker = localPickers[pickerKey];
                    if (picker) picker.value = next;
                },
            });
            Object.defineProperty(host, 'disabled', {
                configurable: true,
                get: () => {
                    const picker = localPickers[pickerKey];
                    return !!(picker && picker.disabled);
                },
                set: (next) => {
                    const picker = localPickers[pickerKey];
                    if (picker) picker.disabled = !!next;
                },
            });
        }

        function populateLocalSelect(host, pickerKey, options, value, { disabled = false, onChange = null } = {}) {
            if (!host) {
                localPickers[pickerKey] = null;
                return null;
            }
            const fallback = (options[0] && options[0].value) || 'auto';
            const selected = options.some((option) => option.value === value) ? value : fallback;
            if (isNativeSelect(host)) {
                host.innerHTML = '';
                for (const option of options) {
                    const element = documentRef.createElement('option');
                    element.value = option.value;
                    element.textContent = option.label;
                    host.appendChild(element);
                }
                host.value = selected;
                host.disabled = !!disabled;
                return host;
            }
            if (localPickers[pickerKey] && typeof localPickers[pickerKey].close === 'function') {
                localPickers[pickerKey].close();
            }
            host.innerHTML = '';
            const picker = buildCustomSelect(options, {
                value: selected,
                disabled: !!disabled,
                onChange,
            });
            localPickers[pickerKey] = picker;
            host.appendChild(picker);
            ensureMirroredPickerHost(host, pickerKey);
            return picker;
        }

        function localBackendOptions() {
            return [
                { value: 'local', label: t('local_inference_local') },
                { value: 'remote', label: t('local_inference_remote') },
            ];
        }

        function localEncoderDeviceOptions() {
            return [
                { value: 'auto', label: t('local_encoder_device_auto') },
                { value: 'gpu', label: 'GPU' },
                { value: 'cpu', label: 'CPU' },
            ];
        }

        function renderLocalBackendPicker(value) {
            const backend = normalizeLocalBackend(value);
            return populateLocalSelect(
                elements.localInferenceBackend,
                'backend',
                localBackendOptions(),
                backend,
                {
                    disabled: !!state().offlineMode,
                    onChange: (next) => {
                        void handleLocalBackendChange(next);
                    },
                },
            );
        }

        function renderLocalDevicePickers(devices, { asrDevice, encoderDevice, translationDevice } = {}) {
            if (Array.isArray(devices)) lastLocalDevices = devices;
            const deviceOptions = localDeviceOptions(lastLocalDevices);
            const markDirty = () => {
                localDraftDirty = true;
                call('onLocalDraftChange');
            };
            populateLocalSelect(elements.localAsrDevice, 'asrDevice', deviceOptions, asrDevice || 'auto', {
                onChange: markDirty,
            });
            populateLocalSelect(
                elements.localEncoderDevice,
                'encoderDevice',
                localEncoderDeviceOptions(),
                encoderDevice || 'auto',
                { onChange: markDirty },
            );
            populateLocalSelect(
                elements.localTranslationDevice,
                'translationDevice',
                deviceOptions,
                translationDevice || 'auto',
                { onChange: markDirty },
            );
        }

        function closeOpenPickers() {
            if (sonioxRegionPicker && typeof sonioxRegionPicker.close === 'function') {
                sonioxRegionPicker.close();
            }
            if (providerModelPicker && typeof providerModelPicker.close === 'function') {
                providerModelPicker.close();
            }
            for (const picker of Object.values(localPickers)) {
                if (picker && typeof picker.close === 'function') picker.close();
            }
        }

        function renderModelState(element, ready) {
            if (!element) return;
            element.textContent = t(ready ? 'local_model_ready' : 'local_model_missing');
            element.classList.toggle('ready', !!ready);
            element.classList.toggle('missing', !ready);
        }

        function normalizeLocalBackend(value) {
            return String(value || '').toLowerCase() === 'remote' ? 'remote' : 'local';
        }

        function getLocalBackend() {
            if (state().offlineMode) return 'local';
            return normalizeLocalBackend(
                elements.localInferenceBackend && elements.localInferenceBackend.value,
            );
        }

        function updateLocalBackendVisibility(backend = getLocalBackend()) {
            const remote = normalizeLocalBackend(backend) === 'remote';
            if (elements.localNativeControls) elements.localNativeControls.hidden = remote;
            if (elements.localRemoteControls) elements.localRemoteControls.hidden = !remote;
        }

        function renderRemoteStatus(remoteStatus) {
            const status = remoteStatus && typeof remoteStatus === 'object' ? remoteStatus : null;
            lastRemoteStatus = status;
            const element = elements.localRemoteStatus;
            if (element) {
                const ready = !!(status && status.ready);
                const detail = status && (status.error || status.health);
                element.textContent = ready
                    ? t('local_remote_ready')
                    : (detail ? String(detail) : t('local_remote_not_tested'));
                element.classList.toggle('ready', ready);
                element.classList.toggle('missing', !!status && !ready);
            }
            call('onRemoteStatusChange', lastRemoteStatus);
        }

        // [config key, slider, value label, default mark]
        function localTimingSliders() {
            return [
                ['vad_silence_duration', elements.localVadSilenceDuration,
                    elements.localVadSilenceValue, elements.localVadSilenceDefaultMark],
                ['incremental_max_update_interval', elements.localMaxUpdateInterval,
                    elements.localMaxUpdateIntervalValue, elements.localMaxUpdateIntervalDefaultMark],
            ];
        }

        function formatSeconds(value) {
            return t('local_seconds_value', { value: Number(value).toFixed(1) });
        }

        function renderTimingSlider(slider, output, mark) {
            if (!slider) return;
            if (output) output.textContent = formatSeconds(slider.value);
            const min = Number(slider.min);
            const span = Number(slider.max) - min;
            const fill = span > 0 ? ((Number(slider.value) - min) / span) * 100 : 0;
            if (slider.parentElement) slider.parentElement.style.setProperty('--fill', `${fill}%`);
            if (mark) {
                mark.classList.toggle('is-current', Number(slider.value) === Number(slider.dataset.default));
            }
        }

        function applyLocalTimingConfig(config = {}) {
            for (const [key, slider, output, mark] of localTimingSliders()) {
                if (!slider) continue;
                const value = Number(config[key]);
                slider.value = String(Number.isFinite(value) ? value : slider.dataset.default);
                renderTimingSlider(slider, output, mark);
            }
        }

        function getSelectedAsrModelId(config = lastLocalConfig) {
            if (localDraftDirty && selectedAsrModel) return selectedAsrModel;
            if (config && config.asr_model) return config.asr_model;
            if (selectedAsrModel) return selectedAsrModel;
            if (lastLocalModels.asr_selected && lastLocalModels.asr_selected.engine) {
                return lastLocalModels.asr_selected.engine;
            }
            return lastLocalModels.default_asr_model || 'qwen3-asr';
        }

        function getSelectedTranslationModelId(config = lastLocalConfig) {
            if (localDraftDirty && selectedTranslationModel) return selectedTranslationModel;
            if (config && config.translation_model) return config.translation_model;
            if (selectedTranslationModel) return selectedTranslationModel;
            if (lastLocalModels.translation_selected && lastLocalModels.translation_selected.engine) {
                return lastLocalModels.translation_selected.engine;
            }
            return lastLocalModels.default_translation_model || 'hymt3-1.8b';
        }

        function setSelectedModels({ asr_model, translation_model } = {}) {
            if (!asr_model && !translation_model) return;
            localDraftDirty = true;
            if (asr_model) selectedAsrModel = asr_model;
            if (translation_model) selectedTranslationModel = translation_model;
            updateLocalModelsSummary();
        }

        function getSelectedModelReadiness() {
            const models = lastLocalModels || {};
            const asrMap = models.asr || {};
            const activeAsrId = getSelectedAsrModelId();
            const asr = asrMap[activeAsrId] || models.asr_selected || asrMap['qwen3-asr'];
            const translationMap = models.translation || {};
            const activeMtId = getSelectedTranslationModelId();
            const translation = translationMap[activeMtId]
                || models.translation_selected
                || translationMap['hymt3-1.8b']
                || translationMap.hymt2;
            return {
                asrReady: asr ? !!asr.ready : undefined,
                mtReady: translation ? !!translation.ready : undefined,
            };
        }

        function updateLocalModelsSummary() {
            const models = lastLocalModels || {};
            const asrMap = models.asr || {};
            const activeAsrId = getSelectedAsrModelId();
            const asr = asrMap[activeAsrId]
                || models.asr_selected
                || asrMap['qwen3-asr']
                || {};
            if (elements.localAsrName) {
                elements.localAsrName.textContent = asr.display_name || (activeAsrId === 'qwen3-asr' ? 'Qwen3-ASR 1.7B' : activeAsrId);
            }
            renderModelState(elements.localAsrStatus, !!asr.ready);

            const translationMap = models.translation || {};
            const activeId = getSelectedTranslationModelId();
            const translation = translationMap[activeId]
                || models.translation_selected
                || translationMap['hymt3-1.8b']
                || translationMap.hymt2
                || {};
            if (elements.localTranslationName) {
                elements.localTranslationName.textContent = translation.display_name || activeId;
            }
            renderModelState(elements.localTranslationStatus, !!translation.ready);
        }

        function applyLocalInferenceConfig(config = {}) {
            applyLocalTimingConfig(config);
            const backend = normalizeLocalBackend(config.backend);
            lastLocalBackend = backend;
            renderLocalBackendPicker(backend);
            if (config.asr_model) {
                selectedAsrModel = config.asr_model;
            }
            if (config.translation_model) {
                selectedTranslationModel = config.translation_model;
            }
            updateLocalModelsSummary();
            renderLocalDevicePickers(lastLocalDevices, {
                asrDevice: config.asr_device,
                encoderDevice: config.encoder_device,
                translationDevice: config.translation_device,
            });
            if (elements.localRemoteServerUrl) {
                elements.localRemoteServerUrl.value = config.server_url || 'ws://127.0.0.1:18775';
            }
            if (elements.localRemoteTimeoutSeconds) {
                const timeout = Number(config.remote_timeout_seconds);
                elements.localRemoteTimeoutSeconds.value = Number.isFinite(timeout) && timeout > 0
                    ? String(Math.floor(timeout))
                    : '';
            }
            updateLocalBackendVisibility(backend);
        }

        async function refreshLocalInferenceStatus({ refreshDevices = false } = {}) {
            if (!fetchRef) return false;
            try {
                const suffix = refreshDevices ? '?refresh_devices=1' : '';
                const response = await fetchRef(`/local-inference/status${suffix}`);
                const data = await response.json();
                if (!response.ok) throw new Error(data.message || 'status failed');
                const models = data.models || {};
                lastLocalModels = models;
                lastLocalConfig = data.config || {};
                if (!localDraftDirty) {
                    if (lastLocalConfig.asr_model) {
                        selectedAsrModel = lastLocalConfig.asr_model;
                    }
                    if (lastLocalConfig.translation_model) {
                        selectedTranslationModel = lastLocalConfig.translation_model;
                    }
                }
                const savedLocal = loadProviderSettings().localConfig || {};
                const localConfig = {
                    ...savedLocal,
                    ...lastLocalConfig,
                    backend: savedLocal.backend || lastLocalConfig.backend,
                    asr_device: savedLocal.asr_device || lastLocalConfig.asr_device,
                    encoder_device: savedLocal.encoder_device || lastLocalConfig.encoder_device,
                    translation_device: savedLocal.translation_device || lastLocalConfig.translation_device,
                };
                if (!localDraftDirty) {
                    applyLocalInferenceConfig(localConfig);
                    renderRemoteStatus(data.remote_status);
                } else {
                    updateLocalModelsSummary();
                    if (data.remote_status) renderRemoteStatus(data.remote_status);
                }
                renderLocalDevicePickers(data.devices, localDraftDirty ? {
                    asrDevice: elements.localAsrDevice && elements.localAsrDevice.value,
                    encoderDevice: elements.localEncoderDevice && elements.localEncoderDevice.value,
                    translationDevice: elements.localTranslationDevice && elements.localTranslationDevice.value,
                } : {
                    asrDevice: localConfig.asr_device,
                    encoderDevice: localConfig.encoder_device,
                    translationDevice: localConfig.translation_device,
                });
                if (!localDraftDirty && initialSnapshot && initialSnapshot.provider === 'local'
                    && getSelectedProvider() === 'local') {
                    initialSnapshot.localConfig = snapshotFormState().localConfig;
                }
                localStatusLoaded = true;
                return true;
            } catch (error) {
                if (elements.localAsrStatus) {
                    elements.localAsrStatus.textContent = String(error);
                    elements.localAsrStatus.classList.add('missing');
                }
                return false;
            }
        }

        async function probeRemoteInference() {
            if (!fetchRef) return false;
            const button = elements.localRemoteProbeButton;
            const serverUrl = elements.localRemoteServerUrl
                ? elements.localRemoteServerUrl.value.trim() : 'ws://127.0.0.1:18775';
            if (button) button.disabled = true;
            try {
                const response = await fetchRef('/local-inference/probe', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        server_url: serverUrl,
                    }),
                });
                const data = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(data.message || 'probe failed');
                if (!elements.localRemoteServerUrl || elements.localRemoteServerUrl.value.trim() === serverUrl) {
                    renderRemoteStatus(data.remote_status);
                }
                return !!(data.remote_status && data.remote_status.ready);
            } catch (error) {
                if (!elements.localRemoteServerUrl || elements.localRemoteServerUrl.value.trim() === serverUrl) {
                    renderRemoteStatus({ ready: false, error: String(error) });
                }
                return false;
            } finally {
                if (button) button.disabled = false;
            }
        }

        function setMode(mode) {
            if (!elements.form) return;
            elements.form.querySelectorAll('input[name="connmode"]').forEach((radio) => {
                radio.checked = radio.value === mode;
            });
        }

        function getMode() {
            const current = state();
            if (!current.relayAvailable) return 'direct';
            if (elements.form) {
                const checked = elements.form.querySelector('input[name="connmode"]:checked');
                if (checked) return checked.value;
            }
            return current.connectionMode === 'relay' ? 'relay' : 'direct';
        }

        function getDraft() {
            const provider = getSelectedProvider();
            const draft = {
                provider,
                region: getSelectedSonioxRegion(),
                model: getSelectedProviderModel(provider),
                modelIsLatest: false,
                mode: getMode(),
                apiKey: elements.apiKeyInput ? elements.apiKeyInput.value : '',
            };
            if (draft.model) {
                const defaultModel = typeof policy.defaultProviderModel === 'function'
                    ? policy.defaultProviderModel(state().providerModels, provider)
                    : policy.latestProviderModel(state().providerModels, provider);
                draft.modelIsLatest = draft.model === defaultModel;
            }
            if (provider === 'local') {
                const backend = getLocalBackend();
                draft.localConfig = {
                    backend,
                    asr_device: elements.localAsrDevice ? elements.localAsrDevice.value : 'auto',
                    encoder_device: elements.localEncoderDevice ? elements.localEncoderDevice.value : 'auto',
                    translation_device: elements.localTranslationDevice
                        ? elements.localTranslationDevice.value
                        : 'auto',
                };
                if (selectedAsrModel) {
                    draft.localConfig.asr_model = selectedAsrModel;
                }
                if (selectedTranslationModel) {
                    draft.localConfig.translation_model = selectedTranslationModel;
                }
                for (const [key, slider] of localTimingSliders()) {
                    const value = Number(slider && slider.value);
                    if (slider && Number.isFinite(value)) draft.localConfig[key] = value;
                }
                {
                    draft.localConfig.server_url = elements.localRemoteServerUrl
                        ? elements.localRemoteServerUrl.value.trim()
                        : 'ws://127.0.0.1:18775';
                    const timeout = Number(elements.localRemoteTimeoutSeconds
                        && elements.localRemoteTimeoutSeconds.value);
                    if (Number.isFinite(timeout) && timeout > 0) {
                        draft.localConfig.remote_timeout_seconds = Math.floor(timeout);
                    }
                }
            }
            return draft;
        }

        function applyModeVisibility(mode) {
            const current = state();
            if (elements.localInferenceBackend) elements.localInferenceBackend.disabled = !!current.offlineMode;
            const local = getSelectedProvider() === 'local';
            // Local recognition runs in both modes; hosted mode adds the hosted
            // LLM and the account, so the switch stays visible for it too.
            if (elements.modeSection) elements.modeSection.hidden = !current.relayAvailable || !!current.offlineMode;
            const relay = mode === 'relay';
            if (elements.accountSection) elements.accountSection.hidden = !relay;
            if (elements.apiKeySection) elements.apiKeySection.hidden = relay || local;
            if (elements.localInferenceSection) elements.localInferenceSection.hidden = !local;
            if (local) updateLocalBackendVisibility();
            if (elements.modeDescription) {
                elements.modeDescription.textContent = t(
                    relay ? 'conn_mode_relay_desc' : 'conn_mode_direct_desc'
                );
            }
            if (local && !localStatusLoaded) void refreshLocalInferenceStatus();
        }

        function snapshotFormState() {
            const draft = getDraft();
            const snapshot = {
                provider: draft.provider,
                mode: draft.mode,
                region: draft.mode === 'direct' && draft.provider === 'soniox' ? draft.region : null,
                model: draft.model || null,
                apiKey: draft.mode === 'direct' && draft.provider !== 'local'
                    ? String(draft.apiKey || '').trim()
                    : '',
                localConfig: null,
            };
            if (draft.provider === 'local' && draft.localConfig) {
                snapshot.localConfig = {
                    backend: draft.localConfig.backend || 'local',
                    asr_device: draft.localConfig.asr_device || 'auto',
                    asr_model: draft.localConfig.asr_model || null,
                    encoder_device: draft.localConfig.encoder_device || 'auto',
                    translation_device: draft.localConfig.translation_device || 'auto',
                    translation_model: draft.localConfig.translation_model || null,
                    vad_silence_duration: draft.localConfig.vad_silence_duration ?? null,
                    incremental_max_update_interval: draft.localConfig.incremental_max_update_interval ?? null,
                    server_url: draft.localConfig.server_url || '',
                    remote_timeout_seconds: draft.localConfig.remote_timeout_seconds ?? null,
                };
            }
            return snapshot;
        }

        function localConfigEquals(a, b) {
            if (!a && !b) return true;
            if (!a || !b) return false;
            return a.backend === b.backend
                && a.asr_device === b.asr_device
                && (a.asr_model || null) === (b.asr_model || null)
                && a.encoder_device === b.encoder_device
                && a.translation_device === b.translation_device
                && (a.translation_model || null) === (b.translation_model || null)
                && a.vad_silence_duration === b.vad_silence_duration
                && a.incremental_max_update_interval === b.incremental_max_update_interval
                && a.server_url === b.server_url
                && a.remote_timeout_seconds === b.remote_timeout_seconds;
        }

        function isOpen() {
            return !!(elements.panel && !elements.panel.hidden);
        }

        function isForcedOpen() {
            return forcedOpen;
        }

        function isSaving() {
            return saving;
        }

        function hasUnsavedChanges() {
            if (!isOpen() || !initialSnapshot) return false;
            const current = snapshotFormState();
            if (
                current.provider !== initialSnapshot.provider
                || current.mode !== initialSnapshot.mode
                || current.region !== initialSnapshot.region
                || current.model !== initialSnapshot.model
                || current.apiKey !== initialSnapshot.apiKey
                || !localConfigEquals(current.localConfig, initialSnapshot.localConfig)
            ) {
                return true;
            }
            return !!call('hasUnsavedChanges');
        }

        function populate() {
            const current = state();
            localDraftDirty = false;
            applyLocalInferenceConfig({ ...lastLocalConfig, ...(loadProviderSettings().localConfig || {}) });
            const provider = getDesiredProvider();
            setProvider(provider);
            lastProvider = provider;
            const mode = current.relayAvailable && current.connectionMode === 'relay'
                ? 'relay'
                : 'direct';
            setMode(mode);
            updateApiKeyField(provider);
            updateSonioxRegion(provider);
            updateProviderModel(provider);
            applyModeVisibility(mode);
            call('renderOutputDevicePicker');
            call('renderMicrophoneDevicePicker');
            call('renderRuntimeSettingsPickers');
            call('renderBundledCjkFontPicker');
            call('resetExternalDrafts');
            call('updateAccountSection');
            if (elements.errorElement) {
                elements.errorElement.textContent = current.setupRequired
                    ? t('setup_required_hint')
                    : '';
            }
            initialSnapshot = snapshotFormState();
        }

        function applyI18n() {
            setText('settingsTitle', 'settings');
            setText('modeLabel', 'conn_mode');
            setText('modeRelayLabel', 'conn_mode_relay');
            setText('modeDirectLabel', 'conn_mode_direct');
            setText('serviceGroupLabel', 'settings_group_service');
            setText('audioGroupLabel', 'settings_group_audio');
            setText('accountLabel', 'account');
            setText('redeemLabel', 'account_redeem_label');
            setText('redeemButton', 'account_redeem');
            if (elements.redeemPasteButton) {
                const pasteLabel = t('login_paste');
                elements.redeemPasteButton.setAttribute('aria-label', pasteLabel);
                elements.redeemPasteButton.setAttribute('title', pasteLabel);
            }
            setText('purchaseCreditsLink', 'account_purchase_credits');
            setText('copyInviteButton', 'account_invite_copy');
            setText('openUserWebButton', 'account_open_web');
            setText('reLoginButton', 'account_relogin');
            setText('logoutButton', 'account_logout');
            setText('providerLabel', 'api_selection');
            setText('providerSonioxLabel', 'provider_soniox');
            setText('providerGeminiLabel', 'provider_gemini');
            setText('providerLocalLabel', 'speak_asr_self_hosted');
            updateProviderAvailability();
            setText('localInferenceLabel', 'local_models');
            setText('localInferenceBackendLabel', 'local_inference_backend');
            setText('localInferenceBackendLocalOption', 'local_inference_local');
            setText('localInferenceBackendRemoteOption', 'local_inference_remote');
            setText('localRemoteServerUrlLabel', 'local_remote_server_url');
            setText('localRemoteTimeoutLabel', 'local_remote_timeout');
            setText('localRemoteProbeButton', 'local_remote_probe');
            setText('localAsrLabel', 'local_asr_label');
            setText('localTranslationLabel', 'local_translation_label');
            setText('localManageModelsButton', 'local_manage_models');
            setText('localAsrDeviceLabel', 'local_asr_device');
            setText('localEncoderDeviceLabel', 'local_encoder_device');
            setText('localEncoderDeviceAutoOption', 'local_encoder_device_auto');
            setText('localTranslationDeviceLabel', 'local_translation_device');
            if (localStatusLoaded) {
                updateLocalModelsSummary();
            }
            setText('localVadSilenceLabel', 'local_vad_silence_duration');
            setText('localMaxUpdateIntervalLabel', 'local_max_update_interval');
            for (const [, slider, output, mark] of localTimingSliders()) {
                renderTimingSlider(slider, output, mark);
            }
            setText('sonioxRegionLabel', 'soniox_region');
            setText('providerModelLabel', 'provider_model');
            setText('microphoneDeviceLabel', 'microphone_device');
            setText('outputDeviceLabel', 'output_device');
            setText('runtimeControlsLabel', 'recognition_controls');
            setText('oscSettingsLabel', 'osc_settings');
            setText('autoRestartSettingLabel', 'auto_restart_setting');
            setText('sleepOnSilenceSettingLabel', 'auto_sleep_setting');
            setText('speakerLabelsSettingLabel', 'speaker_labels_setting');
            setText('oscSensitiveFilterSettingLabel', 'osc_sensitive_filter_setting');
            setText('oscSensitiveFilterNoticeSettingLabel', 'osc_sensitive_filter_notice_setting');
            setText('interruptRepairSettingLabel', 'interrupt_repair_setting');
            setText('segmentModeSettingLabel', 'segment_mode_setting');
            setText('translationModeSettingLabel', 'translation_mode_setting');
            setText('appearanceLabel', 'appearance');
            setText('subtitleFlowSettingLabel', 'subtitle_flow_setting');
            setText('bundledCjkFontLabel', 'bundled_cjk_font');
            setText('bundledCjkFontHint', 'bundled_cjk_font_hint');
            setText('vrOverlaySectionLabel', 'vr_overlay_section');
            setText('vrAttachModeSettingLabel', 'vr_attach_mode_setting');
            setText('vrResetPositionButton', 'vr_reset_position');
            setText('vrOverlayHint', 'vr_overlay_hint');
            renderSonioxRegionPicker(getSelectedSonioxRegion());
            {
                const provider = getSelectedProvider();
                if (policy.MODEL_PROVIDERS.includes(provider)) {
                    renderProviderModelPicker(provider, getSelectedProviderModel(provider));
                }
            }
            renderLocalBackendPicker(getLocalBackend());
            renderLocalDevicePickers(lastLocalDevices, {
                asrDevice: (elements.localAsrDevice && elements.localAsrDevice.value) || 'auto',
                encoderDevice: (elements.localEncoderDevice && elements.localEncoderDevice.value) || 'auto',
                translationDevice: (elements.localTranslationDevice && elements.localTranslationDevice.value) || 'auto',
            });
            call('renderMicrophoneDevicePicker');
            call('renderOutputDevicePicker');
            call('renderRuntimeSettingsPickers');
            call('renderBundledCjkFontPicker');
            if (elements.saveButton) elements.saveButton.textContent = t('save');
            if (elements.cancelButton) elements.cancelButton.textContent = t('cancel');
            if (elements.featurePacksButton) elements.featurePacksButton.textContent = t('feature_packs_section');
            if (elements.resetButton) elements.resetButton.textContent = t('reset_all');
            if (elements.settingsButton) elements.settingsButton.title = t('settings');
            if (elements.closeButton) elements.closeButton.title = t('close');
            if (elements.versionElement) {
                elements.versionElement.textContent = t('client_version', {
                    version: state().clientVersion,
                });
            }
            call('applyFeaturePacksI18n');
        }

        function open({ forced = false, scrollTop = false } = {}) {
            const current = state();
            if (current.lockManualControls) return false;
            forcedOpen = !!forced;
            applyI18n();
            populate();
            call('renderTranslationModePicker');
            if (current.relayAvailable && current.connectionMode === 'relay') {
                void fetchRelayPricing();
                void call('fetchBalance');
            }
            void call('fetchMicrophoneDevices');
            void call('fetchOutputDevices');
            if (elements.overlay) elements.overlay.hidden = false;
            if (elements.panel) elements.panel.hidden = false;
            if (scrollTop && elements.form && typeof elements.form.scrollTo === 'function') {
                elements.form.scrollTo({ top: 0 });
            } else if (scrollTop && elements.form) {
                elements.form.scrollTop = 0;
            }
            const hideClose = forcedOpen ? 'none' : '';
            if (elements.cancelButton) elements.cancelButton.style.display = hideClose;
            if (elements.closeButton) elements.closeButton.style.display = hideClose;
            return true;
        }

        function hide() {
            closeOpenPickers();
            call('closeExternalPickers');
            call('resetExternalDrafts');
            if (elements.overlay) elements.overlay.hidden = true;
            if (elements.panel) elements.panel.hidden = true;
            forcedOpen = false;
            initialSnapshot = null;
            localDraftDirty = false;
        }

        function close() {
            if (forcedOpen) return false;
            hide();
            return true;
        }

        function updateProviderFields(provider) {
            updateApiKeyField(provider);
            updateSonioxRegion(provider);
            updateProviderModel(provider);
            applyModeVisibility(getMode());
            call('renderRuntimeSettingsPickers');
            call('renderTranslationModePicker');
        }

        function refreshProviderFields(provider) {
            updateApiKeyField(provider);
            updateSonioxRegion(provider);
            updateProviderModel(provider);
        }

        function applyRemoteServerSelection({ serverUrl, remoteStatus } = {}) {
            const url = String(serverUrl || '').trim();
            if (!url) return;
            localDraftDirty = true;
            lastLocalBackend = 'remote';
            renderLocalBackendPicker('remote');
            if (elements.localRemoteServerUrl) {
                elements.localRemoteServerUrl.value = url;
            }
            updateLocalBackendVisibility('remote');
            if (remoteStatus) {
                renderRemoteStatus(remoteStatus);
            }
        }

        async function handleLocalBackendChange(nextValue) {
            localDraftDirty = true;
            const next = normalizeLocalBackend(nextValue ?? getLocalBackend());
            const previous = lastLocalBackend;
            const seq = ++localBackendChangeSeq;
            updateLocalBackendVisibility(next);
            if (getSelectedProvider() === 'local'
                && previous === 'remote' && next === 'local'
                && typeof actions.confirmLocalProvider === 'function') {
                const result = await actions.confirmLocalProvider();
                if (seq !== localBackendChangeSeq) return;
                if (!result || !result.ok) {
                    renderLocalBackendPicker(previous);
                    updateLocalBackendVisibility(previous);
                    return;
                }
                if (result.remoteServerUrl) {
                    applyRemoteServerSelection({
                        serverUrl: result.remoteServerUrl,
                        remoteStatus: result.remoteStatus,
                    });
                    return;
                }
                localStatusLoaded = false;
                void refreshLocalInferenceStatus();
            }
            lastLocalBackend = next;
            call('onLocalDraftChange');
        }

        async function handleProviderChange() {
            if (state().offlineMode) { setProvider('local'); return; }
            const provider = getSelectedProvider();
            const previous = lastProvider;
            const seq = ++providerChangeSeq;
            if (previous && previous !== provider
                && typeof actions.normalizeProviderTranslationMode === 'function') {
                actions.normalizeProviderTranslationMode(provider, previous);
            }
            updateProviderFields(provider);
            if (provider === 'local') {
                lastLocalBackend = getLocalBackend();
            }
            if (provider === 'local' && previous && previous !== 'local'
                && getLocalBackend() === 'local'
                && typeof actions.confirmLocalProvider === 'function') {
                const result = await actions.confirmLocalProvider();
                if (seq !== providerChangeSeq) return;
                if (!result || !result.ok) {
                    setProvider(previous);
                    updateProviderFields(previous);
                    return;
                }
                if (result.remoteServerUrl) {
                    applyRemoteServerSelection({
                        serverUrl: result.remoteServerUrl,
                        remoteStatus: result.remoteStatus,
                    });
                } else {
                    localStatusLoaded = false;
                    void refreshLocalInferenceStatus();
                }
            }
            lastProvider = provider;
            if (state().canRefreshBalance) {
                void call('fetchBalance', { provider, force: true });
            }
        }

        function handleModeChange() {
            const mode = getMode();
            applyModeVisibility(mode);
            call('updateAccountSection');
            const provider = getSelectedProvider();
            updateSonioxRegion(provider);
            updateApiKeyField(provider);
            if (mode === 'relay') {
                void fetchRelayPricing();
                if (state().canRefreshBalance) {
                    void call('fetchBalance', { provider, force: true });
                }
            }
        }

        function bind(target, event, listener) {
            if (!target) return;
            target.addEventListener(event, listener);
            listeners.push([target, event, listener]);
        }

        function init() {
            if (initialized) return false;
            initialized = true;
            if (elements.form) {
                elements.form.querySelectorAll('input[name="provider"]').forEach((radio) => {
                    bind(radio, 'change', handleProviderChange);
                });
                elements.form.querySelectorAll('input[name="connmode"]').forEach((radio) => {
                    bind(radio, 'change', handleModeChange);
                });
            }
            bind(elements.localManageModelsButton, 'click', () => {
                void call('openLocalModelManager');
            });
            bind(elements.localRemoteProbeButton, 'click', probeRemoteInference);
            bind(elements.localInferenceBackend, 'change', () => {
                void handleLocalBackendChange();
            });
            for (const select of [
                elements.localAsrDevice,
                elements.localEncoderDevice,
                elements.localTranslationDevice,
            ]) {
                bind(select, 'change', () => { localDraftDirty = true; call('onLocalDraftChange'); });
            }
            for (const field of [elements.localRemoteServerUrl, elements.localRemoteTimeoutSeconds]) {
                bind(field, 'input', () => {
                    localDraftDirty = true;
                    renderRemoteStatus(null);
                    call('onLocalDraftChange');
                });
            }
            for (const [, slider, output, mark] of localTimingSliders()) {
                bind(slider, 'input', () => {
                    localDraftDirty = true;
                    renderTimingSlider(slider, output, mark);
                    call('onLocalDraftChange');
                });
            }
            return true;
        }

        function destroy() {
            for (const [target, event, listener] of listeners.splice(0)) {
                target.removeEventListener(event, listener);
            }
            initialized = false;
        }

        function getDebugState() {
            return {
                forcedOpen,
                initialized,
                relayPricing,
                selectedProvider: getSelectedProvider(),
                selectedRegion: getSelectedSonioxRegion(),
                selectedModel: getSelectedProviderModel(getSelectedProvider()),
                mode: getMode(),
            };
        }

        return {
            applyI18n,
            applyModeVisibility,
            applyRemoteServerSelection,
            resetLocalDraft(config) {
                localDraftDirty = false;
                applyLocalInferenceConfig(config);
            },
            close,
            destroy,
            fetchRelayPricing,
            getDebugState,
            getDraft,
            getMode,
            getRemoteStatus: () => lastRemoteStatus,
            refreshLocalInferenceStatus,
            probeRemoteInference,
            getProviderDescription,
            getSelectedProvider,
            getSelectedSonioxRegion,
            getSelectedProviderModel,
            getSelectedModelReadiness,
            setSelectedModels,
            hasUnsavedChanges,
            hide,
            init,
            isForcedOpen,
            isOpen,
            isSaving,
            open,
            populate,
            renderSonioxRegionPicker,
            refreshProviderFields,
            setError,
            setMode,
            setProvider,
            setSaving,
            updateApiKeyField,
            updateButtonVisibility,
            updateProviderFields,
            updateSonioxRegion,
            updateProviderModel,
        };
    }

    const api = { DEFAULT_PROVIDER_KEY_URLS, create };
    root.SettingsPanel = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
