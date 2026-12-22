const { createPageHarness } = require('./helpers/page-harness');

describe('full-page hosted balance wiring', () => {
    it('renders single-line 2-item balance bar with hidden session item and rich hover tooltip', async () => {
        const page = await createPageHarness({
            uiConfig: {
                relay_available: true,
                server_url: 'https://relay.example',
                mode: 'relay',
                logged_in: true,
            },
            localStorage: {
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay', modeChosen: true, token: 'relay-token',
                }),
            },
            balancePayload: {
                prepaid_balance: 8240.85,
                price_per_second: 0.25,
                free: { pools: [{ period: 'daily', remaining: 450, max_credits: 450 }] },
                subscriptions: [{
                    period: 'daily',
                    plan_name: 'Gemini Medium Plan',
                    remaining_credits: 6975,
                    quota_credits: 7200,
                    expires_at: '2027-01-15T00:00:00Z',
                }],
            },
        });
        try {
            const bar = page.document.getElementById('balanceBar');
            expect(bar.hidden).toBe(false);
            const items = [...bar.querySelectorAll('.balance-item')].filter((item) => !item.hidden);
            expect(items).toHaveLength(2);
            expect(page.document.getElementById('balanceValue').textContent).toBe('8,240');
            expect(page.document.querySelector('#subscriptionPools .balance-value').textContent).toBe('7h 45m');
            const ring = page.document.querySelector('#subscriptionPools svg.quota-ring');
            expect(ring).toBeTruthy();
            expect(ring.querySelector('.quota-ring-remaining')).toBeTruthy();
            expect(page.document.querySelectorAll('#freePools .balance-item')).toHaveLength(0);
            expect(page.document.getElementById('sessionItem').hidden).toBe(true);

            expect(bar.title).toContain('Gemini Medium Plan');
            expect(bar.title).toContain('8h 0m 0s');
            expect(bar.title).toContain('15m 0s');
            expect(bar.title).toContain('7h 45m 0s');
            expect(bar.title).not.toContain('Other subscriptions:');

            await page.emitFrame({ type: 'llm_cost', credits: 1.25 });
            await page.emitFrame({ type: 'speak_billing_state', stt_credits: 2.5, llm_credits: 0.5, total_credits: 3.0 });
            expect(bar.title).toContain('Listen this session: 1.25');
            // The 2.5 STT credits are covered by the active subscription; only the 0.5 LLM credits count.
            expect(bar.title).toContain('Speak this session: 0.50');
            expect(bar.title).not.toContain('3.00');
            expect(bar.title).toContain('Gemini Medium Plan');
            expect(bar.title).toContain('8h 0m 0s');
            // 2.5 STT credits at 0.25 cr/s = 10s deducted from subscription quota in real time
            expect(bar.title).toContain('15m 10s');
            expect(bar.title).toContain('7h 44m 50s');
        } finally {
            page.close();
        }
    });

    it('shows a signed-in relay balance and applies LLM cost frames', async () => {
        const page = await createPageHarness({
            uiConfig: {
                relay_available: true,
                server_url: 'https://relay.example',
                mode: 'relay',
                logged_in: true,
            },
            localStorage: {
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay',
                    modeChosen: true,
                    token: 'relay-token',
                }),
            },
            balancePayload: {
                prepaid_balance: 100,
                price_per_second: 2,
                free: { pools: [] },
                subscriptions: [],
            },
        });
        try {
            expect(page.document.getElementById('balanceBar').hidden).toBe(false);
            expect(page.document.getElementById('balanceToggle').hidden).toBe(true);
            expect(page.document.getElementById('balanceValue').textContent).toBe('100');
            expect(page.fetchCalls.some(([url]) => (
                new URL(String(url), 'http://localhost/').pathname === '/account/balance'
            ))).toBe(true);

            page.document.getElementById('balanceOpenSettingsButton').click();
            expect(page.openedSettings()).toContain('account');

            await page.emitFrame({ type: 'session_connected' });
            await page.emitFrame({ type: 'llm_cost', credits: 1.25 });
            expect(page.document.getElementById('balanceValue').textContent).toBe('98');
            expect(page.document.getElementById('sessionValue').textContent).toContain('LLM 1.25');

            await page.emitFrame({ type: 'recognition_paused', paused: true });
        } finally {
            page.close();
        }
    });

    it('wires relay_billing_state, llm_cost breakdown, and relay_stream_ended end-to-end', async () => {
        const page = await createPageHarness({
            uiConfig: {
                relay_available: true,
                server_url: 'https://relay.example',
                mode: 'relay',
                logged_in: true,
            },
            localStorage: {
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay',
                    modeChosen: true,
                    token: 'relay-token',
                }),
            },
            balancePayload: {
                provider: 'soniox',
                prepaid_balance: 100,
                price_per_second: 1,
                free: { pools: [{ period: 'daily', remaining: 5, max_credits: 5 }] },
                subscriptions: [],
                llm_subscription: { pools: [{ period: 'daily', remaining: 10, max_credits: 10 }] },
                unsettled_session_ids: [],
            },
        });
        try {
            await page.emitFrame({
                type: 'session_connected',
                session_id: 'session_live_1',
                provider: 'soniox',
                billing_factor: 1,
            });
            await page.emitFrame({
                type: 'relay_billing_state',
                session_id: 'session_live_1',
                price_per_second: 1,
                stt_credits: 8,
                stt_free_credits: { daily: 5 },
                stt_subscription_credits: 0,
                stt_prepaid_credits: 3,
                llm_credits: 0,
                llm_prepaid_credits: 0,
                llm_subscription_credits: 0,
                final: false,
            });
            expect(page.document.getElementById('balanceValue').textContent).toBe('97');

            await page.emitFrame({
                type: 'llm_cost',
                credits: 4,
                session_id: 'session_live_1',
                prepaid_credits: 1.5,
                subscription_credits: 2.5,
            });
            expect(page.document.getElementById('balanceValue').textContent).toBe('95');

            await page.emitFrame({
                type: 'relay_stream_ended',
                session_id: 'session_live_1',
            });
            // Still holds 95 (floored from 95.5) until D1 confirms settlement
            expect(page.document.getElementById('balanceValue').textContent).toBe('95');
        } finally {
            page.close();
        }
    });

    it('renders compact dual Listen|Speak quota items on one line with divider and tier names in hover tooltip, and hides quota when neither provider has one', async () => {
        const providerSummaries = {
            soniox: {
                provider: 'soniox',
                price_per_second: 1,
                subscriptions: [],
                free: { pools: [{ period: 'daily', unlimited: false, max_credits: 100, remaining: 40 }] },
            },
            gemini: {
                provider: 'gemini',
                price_per_second: 0.25,
                subscriptions: [],
                free: { pools: [{ period: 'daily', unlimited: false, max_credits: 100, remaining: 100 }] },
            },
            qwen: { provider: 'qwen', price_per_second: 0.5, subscriptions: [], free: null },
            local: { provider: 'local', price_per_second: 0, subscriptions: [], free: null },
        };

        const dualPage = await createPageHarness({
            uiConfig: {
                provider: 'soniox',
                relay_available: true,
                server_url: 'https://relay.example',
                mode: 'relay',
                logged_in: true,
                feature_packs: { vrchat: true },
                speak: { config: { enabled: true, asr_provider: 'gemini' } },
            },
            featurePacks: { vrchat: true },
            localStorage: {
                'featurePacks.v1': JSON.stringify({ version: 1, confirmed: true, enabled: { vrchat: true } }),
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay',
                    modeChosen: true,
                    token: 'tok_dual',
                }),
            },
            balancePayload: {
                provider: 'soniox',
                prepaid_balance: 9197.19,
                price_per_second: 1,
                subscriptions: [],
                free: providerSummaries.soniox.free,
                provider_summaries: providerSummaries,
            },
        });
        try {
            const bar = dualPage.document.getElementById('balanceBar');
            expect(bar.classList.contains('is-dual-quota')).toBe(true);
            expect(dualPage.document.querySelector('#freePools .balance-label').textContent).toBe('Listen');
            expect(dualPage.document.querySelector('#freePools .balance-value').textContent).toBe('40s');
            expect(dualPage.document.querySelector('#subscriptionPools .balance-label').textContent).toBe('Speak');
            expect(dualPage.document.querySelector('#subscriptionPools .balance-value').textContent).toBe('6m 40s');
            expect(bar.title).toContain('Listen (Soniox) · Free tier');
            expect(bar.title).toContain('Speak (Gemini) · Free tier');
            expect(bar.title).toContain('──────────');
            expect(bar.title).toContain('0m 40s');
            expect(bar.title).toContain('6m 40s');
        } finally {
            dualPage.close();
        }

        const nonePage = await createPageHarness({
            uiConfig: {
                provider: 'local',
                relay_available: true,
                server_url: 'https://relay.example',
                mode: 'relay',
                logged_in: true,
                feature_packs: { vrchat: true },
                speak: { config: { enabled: true, asr_provider: 'qwen' } },
            },
            featurePacks: { vrchat: true },
            localStorage: {
                'featurePacks.v1': JSON.stringify({ version: 1, confirmed: true, enabled: { vrchat: true } }),
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay',
                    modeChosen: true,
                    token: 'tok_none',
                }),
            },
            balancePayload: {
                provider: 'local',
                prepaid_balance: 9197.19,
                price_per_second: 0,
                subscriptions: [],
                free: null,
                provider_summaries: providerSummaries,
            },
        });
        try {
            const bar = nonePage.document.getElementById('balanceBar');
            expect(bar.classList.contains('is-dual-quota')).toBe(false);
            expect(nonePage.document.querySelectorAll('#freePools .balance-item')).toHaveLength(0);
            expect(nonePage.document.querySelectorAll('#subscriptionPools .balance-item')).toHaveLength(0);
            expect(bar.title).not.toContain('Free tier');
        } finally {
            nonePage.close();
        }
    });

    it('explains double consumption when Listen and Speak share the same quota', async () => {
        const page = await createPageHarness({
            uiConfig: {
                provider: 'gemini',
                relay_available: true,
                server_url: 'https://relay.example',
                mode: 'relay',
                logged_in: true,
                feature_packs: { vrchat: true },
                speak: { config: { enabled: true, asr_provider: 'gemini' } },
            },
            featurePacks: { vrchat: true },
            localStorage: {
                'featurePacks.v1': JSON.stringify({ version: 1, confirmed: true, enabled: { vrchat: true } }),
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay', modeChosen: true, token: 'tok_shared_quota',
                }),
            },
            balancePayload: {
                provider: 'gemini',
                prepaid_balance: 7216,
                price_per_second: 0.25,
                subscriptions: [],
                free: { pools: [{ period: 'daily', unlimited: false, max_credits: 400, remaining: 287 }] },
            },
        });
        try {
            const title = page.document.getElementById('balanceBar').title;
            expect(title).toContain('Tier: Free tier (Gemini)');
            expect(title).toContain(
                'Two recognition streams are active at the same time; consumption is twice the single-stream rate.',
            );
        } finally {
            page.close();
        }
    });

    it('lists unused provider and LLM subscriptions at the bottom of the balance tooltip', async () => {
        const providerSummaries = {
            soniox: {
                provider: 'soniox',
                price_per_second: 1,
                subscriptions: [],
                free: { pools: [{ period: 'daily', unlimited: false, max_credits: 100, remaining: 40 }] },
            },
            gemini: {
                provider: 'gemini',
                price_per_second: 0.25,
                subscriptions: [{
                    subscription_id: 'sub_gemini',
                    plan_name: 'Gemini Medium Plan',
                    period: 'daily',
                    quota_credits: 7200,
                    remaining_credits: 6000,
                    expires_at: '2027-01-15T00:00:00Z',
                }],
                free: null,
            },
            qwen: { provider: 'qwen', price_per_second: 0.5, subscriptions: [], free: null },
            local: { provider: 'local', price_per_second: 0, subscriptions: [], free: null },
        };
        const page = await createPageHarness({
            uiConfig: {
                provider: 'soniox',
                relay_available: true,
                server_url: 'https://relay.example',
                mode: 'relay',
                logged_in: true,
                feature_packs: { vrchat: true },
                speak: { config: { enabled: true, asr_provider: 'qwen' } },
            },
            featurePacks: { vrchat: true },
            localStorage: {
                'featurePacks.v1': JSON.stringify({ version: 1, confirmed: true, enabled: { vrchat: true } }),
                'subtitleServer.v1': JSON.stringify({
                    mode: 'relay',
                    modeChosen: true,
                    token: 'tok_other_subs',
                }),
            },
            balancePayload: {
                provider: 'soniox',
                prepaid_balance: 100,
                price_per_second: 1,
                subscriptions: [],
                free: providerSummaries.soniox.free,
                provider_summaries: providerSummaries,
                llm_subscription: {
                    pools: [{
                        subscription_id: 'sub_llm',
                        plan_name: 'Monthly',
                        period: 'monthly',
                        used: 120,
                        max_credits: 3000,
                        remaining: 2880,
                        expires_at: '2027-01-15T00:00:00Z',
                    }],
                },
            },
        });
        try {
            const bar = page.document.getElementById('balanceBar');
            const title = bar.title;
            expect(title).toContain('Other subscriptions:');
            expect(title).toContain('Gemini · Gemini Medium Plan · Plan (day)');
            expect(title).toContain('Total: 8h 0m 0s');
            expect(title).toContain('Used: 1h 20m 0s');
            expect(title).toContain('Left: 6h 40m 0s');
            expect(title).toContain('LLM · Monthly · Plan (30d)');
            expect(title).toContain('Total: 3000');
            expect(title).toContain('Used: 120');
            expect(title).toContain('Left: 2880');
            // The other-subscriptions block is the last section, after the divider.
            expect(title.lastIndexOf('Other subscriptions:')).toBeGreaterThan(title.lastIndexOf('──────────'));
            // The active Soniox free quota is not repeated under other subscriptions.
            expect(title.indexOf('Soniox ·')).toBe(-1);
        } finally {
            page.close();
        }
    });
});
