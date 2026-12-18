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

            await page.emitFrame({ type: 'llm_cost', credits: 1.25 });
            await page.emitFrame({ type: 'speak_billing_state', stt_credits: 2.5, llm_credits: 0.5, total_credits: 3.0 });
            expect(bar.title).toContain('1.25');
            expect(bar.title).toContain('3.00');
            expect(bar.title).toContain('Gemini Medium Plan');
            expect(bar.title).toContain('8h 0m 0s');
            expect(bar.title).toContain('15m 0s');
            expect(bar.title).toContain('7h 45m 0s');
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
});
