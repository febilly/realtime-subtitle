(function (root) {
    'use strict';

    const FRAME_TYPES = Object.freeze([
        'subtitle_font_preference',
        'ui_language',
        'overlay_visibility',
        'vr_overlay_visibility',
        // 下发给 VR 悬浮窗进程的指令；主界面无需处理，只是不让它们落到别的控制器里。
        'vr_overlay_config',
        'vr_overlay_reset_position',
        'ipc_status',
        'error',
        'llm_cost',
        'relay_stream_started',
        'relay_stream_ended',
        'relay_billing_state',
        'translation_mode_fallback',
        'osc_sensitive_filter_triggered',
        'vrchat_env_warning',
        'segment_mode_changed',
        'speaker_labels_changed',
        'server_notice',
    ]);

    function create(options = {}) {
        const t = typeof options.t === 'function' ? options.t : (key) => key;
        const getState = typeof options.getState === 'function' ? options.getState : () => ({});
        const actions = options.actions || {};
        const nowFn = typeof options.now === 'function' ? options.now : () => Date.now();
        const dedupeWindowMs = 5000;
        const recentRelayErrors = new Map();
        const recentFallbacks = new Map();
        const isDuplicate = (map, key) => {
            const ts = nowFn();
            const prev = map.get(key);
            if (typeof prev === 'number' && ts - prev < dedupeWindowMs) return true;
            map.set(key, ts);
            return false;
        };
        const call = (name, ...args) => {
            if (typeof actions[name] !== 'function') return undefined;
            return actions[name](...args);
        };

        function handle(frame = {}) {
            if (!FRAME_TYPES.includes(frame.type)) return false;

            if (frame.type === 'subtitle_font_preference') {
                call('applyBundledCjkFontPreference', !!frame.use_bundled_cjk_fonts, {
                    persist: true,
                });
                return true;
            }
            if (frame.type === 'ui_language') {
                call('applyUiLanguagePreference', frame.language);
                return true;
            }
            if (frame.type === 'overlay_visibility') {
                call('syncOverlayState', frame.visible);
                return true;
            }
            if (frame.type === 'vr_overlay_visibility') {
                call('syncVrOverlayState', frame);
                return true;
            }
            if (frame.type === 'vr_overlay_config' || frame.type === 'vr_overlay_reset_position') {
                return true;
            }
            if (frame.type === 'ipc_status') {
                call('syncIpcStatus', frame.connected);
                return true;
            }
            if (frame.type === 'error') {
                if (frame.code === 'api_key' && call('handleApiKeyFailure', frame) === true) {
                    return true;
                }
                if (frame.code === 'relay_error' && isDuplicate(recentRelayErrors, String(frame.message || ''))) {
                    return true;
                }
                if (frame.side === 'speak' && frame.code === 'relay_error') {
                    call('showToast', frame.message, true);
                    return true;
                }
                call('displayErrorMessage', frame.message, { code: frame.code });
                if (frame.code === 'api_key' && !(getState() || {}).lockManualControls) {
                    call('openSettings', { forced: true });
                }
                return true;
            }
            if (frame.type === 'llm_cost') {
                if (frame.prepaid_credits !== undefined
                    || frame.subscription_credits !== undefined
                    || frame.session_id) {
                    call('addLlmCost', frame.credits, {
                        sessionId: frame.session_id || null,
                        prepaidCredits: frame.prepaid_credits,
                        subscriptionCredits: frame.subscription_credits,
                    });
                } else {
                    call('addLlmCost', frame.credits);
                }
                return true;
            }
            if (frame.type === 'relay_stream_started') {
                call('handleRelayStreamStarted', frame);
                return true;
            }
            if (frame.type === 'relay_stream_ended') {
                call('handleRelayStreamEnded', frame);
                return true;
            }
            if (frame.type === 'relay_billing_state') {
                call('handleRelayBillingState', frame);
                return true;
            }
            if (frame.type === 'translation_mode_fallback') {
                const targetMode = frame.mode === 'off' ? 'off' : 'fast';
                const isSpeakOnly = frame.side === 'speak';
                if (!isSpeakOnly) {
                    call('setTranslationUiMode', targetMode, { restartIfNeeded: false });
                    call('renderTranslationModePicker');
                }
                if (!isDuplicate(recentFallbacks, targetMode)) {
                    call('showToast', t(targetMode === 'off'
                        ? 'translation_mode_fallback_off_toast'
                        : 'translation_mode_fallback_toast'), false);
                }
                if (!isSpeakOnly && targetMode !== 'off' && frame.needs_restart) {
                    call('restartRecognition', { auto: true });
                }
                return true;
            }
            if (frame.type === 'server_notice') {
                call('showServerNotice', frame.notice, frame.notice_id);
                return true;
            }
            if (frame.type === 'osc_sensitive_filter_triggered') {
                if ((getState() || {}).oscSensitiveFilterNoticeDisabled === true) {
                    return true;
                }
                call('showToast', t('osc_sensitive_filter_triggered'), false, {
                    actionLabel: t('settings'),
                    onAction: () => call('openSettings'),
                });
                return true;
            }
            if (frame.type === 'vrchat_env_warning') {
                const warnings = Array.isArray(frame.warnings) ? frame.warnings : [];
                warnings.forEach((item) => {
                    if (!item || !item.message_key) return;
                    const msg = t(item.message_key, item.params || {});
                    const focusKey = String(item.focus_key || '').trim();
                    call('showToast', msg, false, {
                        variant: 'warning',
                        persistent: true,
                        actionLabel: t('env_warn_dont_show_again'),
                        onAction: () => call('openSettings', 'about', focusKey ? { focus: focusKey } : {}),
                    });
                });
                return true;
            }
            if (frame.type === 'segment_mode_changed') {
                call('handleSegmentModeChanged', frame);
                return true;
            }

            call('handleSpeakerLabelsChanged', frame);
            return true;
        }

        return { handle };
    }

const api = { FRAME_TYPES, create };
    root.RuntimeFrameController = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
