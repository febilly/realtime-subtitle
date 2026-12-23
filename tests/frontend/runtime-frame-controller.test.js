const RuntimeFrameController = require('../../static/js/runtime-frame-controller');

const ACTION_NAMES = [
    'showServerNotice',
    'applyBundledCjkFontPreference',
    'applyUiLanguagePreference',
    'syncOverlayState',
    'syncVrOverlayState',
    'syncIpcStatus',
    'displayErrorMessage',
    'openSettings',
    'handleApiKeyFailure',
    'addLlmCost',
    'handleRelayStreamStarted',
    'handleRelayStreamEnded',
    'handleRelayBillingState',
    'setTranslationUiMode',
    'renderTranslationModePicker',
    'showToast',
    'restartRecognition',
    'handleSegmentModeChanged',
    'handleSpeakerLabelsChanged',
];

function createHarness(options = {}) {
    const state = { lockManualControls: false, ...(options.state || {}) };
    const events = [];
    const actions = Object.fromEntries(ACTION_NAMES.map((name) => [
        name,
        vi.fn((...args) => events.push(`${name}:${JSON.stringify(args)}`)),
    ]));
    Object.assign(actions, options.actions || {});
    const controller = RuntimeFrameController.create({
        t: (key) => `label:${key}`,
        getState: () => state,
        actions,
    });
    return { actions, controller, events, state };
}

describe('RuntimeFrameController frame boundary', () => {
    it('exports exactly the runtime-owned frame types', () => {
        expect(RuntimeFrameController.FRAME_TYPES).toEqual([
            'subtitle_font_preference',
            'ui_language',
            'overlay_visibility',
            'vr_overlay_visibility',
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
        expect(Object.isFrozen(RuntimeFrameController.FRAME_TYPES)).toBe(true);
    });

    it('declines frames owned by other controllers', () => {
        const page = createHarness();

        expect(page.controller.handle({ type: 'update' })).toBe(false);
        expect(page.events).toEqual([]);
    });
});

describe('RuntimeFrameController direct runtime delegation', () => {
    it('delegates VR overlay state and swallows commands meant for the VR process', () => {
        const page = createHarness();
        const frame = { type: 'vr_overlay_visibility', visible: true, connected: false };

        expect(page.controller.handle(frame)).toBe(true);
        expect(page.actions.syncVrOverlayState).toHaveBeenCalledWith(frame);
        expect(page.controller.handle({ type: 'vr_overlay_config', attach_mode: 'head' })).toBe(true);
        expect(page.controller.handle({ type: 'vr_overlay_reset_position' })).toBe(true);
        expect(page.events).toHaveLength(1);
    });

    it.each([
        [true, true],
        [0, false],
    ])('persists normalized subtitle font preference %p', (input, expected) => {
        const page = createHarness();

        expect(page.controller.handle({
            type: 'subtitle_font_preference',
            use_bundled_cjk_fonts: input,
        })).toBe(true);
        expect(page.actions.applyBundledCjkFontPreference).toHaveBeenCalledWith(
            expected, { persist: true },
        );
    });

    it('delegates ui_language frames unchanged', () => {
        const page = createHarness();

        expect(page.controller.handle({ type: 'ui_language', language: 'ja' })).toBe(true);
        expect(page.actions.applyUiLanguagePreference).toHaveBeenCalledWith('ja');
    });

    it('delegates overlay and IPC state values unchanged', () => {
        const page = createHarness();

        page.controller.handle({ type: 'overlay_visibility', visible: 'shown' });
        page.controller.handle({ type: 'ipc_status', connected: 1 });

        expect(page.actions.syncOverlayState).toHaveBeenCalledWith('shown');
        expect(page.actions.syncIpcStatus).toHaveBeenCalledWith(1);
    });

    it('always displays errors and force-opens settings only for an unlocked API-key error', () => {
        const unlocked = createHarness();
        const frame = { type: 'error', code: 'api_key', message: 'bad key' };

        expect(unlocked.controller.handle(frame)).toBe(true);
        expect(unlocked.actions.displayErrorMessage).toHaveBeenCalledWith('bad key', { code: 'api_key' });
        expect(unlocked.actions.openSettings).toHaveBeenCalledWith({ forced: true });

        const locked = createHarness({ state: { lockManualControls: true } });
        locked.controller.handle(frame);
        expect(locked.actions.displayErrorMessage).toHaveBeenCalledWith('bad key', { code: 'api_key' });
        expect(locked.actions.openSettings).not.toHaveBeenCalled();

        const other = createHarness();
        other.controller.handle({ type: 'error', code: 'network', message: 'offline' });
        expect(other.actions.displayErrorMessage).toHaveBeenCalledWith('offline', { code: 'network' });
        expect(other.actions.openSettings).not.toHaveBeenCalled();
    });

    it('lets a recoverable API-key failure bypass the error overlay and forced settings', () => {
        const handleApiKeyFailure = vi.fn(() => true);
        const page = createHarness({ actions: { handleApiKeyFailure } });
        const frame = { type: 'error', code: 'api_key', message: 'temporary session expired' };

        expect(page.controller.handle(frame)).toBe(true);
        expect(handleApiKeyFailure).toHaveBeenCalledWith(frame);
        expect(page.actions.displayErrorMessage).not.toHaveBeenCalled();
        expect(page.actions.openSettings).not.toHaveBeenCalled();
    });

    it('forwards LLM cost credits and optional billing breakdown to hosted balance', () => {
        const page = createHarness();

        expect(page.controller.handle({ type: 'llm_cost', credits: 1.25 })).toBe(true);
        expect(page.actions.addLlmCost).toHaveBeenCalledWith(1.25);

        expect(page.controller.handle({
            type: 'llm_cost',
            credits: 2.5,
            session_id: 'session_a',
            prepaid_credits: 0.5,
            subscription_credits: 2.0,
        })).toBe(true);
        expect(page.actions.addLlmCost).toHaveBeenLastCalledWith(2.5, {
            sessionId: 'session_a',
            prepaidCredits: 0.5,
            subscriptionCredits: 2.0,
        });
    });

    it('forwards relay stream lifecycle and billing state frames to hosted balance', () => {
        const page = createHarness();
        const started = { type: 'relay_stream_started', session_id: 'session_w', warmup: true };
        const billing = { type: 'relay_billing_state', session_id: 'session_w', stt_credits: 3.5 };
        const ended = { type: 'relay_stream_ended', session_id: 'session_w' };

        expect(page.controller.handle(started)).toBe(true);
        expect(page.controller.handle(billing)).toBe(true);
        expect(page.controller.handle(ended)).toBe(true);
        expect(page.actions.handleRelayStreamStarted).toHaveBeenCalledWith(started);
        expect(page.actions.handleRelayBillingState).toHaveBeenCalledWith(billing);
        expect(page.actions.handleRelayStreamEnded).toHaveBeenCalledWith(ended);
    });

    it('shows the OSC filter notice with a Settings action unless suppressed', () => {
        const page = createHarness();

        expect(page.controller.handle({ type: 'osc_sensitive_filter_triggered' })).toBe(true);
        expect(page.actions.showToast).toHaveBeenCalledOnce();
        const [message, isError, options] = page.actions.showToast.mock.calls[0];
        expect(message).toBe('label:osc_sensitive_filter_triggered');
        expect(isError).toBe(false);
        expect(options.actionLabel).toBe('label:settings');
        expect(options.onAction).toEqual(expect.any(Function));
        options.onAction();
        expect(page.actions.openSettings).toHaveBeenCalledWith();

        const suppressed = createHarness({
            state: { oscSensitiveFilterNoticeDisabled: true },
        });
        expect(suppressed.controller.handle({
            type: 'osc_sensitive_filter_triggered',
        })).toBe(true);
        expect(suppressed.actions.showToast).not.toHaveBeenCalled();
    });

    it('hands server notices to the page untouched', () => {
        const page = createHarness();
        const notice = { id: 'soniox_quota', message: 'try soniox' };

        expect(page.controller.handle({ type: 'server_notice', notice })).toBe(true);
        expect(page.actions.showServerNotice).toHaveBeenCalledWith(notice, undefined);
    });

    it('applies translation fallback in persistence, UI, toast, then optional restart order', () => {
        const page = createHarness();

        expect(page.controller.handle({
            type: 'translation_mode_fallback',
            needs_restart: true,
        })).toBe(true);

        expect(page.actions.setTranslationUiMode).toHaveBeenCalledWith(
            'fast', { restartIfNeeded: false },
        );
        expect(page.actions.renderTranslationModePicker).toHaveBeenCalledOnce();
        expect(page.actions.showToast).toHaveBeenCalledWith(
            'label:translation_mode_fallback_toast', false,
        );
        expect(page.actions.restartRecognition).toHaveBeenCalledWith({ auto: true });
        expect(page.events.map((event) => event.split(':')[0])).toEqual([
            'setTranslationUiMode',
            'renderTranslationModePicker',
            'showToast',
            'restartRecognition',
        ]);

        const noRestart = createHarness();
        noRestart.controller.handle({ type: 'translation_mode_fallback' });
        expect(noRestart.actions.restartRecognition).not.toHaveBeenCalled();
    });

    it('switches accurate quota exhaustion to off without restarting recognition', () => {
        const page = createHarness();

        expect(page.controller.handle({
            type: 'translation_mode_fallback',
            mode: 'off',
            needs_restart: true,
        })).toBe(true);

        expect(page.actions.setTranslationUiMode).toHaveBeenCalledWith(
            'off', { restartIfNeeded: false },
        );
        expect(page.actions.showToast).toHaveBeenCalledWith(
            'label:translation_mode_fallback_off_toast', false,
        );
        expect(page.actions.restartRecognition).not.toHaveBeenCalled();
    });

    it('forwards segment and speaker label frames to their state owners', () => {
        const page = createHarness();
        const segmentFrame = { type: 'segment_mode_changed', mode: 'endpoint' };
        const speakerFrame = { type: 'speaker_labels_changed', enabled: false };

        page.controller.handle(segmentFrame);
        page.controller.handle(speakerFrame);

        expect(page.actions.handleSegmentModeChanged).toHaveBeenCalledWith(segmentFrame);
        expect(page.actions.handleSpeakerLabelsChanged).toHaveBeenCalledWith(speakerFrame);
    });

    it('deduplicates simultaneous relay_error and translation_mode_fallback toasts across Listen and Speak', () => {
        const page = createHarness();

        expect(page.controller.handle({
            type: 'error',
            code: 'relay_error',
            message: '托管服务器连接已断开（forbidden），LLM 翻译不可用',
        })).toBe(true);
        expect(page.controller.handle({
            type: 'error',
            side: 'speak',
            code: 'relay_error',
            message: '托管服务器连接已断开（forbidden），LLM 翻译不可用',
        })).toBe(true);
        expect(page.actions.displayErrorMessage).toHaveBeenCalledOnce();
        expect(page.actions.showToast).not.toHaveBeenCalled();

        expect(page.controller.handle({
            type: 'translation_mode_fallback',
            mode: 'off',
        })).toBe(true);
        expect(page.controller.handle({
            type: 'translation_mode_fallback',
            side: 'speak',
            mode: 'off',
            needs_restart: true,
        })).toBe(true);
        expect(page.actions.showToast).toHaveBeenCalledOnce();
        expect(page.actions.setTranslationUiMode).toHaveBeenCalledOnce();
        expect(page.actions.restartRecognition).not.toHaveBeenCalled();
    });

    it('does not touch Listen translation mode when only Speak falls back', () => {
        const page = createHarness();

        expect(page.controller.handle({
            type: 'translation_mode_fallback',
            side: 'speak',
            mode: 'fast',
            needs_restart: true,
        })).toBe(true);
        expect(page.actions.setTranslationUiMode).not.toHaveBeenCalled();
        expect(page.actions.renderTranslationModePicker).not.toHaveBeenCalled();
        expect(page.actions.restartRecognition).not.toHaveBeenCalled();
        expect(page.actions.showToast).toHaveBeenCalledWith(
            'label:translation_mode_fallback_toast', false,
        );
    });
});
