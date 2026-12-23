const { Billing, createController } = require('../../static/js/hosted');

describe('Hosted.Billing versions and formatting', () => {
    it('compares versions using SemVer-style numeric and prerelease precedence', () => {
        expect(Billing.compareVersions('v4.1.3', '4.1.2')).toBe(1);
        expect(Billing.compareVersions('V5.3.0-rc1', '5.3.0-rc.1')).toBe(0);
        expect(Billing.compareVersions('4.1', '4.1.0')).toBe(0);
        expect(Billing.compareVersions('4.1.0-beta', '4.1.0')).toBe(-1);
        expect(Billing.compareVersions('5.3.0-rc1', '5.3.0')).toBe(-1);
        expect(Billing.compareVersions('4.1.3-rc.2', '4.1.3-rc.10')).toBe(-1);
        expect(Billing.compareVersions('4.1.3-1', '4.1.3-alpha')).toBe(-1);
        expect(Billing.compareVersions('4.1.3-preview.2', '4.1.3-beta.9')).toBe(1);
        expect(Billing.compareVersions('4.1.3-beta.2+build.7', '4.1.3-beta.2+build.1')).toBe(0);
        expect(Billing.compareVersions('4.1.0.2', '4.1.0.1')).toBe(1);
        expect(Billing.compareVersions('not-a-version', '4.1.0')).toBeNull();
        expect(Billing.compareVersions('4.1.0', 'unknown')).toBeNull();
    });

    it('formats credits and fractional rates at current precision', () => {
        expect(Billing.formatCredits(null)).toBe('—');
        expect(Billing.formatCredits(1.236)).toBe('1.24');
        expect(Billing.formatRate(0.01234)).toBe('0.012');
        expect(Billing.formatRate(12.345)).toBe('12.35');
    });
});

describe('Hosted.Billing metering', () => {
    it.each([
        [{ translationProvider: 'soniox', uiTranslationMode: 'none', translationUiMode: 'hybrid', sonioxNoTranslationFactor: 0.6 }, 0.6],
        [{ translationProvider: 'soniox', uiTranslationMode: 'one_way', translationUiMode: 'accurate', sonioxNoTranslationFactor: 0.5 }, 0.5],
        [{ translationProvider: 'soniox', uiTranslationMode: 'one_way', translationUiMode: 'hybrid', sonioxNoTranslationFactor: 0.5 }, 1],
        [{ translationProvider: 'gemini', uiTranslationMode: 'none', translationUiMode: 'accurate', sonioxNoTranslationFactor: 0.5 }, 1],
        [{ translationProvider: 'soniox', uiTranslationMode: 'none', translationUiMode: 'fast', sonioxNoTranslationFactor: 0 }, 1],
    ])('computes the STT multiplier without mixing the two mode dimensions', (input, expected) => {
        expect(Billing.sttRateMultiplier(input)).toBe(expected);
    });

    it('rounds elapsed time to whole provider billing ticks', () => {
        expect(Billing.estimatedSessionCost(1499, 2, 0.5)).toBe(1);
        expect(Billing.estimatedSessionCost(1500, 2, 0.5)).toBe(2);
        expect(Billing.estimatedSessionCost(-1000, 2)).toBe(0);
        expect(Billing.estimatedSessionCost(1000, 0)).toBe(0);
    });

    it('spends subscription quota before prepaid when subscribed, skipping free tier without mutating input', () => {
        const input = {
            prepaid_balance: 10,
            free: { pools: [{ remaining: 2 }, { remaining: 3 }] },
            subscriptions: [{ remaining_credits: 50, quota_credits: 50 }],
        };
        const output = Billing.applyEstimatedDeduction(input, 7);
        expect(output).toEqual({
            // Active paid subscription replaces free tier (never stacks), so
            // all 7 credits come from the subscription pool.
            prepaid_balance: 10,
            free: { pools: [{ remaining: 2 }, { remaining: 3 }] },
            subscriptions: [{ remaining_credits: 43, quota_credits: 50 }],
        });
        expect(input.free.pools.map((pool) => pool.remaining)).toEqual([2, 3]);
        expect(input.subscriptions[0].remaining_credits).toBe(50);
    });

    it('falls through to prepaid once subscription quota is spent, and uses free tier when unsubscribed', () => {
        const subscribed = Billing.applyEstimatedDeduction({
            prepaid_balance: 10,
            free: { pools: [{ remaining: 2 }] },
            subscriptions: [{ remaining_credits: 3, quota_credits: 20 }],
        }, 9);
        expect(subscribed.free.pools[0].remaining).toBe(2);
        expect(subscribed.subscriptions[0].remaining_credits).toBe(0);
        expect(subscribed.prepaid_balance).toBe(4);

        const unsubscribed = Billing.applyEstimatedDeduction({
            prepaid_balance: 10,
            free: { pools: [{ remaining: 2 }] },
            subscriptions: [],
        }, 9);
        expect(unsubscribed.free.pools[0].remaining).toBe(0);
        expect(unsubscribed.prepaid_balance).toBe(3);
    });

    it('treats an unlimited subscription pool as inexhaustible, not as empty', () => {
        // The server reports an unlimited pool as a -1 quota with null remaining.
        const unlimited = {
            prepaid_balance: 0,
            free: { pools: [] },
            subscriptions: [{ remaining_credits: null, quota_credits: -1 }],
        };
        expect(Billing.isAccountExhausted(unlimited)).toBe(false);
        expect(Billing.balanceTotalRemaining(unlimited)).toBe(Infinity);
        expect(Billing.hasAtLeastCredits(unlimited, 9999)).toBe(true);
        expect(Billing.applyEstimatedDeduction(unlimited, 9999).prepaid_balance).toBe(0);
    });

    it('lets an unlimited pool absorb the remainder and then deducts LLM only from prepaid', () => {
        const base = {
            prepaid_balance: 10,
            free: { pools: [{ remaining: 1 }, { remaining: 0, unlimited: true }] },
        };
        const view = Billing.currentBalanceView({
            lastBalanceData: base,
            estimatedCost: 20,
            sessionLlmCost: 2.5,
        });
        expect(view.free.pools[0].remaining).toBe(0);
        expect(view.prepaid_balance).toBe(7.5);
    });

    it('spends the shared LLM subscription before prepaid without touching ASR pools', () => {
        const base = {
            prepaid_balance: 10,
            free: { pools: [{ remaining: 3 }] },
            subscriptions: [{ remaining_credits: 4, quota_credits: 4 }],
            llm_subscription: { pools: [{ remaining: 5, max_credits: 5 }] },
        };
        const view = Billing.currentBalanceView({
            lastBalanceData: base, estimatedCost: 2, sessionLlmCost: 7,
        });
        // Active subscription replaces free tier; ASR spends from subscription.
        expect(view.free.pools[0].remaining).toBe(3);
        expect(view.subscriptions[0].remaining_credits).toBe(2);
        expect(view.llm_subscription.pools[0].remaining).toBe(0);
        expect(view.prepaid_balance).toBe(8);
        expect(base.llm_subscription.pools[0].remaining).toBe(5);
        expect(Billing.balanceTotalRemaining({ ...base, prepaid_balance: 0, free: { pools: [] }, subscriptions: [] })).toBe(0);
    });

    it('lets unlimited LLM subscription cover its cost', () => {
        const view = Billing.currentBalanceView({
            lastBalanceData: {
                prepaid_balance: 10,
                llm_subscription: { pools: [{ unlimited: true, max_credits: undefined, remaining: undefined }] },
            },
            sessionLlmCost: 100,
        });
        expect(view.prepaid_balance).toBe(10);
    });

    it('skips expired subscription and LLM pools and applies exact server breakdowns', () => {
        const nowMs = Date.parse('2026-12-01T12:00:00.000Z');
        const base = {
            prepaid_balance: 50,
            free: { pools: [{ period: 'daily', remaining: 5, max_credits: 5 }] },
            subscriptions: [
                { period: 'daily', remaining_credits: 20, quota_credits: 20, expires_at: '2026-12-01T11:00:00.000Z' },
                { period: 'monthly', remaining_credits: 10, quota_credits: 10, expires_at: '2026-12-31T00:00:00.000Z' },
            ],
            llm_subscription: {
                pools: [
                    { period: 'daily', remaining: 15, max_credits: 15, expires_at: '2026-12-01T11:00:00.000Z' },
                    { period: 'monthly', remaining: 4, max_credits: 10, expires_at: '2026-12-31T00:00:00.000Z' },
                ],
            },
        };
        const view = Billing.currentBalanceView({
            lastBalanceData: base,
            estimatedCost: 18,
            sessionLlmCost: 6,
            nowMs,
        });
        // Active non-expired sub (10) replaces free tier (5 untouched) + prepaid (8) = 18.
        expect(view.free.pools[0].remaining).toBe(5);
        expect(view.subscriptions[0].remaining_credits).toBe(20);
        expect(view.subscriptions[1].remaining_credits).toBe(0);
        // Non-expired LLM sub (4) + prepaid (2) = 6; expired daily LLM sub untouched.
        expect(view.llm_subscription.pools[0].remaining).toBe(15);
        expect(view.llm_subscription.pools[1].remaining).toBe(0);
        expect(view.prepaid_balance).toBe(40);
        expect(Billing.llmSubscriptionTotalRemaining(base, { nowMs })).toBe(4);

        // Authoritative server breakdown deducts each tier directly.
        const exactView = Billing.currentBalanceView({
            lastBalanceData: base,
            sttBreakdown: { freeCredits: { daily: 2 }, subscriptionCredits: 3, prepaidCredits: 1 },
            llmBreakdown: { prepaidCredits: 2.5, subscriptionCredits: 1.5, unclassifiedCredits: 0 },
            nowMs,
        });
        expect(exactView.free.pools[0].remaining).toBe(3);
        expect(exactView.subscriptions[1].remaining_credits).toBe(7);
        expect(exactView.llm_subscription.pools[1].remaining).toBe(2.5);
        expect(exactView.prepaid_balance).toBe(46.5);
    });

    it('checks all spendable balance sources for exhaustion', () => {
        expect(Billing.isAccountExhausted({ prepaid_balance: 0, free: { pools: [] }, subscriptions: [] })).toBe(true);
        expect(Billing.isAccountExhausted({ prepaid_balance: 0, free: { pools: [{ unlimited: true }] } })).toBe(false);
        expect(Billing.isAccountExhausted({ prepaid_balance: 0, subscriptions: [{ remaining_credits: 1 }] })).toBe(false);
        expect(Billing.balanceTotalRemaining({ prepaid_balance: 2, free: { pools: [{ remaining: 3 }] } })).toBe(5);
        // Active subscription replaces free tier: 2 prepaid + 4 subscription = 6.
        expect(Billing.balanceTotalRemaining({
            prepaid_balance: 2,
            free: { pools: [{ remaining: 3 }] },
            subscriptions: [{ remaining_credits: 4, quota_credits: 10 }],
        })).toBe(6);
        // An unlimited pool has no total to report; saying 5 would let a caller
        // comparing two totals conclude the account is running low.
        expect(Billing.balanceTotalRemaining({ prepaid_balance: 2, free: { pools: [{ remaining: 3 }, { unlimited: true }] } })).toBe(Infinity);
    });

    it('checks the recovery threshold across prepaid, free, and subscription quota', () => {
        expect(Billing.hasAtLeastCredits({
            prepaid_balance: 5,
            free: { pools: [{ remaining: 4 }] },
            subscriptions: [{ remaining_credits: 15 }],
        }, 20)).toBe(true);
        expect(Billing.hasAtLeastCredits({
            prepaid_balance: 5,
            free: { pools: [{ remaining: 4 }] },
            subscriptions: [{ remaining_credits: 14.99 }],
        }, 20)).toBe(false);
        expect(Billing.hasAtLeastCredits({
            prepaid_balance: 0,
            free: { pools: [{ unlimited: true }] },
        }, 20)).toBe(true);
    });

    it('prices the remaining balance as listening time when judging it low', () => {
        const tenMinutes = 600;
        // At 1 credit/sec, 500 credits is 8 minutes and 900 is 15.
        expect(Billing.isBalanceLow({ prepaid_balance: 500, free: { pools: [] } }, 1, tenMinutes)).toBe(true);
        expect(Billing.isBalanceLow({ prepaid_balance: 900, free: { pools: [] } }, 1, tenMinutes)).toBe(false);
        // The same 500 credits is over half an hour at Gemini's cheaper rate.
        expect(Billing.isBalanceLow({ prepaid_balance: 500, free: { pools: [] } }, 0.25, tenMinutes)).toBe(false);
    });

    it('counts free pools and subscriptions toward the low-balance threshold', () => {
        const tenMinutes = 600;
        expect(Billing.isBalanceLow({
            prepaid_balance: 300,
            free: { pools: [{ remaining: 400 }] },
            subscriptions: [{ remaining_credits: 400 }],
        }, 1, tenMinutes)).toBe(false);
        expect(Billing.isBalanceLow({ prepaid_balance: 0, free: { pools: [{ unlimited: true }] } }, 1, tenMinutes)).toBe(false);
    });

    it('reports no low balance when the rate or data is unusable', () => {
        expect(Billing.isBalanceLow(null, 1, 600)).toBe(false);
        expect(Billing.isBalanceLow({ prepaid_balance: 0 }, 0, 600)).toBe(false);
        expect(Billing.isBalanceLow({ prepaid_balance: 0 }, Number.NaN, 600)).toBe(false);
    });

    it('locks the current scientific-notation formatting edge for a separate fix', () => {
        expect(Billing.formatSessionCost(3e-7, 1e-7)).toBe('0');
    });

    it('deducts subscription and free pools inside provider_summaries and gemini_summary in real time', () => {
        const snapshot = {
            provider: 'gemini',
            prepaid_balance: 500,
            price_per_second: 0.25,
            subscriptions: [{ period: 'monthly', remaining_credits: 100, quota_credits: 600 }],
            free: null,
            gemini_summary: {
                provider: 'gemini',
                price_per_second: 0.25,
                subscriptions: [{ period: 'monthly', remaining_credits: 100, quota_credits: 600 }],
                free: null,
            },
            provider_summaries: {
                gemini: {
                    provider: 'gemini',
                    price_per_second: 0.25,
                    subscriptions: [{ period: 'monthly', remaining_credits: 100, quota_credits: 600 }],
                    free: null,
                },
                soniox: {
                    provider: 'soniox',
                    price_per_second: 1,
                    subscriptions: [],
                    free: { pools: [{ period: 'daily', remaining: 50, max_credits: 100 }] },
                },
            },
        };

        const afterEstimated = Billing.applyEstimatedDeduction(snapshot, 15, { nowMs: 1000 });
        expect(afterEstimated.subscriptions[0].remaining_credits).toBe(85);
        expect(afterEstimated.provider_summaries.gemini.subscriptions[0].remaining_credits).toBe(85);
        expect(afterEstimated.gemini_summary.subscriptions[0].remaining_credits).toBe(85);
        expect(afterEstimated.prepaid_balance).toBe(500);
        // Unrelated provider slice untouched
        expect(afterEstimated.provider_summaries.soniox.free.pools[0].remaining).toBe(50);

        // Cross-provider deduction (e.g. Speak on gemini while Listen is soniox)
        const dualSnapshot = { ...snapshot, provider: 'soniox', subscriptions: [], free: snapshot.provider_summaries.soniox.free };
        const afterSpeak = Billing.applyEstimatedDeduction(dualSnapshot, 20, { nowMs: 1000, provider: 'gemini' });
        expect(afterSpeak.provider_summaries.gemini.subscriptions[0].remaining_credits).toBe(80);
        expect(afterSpeak.gemini_summary.subscriptions[0].remaining_credits).toBe(80);
        expect(afterSpeak.provider_summaries.soniox.free.pools[0].remaining).toBe(50);
        expect(afterSpeak.prepaid_balance).toBe(500);
    });
});

describe('Hosted controller orchestration', () => {
    it('preserves the startup dependency order', async () => {
        const order = [];
        const names = [
            'preopenHostedLoginIfNeeded', 'fetchUiConfig', 'refreshPreopenedHostedLogin',
            'maybeRunFirstLaunchFlow', 'ensureHostedVersionAllowed', 'syncProviderFromStorage',
            'fetchLlmRefineStatus', 'fetchApiKeyStatus', 'fetchOscTranslationStatus',
            'maybeForceOpenSettings', 'updateBalanceBarVisibility', 'maybeShowInviteReminder',
            'startTicketNotifications', 'connect',
        ];
        const actions = Object.fromEntries(names.map((name) => [name, () => { order.push(name); }]));
        await createController(actions).startup();
        expect(order).toEqual([
            'preopenHostedLoginIfNeeded', 'fetchUiConfig', 'refreshPreopenedHostedLogin',
            'maybeRunFirstLaunchFlow', 'ensureHostedVersionAllowed', 'refreshPreopenedHostedLogin',
            'syncProviderFromStorage', 'fetchLlmRefineStatus', 'fetchApiKeyStatus',
            'fetchOscTranslationStatus', 'maybeForceOpenSettings', 'updateBalanceBarVisibility',
            'maybeShowInviteReminder', 'startTicketNotifications', 'connect',
        ]);
    });

    it('meters only recognition-session lifecycle frames', () => {
        const resume = vi.fn();
        const pause = vi.fn();
        let paused = false;
        const controller = createController({
            sessionCostResume: resume,
            sessionCostPause: pause,
            isPaused: () => paused,
        });
        expect(controller.handleSessionFrame({ type: 'socket_open' })).toBe(false);
        expect(controller.handleSessionFrame({ type: 'session_connected' })).toBe(true);
        paused = true;
        controller.handleSessionFrame({ type: 'session_connected' });
        controller.handleSessionFrame({ type: 'recognition_paused', paused: true });
        controller.handleSessionFrame({ type: 'session_idle' });
        controller.handleSessionFrame({ type: 'session_disconnected' });
        expect(resume).toHaveBeenCalledOnce();
        expect(pause).toHaveBeenCalledTimes(3);
    });
});

describe('Billing.formatDailyResetTime', () => {
    it('localizes next UTC midnight with explicit 24-hour and 12-hour preferences', () => {
        const winterMs = Date.UTC(2026, 11, 21, 18, 30, 0);
        const summerMs = Date.UTC(2026, 6, 15, 10, 0, 0);

        expect(Billing.formatDailyResetTime({ nowMs: winterMs, lang: 'zh', hour12: false, timeZone: 'Asia/Shanghai' })).toBe('08:00');
        expect(Billing.formatDailyResetTime({ nowMs: winterMs, lang: 'zh', hour12: true, timeZone: 'Asia/Shanghai' })).toBe('上午8:00');
        expect(Billing.formatDailyResetTime({ nowMs: winterMs, lang: 'en', hour12: true, timeZone: 'Asia/Shanghai' })).toBe('8:00 AM');
        expect(Billing.formatDailyResetTime({ nowMs: winterMs, lang: 'en', hour12: false, timeZone: 'Asia/Shanghai' })).toBe('08:00');
        expect(Billing.formatDailyResetTime({ nowMs: winterMs, lang: 'en', hour12: false, timeZone: 'UTC' })).toBe('00:00');
        expect(Billing.formatDailyResetTime({ nowMs: winterMs, lang: 'en', hour12: true, timeZone: 'UTC' })).toBe('12:00 AM');
        expect(Billing.formatDailyResetTime({ nowMs: winterMs, lang: 'en', hour12: false, timeZone: 'America/Los_Angeles' })).toBe('16:00');
        expect(Billing.formatDailyResetTime({ nowMs: summerMs, lang: 'en', hour12: false, timeZone: 'America/Los_Angeles' })).toBe('17:00');
        expect(Billing.formatDailyResetTime({ nowMs: summerMs, lang: 'en', hour12: true, timeZone: 'America/Los_Angeles' })).toBe('5:00 PM');
    });
});
