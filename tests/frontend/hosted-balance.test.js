const { JSDOM } = require('jsdom');
const Hosted = require('../../static/js/hosted');
const HostedBalance = require('../../static/js/hosted-balance');

function response(data, { ok = true } = {}) {
    return { ok, json: vi.fn().mockResolvedValue(data) };
}

function balance(overrides = {}) {
    return {
        prepaid_balance: 100,
        price_per_second: 1,
        free: { pools: [] },
        subscriptions: [],
        ...overrides,
    };
}

function setup(overrides = {}) {
    const dom = new JSDOM(`<!doctype html><body>
        <div id="balanceBar" hidden>
            <span id="balanceLabel"></span><span id="balanceValue"></span>
            <span id="sessionLabel"></span><span id="sessionValue"></span>
            <div id="freePools"></div>
            <div id="subscriptionPools"></div>
            <div id="llmSubscriptionPools"></div>
            <div id="balanceActionItem" hidden></div>
            <button id="balanceOpenSettingsButton"></button>
        </div>
    </body>`, { url: 'http://localhost/' });
    const document = dom.window.document;
    const runtime = {
        connectionMode: 'relay',
        backendLoggedIn: true,
        hasToken: false,
        translationProvider: 'soniox',
        uiTranslationMode: 'one_way',
        translationUiMode: 'hybrid',
        sonioxNoTranslationFactor: 0.5,
        ...overrides.runtime,
    };
    let clock = overrides.now ?? 1000;
    let nextTimer = 1;
    const timers = new Map();
    const timeouts = new Map();
    const setInterval = vi.fn((callback, ms) => {
        const id = nextTimer++;
        timers.set(id, { callback, ms });
        return id;
    });
    const clearInterval = vi.fn((id) => timers.delete(id));
    const setTimeout = vi.fn((callback, ms) => {
        const id = nextTimer++;
        timeouts.set(id, { callback, ms });
        return id;
    });
    const clearTimeout = vi.fn((id) => timeouts.delete(id));
    const fetch = overrides.fetch || vi.fn().mockResolvedValue(response(balance()));
    const onAccountSectionChanged = vi.fn();
    const onAccountBalanceChanged = vi.fn();
    const onOpenSettings = vi.fn();
    const onPurchaseCredits = vi.fn();
    const controller = HostedBalance.create({
        Billing: Hosted.Billing,
        document,
        fetch,
        t: (key, vars) => vars
            ? `${key}:${vars.remaining ?? ''}/${vars.cap ?? ''}`
            : key,
        now: () => clock,
        balanceChannel: overrides.channel,
        settingsOnly: overrides.settingsOnly,
        setInterval,
        clearInterval,
        setTimeout,
        clearTimeout,
        getRuntimeState: () => runtime,
        onAccountSectionChanged,
        onAccountBalanceChanged,
        onOpenSettings,
        onPurchaseCredits,
        elements: {
            balanceBar: document.getElementById('balanceBar'),
            balanceActionItem: document.getElementById('balanceActionItem'),
            balanceOpenSettingsButton: document.getElementById('balanceOpenSettingsButton'),
        },
    });
    return {
        advance(ms) { clock += ms; },
        clearInterval,
        clearTimeout,
        controller,
        document,
        dom,
        fetch,
        onAccountBalanceChanged,
        onAccountSectionChanged,
        onOpenSettings,
        onPurchaseCredits,
        runtime,
        setInterval,
        setTimeout,
        timers,
        timeouts,
    };
}

describe('HostedBalance polling and fetching', () => {
    it('owns the settings-button listener across an idempotent lifecycle', () => {
        const page = setup();
        const button = page.document.getElementById('balanceOpenSettingsButton');

        expect(page.controller.init()).toBe(true);
        expect(page.controller.init()).toBe(false);
        button.click();
        expect(page.onOpenSettings).toHaveBeenCalledOnce();
        expect(page.onOpenSettings).toHaveBeenCalledWith({ forced: false });

        page.controller.destroy();
        button.click();
        expect(page.onOpenSettings).toHaveBeenCalledOnce();
        page.dom.window.close();
    });

    it('shows only signed-in relay balance and switches idle/active cadence', async () => {
        const page = setup();
        page.controller.updateBalanceBarVisibility();
        await Promise.resolve();
        expect(page.document.getElementById('balanceBar').hidden).toBe(false);
        expect(page.fetch).toHaveBeenCalledWith('/account/balance');
        expect(page.controller.getDebugState().balancePollIntervalMs).toBe(HostedBalance.IDLE_POLL_MS);

        page.controller.sessionCostResume();
        expect(page.controller.getDebugState().balanceIsMetering).toBe(true);
        expect(page.controller.getDebugState().balancePollIntervalMs).toBe(HostedBalance.ACTIVE_POLL_MS);
        expect([...page.timers.values()].some(({ ms }) => ms === 1000)).toBe(true);

        page.controller.sessionCostPause();
        expect(page.controller.getDebugState().balanceIsMetering).toBe(false);
        expect(page.controller.getDebugState().balancePollIntervalMs).toBe(HostedBalance.IDLE_POLL_MS);
        page.dom.window.close();
    });

    it('stops polling when mode or authentication no longer qualifies', () => {
        const page = setup();
        page.controller.updateBalanceBarVisibility();
        page.runtime.connectionMode = 'direct';
        page.controller.updateBalanceBarVisibility();
        expect(page.document.getElementById('balanceBar').hidden).toBe(true);
        expect(page.controller.getDebugState().balancePollIntervalMs).toBe(0);

        page.runtime.connectionMode = 'relay';
        page.runtime.backendLoggedIn = false;
        expect(page.controller.balanceBarShouldShow()).toBe(false);
        page.runtime.hasToken = true;
        expect(page.controller.balanceBarShouldShow()).toBe(true);
        page.dom.window.close();
    });

    it('supports forced provider previews and updates bonus metadata', async () => {
        const fetch = vi.fn().mockResolvedValue(response(balance({
            prepaid_balance: 25,
            first_redeem_bonus_credits: 50,
            first_redeem_bonus_eligible: true,
        })));
        const page = setup({ fetch, runtime: { connectionMode: 'direct', backendLoggedIn: false } });
        expect(await page.controller.fetchBalance({ provider: 'gemini', force: true })).toBe(true);
        expect(fetch).toHaveBeenCalledWith('/account/balance?provider=gemini');
        expect(page.controller.getFirstRedeemBonus()).toEqual({ credits: 50, eligible: true });
        expect(page.onAccountSectionChanged).toHaveBeenCalledOnce();
        expect(page.document.getElementById('balanceValue').textContent).toBe('25');
        page.dom.window.close();
    });

    it('ignores non-forced hidden fetches and transient failures', async () => {
        const fetch = vi.fn().mockRejectedValue(new Error('offline'));
        const page = setup({ fetch, runtime: { connectionMode: 'direct', backendLoggedIn: false } });
        await expect(page.controller.fetchBalance()).resolves.toBe(false);
        expect(fetch).not.toHaveBeenCalled();
        await expect(page.controller.fetchBalance({ force: true })).resolves.toBe(false);
        expect(fetch).toHaveBeenCalledOnce();
        page.dom.window.close();
    });

    it('checks another provider without replacing the displayed balance state', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 10 })))
            .mockResolvedValueOnce(response(balance({
                prepaid_balance: 0,
                free: { pools: [{ remaining: 5 }] },
            })));
        const page = setup({ fetch });
        await page.controller.fetchBalance({ force: true });
        const gemini = await page.controller.fetchProviderBalance('gemini');

        expect(gemini.free.pools[0].remaining).toBe(5);
        expect(page.controller.getLastBalanceData().prepaid_balance).toBe(10);
        expect(fetch).toHaveBeenLastCalledWith('/account/balance?provider=gemini');
        page.dom.window.close();
    });
});

describe('HostedBalance rendering and metering', () => {
    it('renders single-line subscription or free duration quota (paid replaces free) and exhausted action state', () => {
        const page = setup();
        // When an active subscription exists, it replaces the free tier in the single-line bar.
        page.controller.renderBalance(balance({
            prepaid_balance: 0,
            price_per_second: 0.25,
            free: {
                pools: [
                    { period: 'daily', remaining: 450, max_credits: 450 },
                ],
            },
            subscriptions: [
                { period: 'daily', remaining_credits: 7200, quota_credits: 7200 },
            ],
        }));
        expect(page.document.querySelectorAll('#freePools .balance-item')).toHaveLength(0);
        expect(page.document.querySelectorAll('#subscriptionPools .balance-item')).toHaveLength(1);
        expect(page.document.querySelector('#subscriptionPools .balance-value').textContent).toBe('8h 0m');
        expect(page.document.getElementById('balanceActionItem').hidden).toBe(true);

        // When unsubscribed, the free daily quota is rendered.
        page.controller.renderBalance(balance({
            prepaid_balance: 0,
            price_per_second: 0.25,
            free: {
                pools: [{ period: 'daily', remaining: 450, max_credits: 450 }],
            },
            subscriptions: [],
        }));
        expect(page.document.querySelectorAll('#freePools .balance-item')).toHaveLength(1);
        expect(page.document.querySelector('#freePools .balance-value').textContent).toBe('30m 0s');
        expect(page.document.querySelectorAll('#subscriptionPools .balance-item')).toHaveLength(0);

        page.controller.renderBalance(balance({ prepaid_balance: 0 }));
        expect(page.document.querySelectorAll('#subscriptionPools .balance-item')).toHaveLength(0);
        expect(page.document.getElementById('balanceActionItem').hidden).toBe(false);
        page.dom.window.close();
    });

    it('keeps LLM subscription pools out of the compact top bar while renderSubscriptionPools formats them for account panel', () => {
        const page = setup();
        const llmPools = [
            { period: 'daily', remaining: 7, max_credits: 10, plan_name: 'Monthly' },
            { period: 'monthly', unlimited: true },
        ];
        page.controller.renderBalance(balance({
            llm_subscription: { pools: llmPools },
        }));
        expect(page.document.querySelectorAll('#llmSubscriptionPools .balance-item')).toHaveLength(0);
        const accountBox = page.document.createElement('div');
        page.controller.renderSubscriptionPools(accountBox, llmPools, { detailed: true, llm: true });
        const rows = accountBox.querySelectorAll('.balance-item');
        expect(rows).toHaveLength(2);
        expect(rows[0].textContent).toContain('LLM');
        expect(rows[0].textContent).toContain('7/10');
        page.dom.window.close();
    });

    it('offers a top-up once the balance is under ten minutes, before it runs out', async () => {
        // 1 credit/sec: 2000 credits is 33 minutes left, 400 is under 7.
        const fetch = vi.fn()
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 2000, price_per_second: 1 })))
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 400, price_per_second: 1 })));
        const page = setup({ fetch, runtime: { creditsPurchaseUrl: 'https://pay.example/shop' } });
        const actionItem = page.document.getElementById('balanceActionItem');

        await page.controller.fetchBalance({ force: true });
        expect(actionItem.hidden).toBe(true);

        await page.controller.fetchBalance({ force: true });
        expect(actionItem.hidden).toBe(false);
        page.dom.window.close();
    });

    it('spends down into the low state mid-session without waiting for a poll', async () => {
        const fetch = vi.fn().mockResolvedValue(response(balance({ prepaid_balance: 700, price_per_second: 1 })));
        const page = setup({ fetch, runtime: { creditsPurchaseUrl: 'https://pay.example/shop' } });
        const actionItem = page.document.getElementById('balanceActionItem');

        await page.controller.fetchBalance({ force: true });
        expect(actionItem.hidden).toBe(true);

        // 200s of a 0.5x-rate session burns 100 credits, leaving under ten minutes.
        page.controller.sessionCostResume();
        page.advance(200_000);
        page.controller.renderBalanceView();
        expect(actionItem.hidden).toBe(false);
        page.dom.window.close();
    });

    it('sends the action straight to the shop, falling back to settings without one', async () => {
        const fetch = vi.fn().mockResolvedValue(response(balance({ prepaid_balance: 0, price_per_second: 1 })));
        const page = setup({ fetch, runtime: { creditsPurchaseUrl: 'https://pay.example/shop' } });
        const button = page.document.getElementById('balanceOpenSettingsButton');
        page.controller.init();
        await page.controller.fetchBalance({ force: true });

        expect(button.textContent).toBe('balance_topup_btn');
        button.dispatchEvent(new page.dom.window.Event('click'));
        expect(page.onPurchaseCredits).toHaveBeenCalledOnce();
        expect(page.onOpenSettings).not.toHaveBeenCalled();

        page.runtime.creditsPurchaseUrl = '';
        page.controller.renderBalanceView();
        expect(button.textContent).toBe('open_settings');
        button.dispatchEvent(new page.dom.window.Event('click'));
        expect(page.onOpenSettings).toHaveBeenCalledOnce();
        page.dom.window.close();
    });

    it('keeps the old baseline for a mid-session server drop and reanchors on top-up', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100, price_per_second: 1 })))
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 98, price_per_second: 1 })))
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 120, price_per_second: 1 })));
        const page = setup({ fetch });
        await page.controller.fetchBalance({ force: true });
        page.controller.sessionCostResume();
        page.advance(2000);
        await page.controller.fetchBalance({ force: true });
        expect(page.controller.getDebugState().balanceBaseline.prepaid_balance).toBe(100);
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(98);

        await page.controller.fetchBalance({ force: true });
        expect(page.controller.getDebugState().balanceBaseline.prepaid_balance).toBe(120);
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(120);
        page.dom.window.close();
    });

    it('reanchors when an unlimited subscription expires during a session', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(response(balance({
                prepaid_balance: 100,
                subscriptions: [{ remaining_credits: null, quota_credits: -1 }],
            })))
            .mockResolvedValueOnce(response(balance({
                prepaid_balance: 99,
                subscriptions: [],
            })));
        const page = setup({ fetch });
        await page.controller.fetchBalance({ force: true });
        page.controller.sessionCostResume();
        page.advance(2000);

        await page.controller.fetchBalance({ force: true });

        expect(page.controller.getDebugState().balanceBaseline.subscriptions).toEqual([]);
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(99);
        page.dom.window.close();
    });

    it('does not forgive estimated cost when a server poll returns the same total', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100 })))
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100 })));
        const page = setup({ fetch });
        await page.controller.fetchBalance({ force: true });
        page.controller.sessionCostResume();
        page.advance(2000);

        await page.controller.fetchBalance({ force: true });

        expect(page.controller.currentBalanceView().prepaid_balance).toBe(98);
        page.dom.window.close();
    });

    it('applies the Soniox STT-only factor and displays an LLM breakdown', async () => {
        const page = setup({
            fetch: vi.fn().mockResolvedValue(response(balance({
                prepaid_balance: 100,
                price_per_second: 2,
            }))),
            runtime: { uiTranslationMode: 'none', sonioxNoTranslationFactor: 0.5 },
        });
        await page.controller.fetchBalance({ force: true });
        page.controller.sessionCostResume();
        page.advance(2000);
        expect(page.controller.addLlmCost(1.25)).toBe(true);
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(96.75);
        expect(page.document.getElementById('sessionValue').textContent).toContain('LLM 1.25');
        expect(page.controller.addLlmCost(-1)).toBe(false);
        page.dom.window.close();
    });

    it('resets elapsed/LLM cost, reanchors, and refreshes the server value', async () => {
        const page = setup();
        page.controller.renderBalance(balance({ prepaid_balance: 50 }));
        page.controller.sessionCostResume();
        page.advance(1500);
        page.controller.addLlmCost(2);
        const before = page.fetch.mock.calls.length;
        page.controller.sessionCostReset();
        await Promise.resolve();

        expect(page.controller.getDebugState()).toMatchObject({
            sessionAccumMs: 0,
            sessionLlmCost: 0,
            sessionHadLlmCost: false,
            balanceIsMetering: false,
        });
        expect(page.fetch.mock.calls.length).toBeGreaterThan(before);
        page.dom.window.close();
    });

    it('does not start a session meter outside relay mode and destroys timers', () => {
        const page = setup({ runtime: { connectionMode: 'direct' } });
        page.controller.sessionCostResume();
        expect(page.controller.getDebugState().balanceIsMetering).toBe(false);

        page.runtime.connectionMode = 'relay';
        page.controller.updateBalanceBarVisibility();
        page.controller.sessionCostResume();
        page.controller.destroy();
        expect(page.timers.size).toBe(0);
        page.dom.window.close();
    });
});

describe('HostedBalance anti-flicker & server-synchronized accounting', () => {
    it('stays monotonic across continuous active polls without bouncing back', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100, price_per_second: 1, unsettled_session_ids: [] })))
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100, price_per_second: 1, unsettled_session_ids: ['session_1'] })))
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100, price_per_second: 1, unsettled_session_ids: ['session_1'] })));
        const page = setup({ fetch });
        await page.controller.fetchBalance({ force: true });
        page.controller.sessionCostResume({ type: 'session_connected', session_id: 'session_1', provider: 'soniox', billing_factor: 1 });

        page.advance(10_000);
        await page.controller.fetchBalance({ force: true });
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(90);

        page.advance(15_000);
        await page.controller.fetchBalance({ force: true });
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(75);
        expect(page.document.getElementById('balanceValue').textContent).toBe('75');
        page.dom.window.close();
    });

    it('handles silence sleep and wake cleanly without double deduction or bounce', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100, price_per_second: 1, unsettled_session_ids: [] })))
            // Poll right after sleep before D1 finalize commits
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100, price_per_second: 1, unsettled_session_ids: ['session_1'] })))
            // Poll after wake & after session_1 finalized in D1
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 70, price_per_second: 1, unsettled_session_ids: ['session_2'] })));
        const page = setup({ fetch });
        await page.controller.fetchBalance({ force: true });
        page.controller.sessionCostResume({ type: 'session_connected', session_id: 'session_1', provider: 'soniox', billing_factor: 1 });
        page.advance(30_000);
        page.controller.sessionCostPause({ type: 'session_idle', session_id: 'session_1' });
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(70);

        // Stale D1 before finalize: still 70, no bounce to 100
        await page.controller.fetchBalance({ force: true });
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(70);

        // Wake into session_2 and run 10s
        page.advance(2_000);
        page.controller.sessionCostResume({ type: 'session_connected', session_id: 'session_2', provider: 'soniox', billing_factor: 1 });
        page.advance(10_000);
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(60);

        // Now D1 has settled session_1 (70) while session_2 (10) is still active -> still 60!
        await page.controller.fetchBalance({ force: true });
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(60);
        expect(page.document.getElementById('sessionValue').textContent).toBe('40');
        page.dom.window.close();
    });

    it('coalesces settlement hints for short remote sessions between two sync ticks', async () => {
        const page = setup({ fetch: vi.fn().mockResolvedValue(response(balance({
            prepaid_balance: 95, unsettled_session_ids: ['mine'],
        }))) });
        const c = page.controller;
        c.renderBalance(balance({ unsettled_session_ids: ['mine'] }));
        c.sessionCostResume({ session_id: 'mine' });
        const frame = { session_id: 'mine', peer_usage: [], settled_session_id: 'remote' };
        c.handleRelayBillingState(frame);
        c.handleRelayBillingState(frame);
        expect(page.timeouts.size).toBe(1);
        expect(page.fetch).not.toHaveBeenCalled();
        const retry = [...page.timeouts.values()][0];
        page.timeouts.clear();
        retry.callback();
        await Promise.resolve();
        await Promise.resolve();
        expect(c.currentBalanceView().prepaid_balance).toBe(95);
        c.handleRelayBillingState(frame);
        expect(page.timeouts.size).toBe(0);
        expect(page.fetch).toHaveBeenCalledTimes(1);
        page.dom.window.close();
    });

    it('deduplicates peer reports, promotes local sockets and reconciles a remote close', async () => {
        const page = setup({ fetch: vi.fn().mockResolvedValue(response(balance({
            prepaid_balance: 93, unsettled_session_ids: ['mine', 'mic'],
        }))) });
        const c = page.controller;
        c.renderBalance(balance({ unsettled_session_ids: ['mine', 'other', 'mic'] }));
        c.sessionCostResume({ session_id: 'mine' });
        const peer = { session_id: 'other', provider: 'soniox', stt_prepaid_credits: 5,
            llm_credits: 2, llm_prepaid_credits: 2 };
        const sync = { session_id: 'mine', stt_credits: 3, stt_prepaid_credits: 3,
            peer_usage: [peer, { ...peer, session_id: 'mic' }] };
        c.handleRelayBillingState(sync);
        c.handleRelayBillingState(sync);
        expect(c.currentBalanceView().prepaid_balance).toBe(83);
        c.handleSpeakBillingState({ session_id: 'mic', provider: 'qwen', stream: {
            stt_credits: 1, stt_prepaid_credits: 1, peer_usage: [peer] } });
        expect(c.currentBalanceView().prepaid_balance).toBe(89);
        expect(page.fetch).not.toHaveBeenCalled();
        c.handleSpeakBillingState({ session_id: 'mic', provider: 'qwen', stream: {
            stt_credits: 1, stt_prepaid_credits: 1, peer_usage: [] } });
        expect(page.timeouts.size).toBe(1);
        expect(c.currentBalanceView().prepaid_balance).toBe(89);
        await c.fetchBalance();
        expect(c.currentBalanceView().prepaid_balance).toBe(89);
        expect(page.timeouts.size).toBe(0);
        page.dom.window.close();
    });

    it('defers a poll that spans the close even when its snapshot already includes the debit', async () => {
        let resolve;
        const fetch = vi.fn().mockReturnValueOnce(new Promise(done => { resolve = done; }));
        const page = setup({ fetch });
        const c = page.controller;
        c.renderBalance(balance({ unsettled_session_ids: ['one'] }));
        c.sessionCostResume({ session_id: 'one' });
        const poll = c.fetchBalance();
        page.advance(5000);
        c.handleRelayStreamEnded({ session_id: 'one' });
        const settled = balance({ prepaid_balance: 95, unsettled_session_ids: [] });
        resolve(response(settled));
        await poll;
        expect(c.currentBalanceView().prepaid_balance).toBe(95);
        expect(page.timeouts.size).toBe(1);
        c.renderBalance(settled);
        expect(c.getDebugState().trackedStreamCount).toBe(0);
        expect(c.currentBalanceView().prepaid_balance).toBe(95);
        page.dom.window.close();
    });

    it('releases closed streams on legacy servers after the settlement grace period', () => {
        const page = setup();
        const c = page.controller;
        c.renderBalance(balance());
        c.sessionCostResume({ session_id: 'one' });
        page.advance(3000);
        c.handleRelayStreamEnded({ session_id: 'one' });
        c.renderBalance(balance({ prepaid_balance: 97 }));
        expect(c.currentBalanceView().prepaid_balance).toBe(97);
        page.advance(HostedBalance.LEGACY_SETTLE_GRACE_MS);
        c.renderBalance(balance({ prepaid_balance: 97 }));
        expect(c.getDebugState().trackedStreamCount).toBe(0);
        expect(c.currentBalanceView().prepaid_balance).toBe(97);
        page.dom.window.close();
    });

    it('counts a delayed LLM event only once even if the cumulative sync arrived first', () => {
        const page = setup();
        const c = page.controller;
        c.renderBalance(balance({ unsettled_session_ids: ['one'] }));
        c.sessionCostResume({ session_id: 'one' });
        c.handleRelayBillingState({ session_id: 'one', llm_credits: 2, llm_prepaid_credits: 2 });
        c.addLlmCost(2, { sessionId: 'one', prepaidCredits: 2, subscriptionCredits: 0 });
        expect(c.getDebugState().sessionLlmCost).toBe(2);
        expect(c.currentBalanceView().prepaid_balance).toBe(98);
        c.sessionCostReset();
        c.addLlmCost(1, { sessionId: 'one', prepaidCredits: 1, subscriptionCredits: 0 });
        expect(c.getDebugState().sessionLlmCost).toBe(0);
        expect(c.currentBalanceView().prepaid_balance).toBe(97);
        page.dom.window.close();
    });

    it('freezes the tail since the last sync across restart and accepts a late final exactly once', () => {
        const page = setup();
        const c = page.controller;
        c.renderBalance(balance({ unsettled_session_ids: ['one'] }));
        c.sessionCostResume({ session_id: 'one' });
        const sync = { session_id: 'one', price_per_second: 0.67, stt_credits: 10, stt_prepaid_credits: 10 };
        c.handleRelayBillingState(sync);
        page.advance(5000);
        const before = c.currentBalanceView().prepaid_balance;
        expect(before).toBeCloseTo(86.65);
        c.sessionCostReset();
        expect(c.currentBalanceView().prepaid_balance).toBe(before);
        page.advance(2000);
        c.sessionCostResume({ session_id: 'two' });
        expect(c.handleRelayBillingState(sync)).toBe(false);
        c.renderBalance(balance({ unsettled_session_ids: ['one', 'two'] }));
        expect(c.currentBalanceView().prepaid_balance).toBe(before);
        const final = { ...sync, final: true, stt_credits: 13.5, stt_prepaid_credits: 13.5 };
        c.handleRelayBillingState(final);
        page.advance(3000);
        expect(c.currentBalanceView().prepaid_balance).toBeCloseTo(83.5);
        c.renderBalance(balance({ prepaid_balance: 86.5, unsettled_session_ids: ['two'] }));
        expect(c.handleRelayBillingState(final)).toBe(false);
        expect(c.currentBalanceView().prepaid_balance).toBeCloseTo(83.5);
        page.dom.window.close();
    });

    it('meters Speak audio and LLM per socket through idle, Listen reset, polling and settlement', () => {
        const page = setup();
        const c = page.controller;
        const snapshot = (remaining, ids, prepaid = 100) => balance({
            provider: 'soniox', prepaid_balance: prepaid, unsettled_session_ids: ids,
            provider_summaries: { qwen: { price_per_second: 0.5,
                subscriptions: [{ period: 'daily', remaining_credits: remaining, quota_credits: 10 }] } },
        });
        const speak = (id, stream) => c.handleSpeakBillingState({
            session_id: id, provider: 'qwen', billing_run: 1, stream,
        });
        const remaining = () => c.currentBalanceView().provider_summaries.qwen.subscriptions[0].remaining_credits;
        c.renderBalance(snapshot(10, []));
        speak('a', { type: 'local.progress', sent_seconds: 4 });
        expect(remaining()).toBe(8);
        page.advance(45000);
        c.renderBalance(snapshot(10, ['a']));
        expect(remaining()).toBe(8);
        speak('a', { stt_credits: 2, stt_subscription_credits: 2, price_per_second: 0.5,
            sent_seconds: 4, llm_credits: 0 });
        speak('a', { type: 'local.llm', credits: 1, prepaid_credits: 1, subscription_credits: 0 });
        c.sessionCostReset();
        speak('a', { type: 'local.progress', sent_seconds: 6 });
        expect(remaining()).toBe(7);
        expect(c.currentBalanceView().prepaid_balance).toBe(99);
        speak('a', { stt_credits: 3, stt_subscription_credits: 3, price_per_second: 0.5,
            sent_seconds: 6, llm_credits: 1, llm_prepaid_credits: 1, final: true });
        speak('b', { type: 'local.progress', sent_seconds: 2 });
        expect(remaining()).toBe(6);
        c.renderBalance(snapshot(7, ['b'], 99));
        expect(remaining()).toBe(6);
        expect(c.currentBalanceView().prepaid_balance).toBe(99);
        expect(c.getDebugState().speakSessionTotalCost).toBe(5);
        page.dom.window.close();
    });

    it('keeps Gemini Speak ticking across Listen pause and retries a failed settlement read', async () => {
        const fetch = vi.fn().mockRejectedValueOnce(new Error('offline'))
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 97, unsettled_session_ids: [] })));
        const page = setup({ fetch });
        const c = page.controller;
        c.renderBalance(balance({ unsettled_session_ids: ['mic'] }));
        const speak = (stream) => c.handleSpeakBillingState({ provider: 'gemini', session_id: 'mic', stream });
        speak({ price_per_second: 0.25, stt_credits: 1, stt_prepaid_credits: 1 });
        c.sessionCostPause({ type: 'recognition_paused' });
        page.advance(8000);
        expect(c.currentBalanceView().prepaid_balance).toBe(97);
        speak({ type: 'local.progress', closed: true });
        for (let i = 0; i < 2; i++) {
            const timer = [...page.timeouts.values()][0];
            page.timeouts.clear();
            timer.callback();
            await Promise.resolve();
            await Promise.resolve();
            expect(c.currentBalanceView().prepaid_balance).toBe(97);
        }
        expect(c.getDebugState().trackedStreamCount).toBe(0);
        page.dom.window.close();
    });

    it('shares live estimates with Settings and coalesces concurrent automatic reads', async () => {
        const main = {}, settings = {};
        main.postMessage = data => settings.onmessage({ data });
        settings.postMessage = data => main.onmessage({ data });
        const page = setup({ channel: main });
        const panel = setup({ channel: settings, settingsOnly: true });
        page.controller.renderBalance(balance({ unsettled_session_ids: ['one'] }));
        page.controller.sessionCostResume({ session_id: 'one' });
        page.advance(10000);
        panel.controller.showAccountBalance(true);
        await page.controller.fetchBalance();
        expect(page.fetch).toHaveBeenCalledTimes(1);
        expect(panel.fetch).not.toHaveBeenCalled();
        expect(panel.controller.currentBalanceView().prepaid_balance).toBe(90);
        page.advance(1000);
        page.controller.renderBalanceView();
        expect(panel.controller.currentBalanceView().prepaid_balance).toBe(89);
        panel.controller.showAccountBalance(false);
        page.dom.window.close();
        panel.dom.window.close();
    });

    it('tracks rollover warmup overlap and authoritative billing.state frames cleanly', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100, price_per_second: 1, unsettled_session_ids: [] })))
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 75, price_per_second: 1, unsettled_session_ids: ['session_2'] })));
        const page = setup({ fetch });
        await page.controller.fetchBalance({ force: true });
        page.controller.sessionCostResume({ type: 'session_connected', session_id: 'session_1', provider: 'soniox', billing_factor: 1 });
        page.advance(20_000);
        // Warmup stream opens and overlaps 5 seconds with session_1
        page.controller.handleRelayStreamStarted({ session_id: 'session_2', provider: 'soniox', billing_factor: 1, warmup: true });
        page.advance(5_000);
        // 25s on session_1 + 5s on session_2 = 30 credits spent -> 70 left
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(70);

        page.controller.handleRelayBillingState({
            session_id: 'session_1',
            price_per_second: 1,
            stt_credits: 25,
            stt_prepaid_credits: 25,
            final: true,
        });
        page.controller.handleRelayStreamEnded({ session_id: 'session_1' });
        page.advance(5_000);
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(65);

        // D1 settles session_1 (100 - 25 = 75) while session_2 (10) remains unsettled -> still 65
        await page.controller.fetchBalance({ force: true });
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(65);
        expect(page.controller.getDebugState().trackedStreamCount).toBe(1);
        page.dom.window.close();
    });

    it('prevents stop/reset bounce during finalize race on both new and legacy servers', async () => {
        // New server with unsettled_session_ids
        const fetchNew = vi.fn()
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100, price_per_second: 1, unsettled_session_ids: [] })))
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100, price_per_second: 1, unsettled_session_ids: ['session_1'] })))
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 70, price_per_second: 1, unsettled_session_ids: [] })));
        const newPage = setup({ fetch: fetchNew });
        await newPage.controller.fetchBalance({ force: true });
        newPage.controller.sessionCostResume({ type: 'session_connected', session_id: 'session_1', provider: 'soniox', billing_factor: 1 });
        newPage.advance(30_000);
        expect(newPage.controller.currentBalanceView().prepaid_balance).toBe(70);

        newPage.controller.sessionCostReset();
        // Immediate render stays at 70 (no bounce to 100), session counter resets to 0
        expect(newPage.document.getElementById('sessionValue').textContent).toBe('0');
        expect(newPage.controller.currentBalanceView().prepaid_balance).toBe(70);
        // Skip the known-stale pre-close request. The first retry is still unsettled.
        expect(fetchNew).toHaveBeenCalledTimes(1);
        const firstRetry = [...newPage.timeouts.values()][0];
        newPage.timeouts.clear();
        firstRetry.callback();
        await Promise.resolve();
        await Promise.resolve();
        expect(newPage.controller.currentBalanceView().prepaid_balance).toBe(70);
        expect(newPage.timeouts.size).toBe(1);

        // Settlement retry fires and receives settled D1 (70, unsettled: [])
        const retry = [...newPage.timeouts.values()][0];
        newPage.timeouts.clear();
        retry.callback();
        await Promise.resolve();
        await Promise.resolve();
        expect(newPage.controller.currentBalanceView().prepaid_balance).toBe(70);
        expect(newPage.controller.getDebugState().trackedStreamCount).toBe(0);
        newPage.dom.window.close();

        // Legacy server without unsettled_session_ids
        const fetchOld = vi.fn()
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100, price_per_second: 1 })))
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100, price_per_second: 1 })))
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 70, price_per_second: 1 })));
        const oldPage = setup({ fetch: fetchOld });
        await oldPage.controller.fetchBalance({ force: true });
        oldPage.controller.sessionCostResume();
        oldPage.advance(30_000);
        oldPage.controller.sessionCostReset();
        expect(oldPage.controller.currentBalanceView().prepaid_balance).toBe(70);
        await Promise.resolve();
        await Promise.resolve();
        // Stale 100 held cleanly during finalize grace window
        expect(oldPage.controller.currentBalanceView().prepaid_balance).toBe(70);
        expect(oldPage.controller.getDebugState().hasLegacyPendingHold).toBe(true);
        const oldRetry = [...oldPage.timeouts.values()][0];
        oldPage.timeouts.clear();
        oldRetry.callback();
        await Promise.resolve();
        await Promise.resolve();
        expect(oldPage.controller.currentBalanceView().prepaid_balance).toBe(70);
        expect(oldPage.controller.getDebugState().hasLegacyPendingHold).toBe(false);
        oldPage.dom.window.close();
    });

    it('keeps local-mode LLM spend deducted across active polls and uses exact server split', async () => {
        const localBalance = () => balance({
            provider: 'local',
            prepaid_balance: 50,
            price_per_second: 0,
            llm_subscription: { pools: [{ period: 'daily', remaining: 10, max_credits: 10 }] },
        });
        const fetch = vi.fn()
            .mockResolvedValueOnce(response(localBalance()))
            .mockResolvedValueOnce(response(localBalance()));
        const page = setup({
            fetch,
            runtime: { translationProvider: 'local' },
        });
        await page.controller.fetchBalance({ force: true });
        page.controller.sessionCostResume();
        page.controller.addLlmCost(3, { prepaidCredits: 0, subscriptionCredits: 3 });
        page.controller.addLlmCost(8.5, { prepaidCredits: 1.5, subscriptionCredits: 7 });

        expect(page.controller.currentBalanceView().llm_subscription.pools[0].remaining).toBe(0);
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(48.5);

        // Active poll returns stale D1 snapshot; local mode must NOT wipe out LLM spend!
        await page.controller.fetchBalance({ force: true });
        expect(page.controller.currentBalanceView().llm_subscription.pools[0].remaining).toBe(0);
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(48.5);
        page.dom.window.close();
    });

    it('accrues STT piecewise across mid-session mode/rate switches without retroactive jumps', async () => {
        const fetch = vi.fn().mockResolvedValue(response(balance({
            prepaid_balance: 100,
            price_per_second: 1,
        })));
        const page = setup({
            fetch,
            runtime: {
                translationProvider: 'soniox',
                uiTranslationMode: 'one_way',
                translationUiMode: 'hybrid',
                sonioxNoTranslationFactor: 0.5,
            },
        });
        await page.controller.fetchBalance({ force: true });
        page.controller.sessionCostResume();
        // 60s at 1.0/s => 60 spent, 40 left
        page.advance(60_000);
        page.controller.renderBalanceView();
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(40);

        // Switch to accurate (0.5/s): historical 60 MUST NOT shrink to 30
        page.runtime.translationUiMode = 'accurate';
        page.controller.renderBalanceView();
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(40);

        // 20s more at 0.5/s => +10 => 70 spent, 30 left
        page.advance(20_000);
        page.controller.renderBalanceView();
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(30);
        expect(page.document.getElementById('sessionValue').textContent).toBe('70');

        // Switch back to hybrid (1.0/s), 10s more => +10 => 80 spent, 20 left
        page.runtime.translationUiMode = 'hybrid';
        page.controller.renderBalanceView();
        page.advance(10_000);
        page.controller.renderBalanceView();
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(20);
        page.dom.window.close();
    });

    it('applies mid-session top-ups without forgiving active unsettled stream spend', async () => {
        const fetch = vi.fn()
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 100, price_per_second: 1, unsettled_session_ids: [] })))
            // User tops up +50 while session_1 (30 spent) is still running and unsettled in D1
            .mockResolvedValueOnce(response(balance({ prepaid_balance: 150, price_per_second: 1, unsettled_session_ids: ['session_1'] })));
        const page = setup({ fetch });
        await page.controller.fetchBalance({ force: true });
        page.controller.sessionCostResume({ type: 'session_connected', session_id: 'session_1', provider: 'soniox', billing_factor: 1 });
        page.advance(30_000);
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(70);

        await page.controller.fetchBalance({ force: true });
        // 150 (D1 after top-up) - 30 (active unsettled session_1) = 120 (never bounces to 150!)
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(120);
        page.dom.window.close();
    });

    it('drops out-of-order stale fetchBalance responses and protects active metering from settings provider preview', async () => {
        let resolveFirst;
        let resolveSecond;
        const firstPromise = new Promise((resolve) => { resolveFirst = resolve; });
        const secondPromise = new Promise((resolve) => { resolveSecond = resolve; });
        const fetch = vi.fn()
            .mockReturnValueOnce(firstPromise)
            .mockReturnValueOnce(secondPromise)
            .mockResolvedValueOnce(response(balance({ provider: 'gemini', prepaid_balance: 150, price_per_second: 0.25 })));
        const page = setup({ fetch, runtime: { translationProvider: 'soniox' } });

        const req1 = page.controller.fetchBalance({ force: true });
        const req2 = page.controller.fetchBalance({ force: true });

        resolveSecond(response(balance({ provider: 'soniox', prepaid_balance: 150, price_per_second: 1 })));
        expect(await req2).toBe(true);
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(150);

        resolveFirst(response(balance({ provider: 'soniox', prepaid_balance: 100, price_per_second: 1 })));
        expect(await req1).toBe(false);
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(150);

        // Start metering Soniox, then preview Gemini in Settings -> Soniox rate & baseline stay intact
        page.controller.sessionCostResume({ type: 'session_connected', session_id: 'session_s', provider: 'soniox', billing_factor: 1 });
        page.advance(10_000);
        await page.controller.fetchBalance({ provider: 'gemini', force: true });
        expect(page.controller.getDebugState().pricePerSecond).toBe(1);
        expect(page.controller.currentBalanceView().prepaid_balance).toBe(140);
        page.dom.window.close();
    });

    it('reuses pool DOM nodes in place across 1s ticks instead of rebuilding innerHTML', async () => {
        const page = setup({
            fetch: vi.fn().mockResolvedValue(response(balance({
                prepaid_balance: 100,
                price_per_second: 0.25,
                subscriptions: [{ period: 'daily', remaining_credits: 900, quota_credits: 7200 }],
            }))),
        });
        await page.controller.fetchBalance({ force: true });
        const subNode = page.document.querySelector('#subscriptionPools .balance-item');
        expect(subNode.querySelector('.balance-value').textContent).toBe('1h 0m');

        page.controller.sessionCostResume();
        page.advance(120_000);
        page.controller.renderBalanceView();

        expect(page.document.querySelector('#subscriptionPools .balance-item')).toBe(subNode);
        expect(subNode.querySelector('.balance-value').textContent).toBe('58m 0s');
        page.dom.window.close();
    });

    it('passes the localized daily reset time to balance_tooltip_daily_reset', async () => {
        const tCalls = [];
        const dom = new JSDOM(`<!doctype html><body>
            <div id="balanceBar" hidden>
                <span id="balanceLabel"></span><span id="balanceValue"></span>
                <span id="sessionLabel"></span><span id="sessionValue"></span>
                <div id="freePools"></div>
                <div id="subscriptionPools"></div>
                <div id="llmSubscriptionPools"></div>
                <div id="balanceActionItem" hidden></div>
                <button id="balanceOpenSettingsButton"></button>
            </div>
        </body>`, { url: 'http://localhost/' });
        const document = dom.window.document;
        const expectedTime = Hosted.Billing.formatDailyResetTime({
            nowMs: Date.UTC(2026, 11, 21, 18, 30, 0),
            hour12: true,
        });
        const controller = HostedBalance.create({
            Billing: Hosted.Billing,
            document,
            fetch: vi.fn().mockResolvedValue(response(balance({
                prepaid_balance: 100,
                price_per_second: 0.25,
                subscriptions: [{ period: 'daily', remaining_credits: 900, quota_credits: 7200 }],
            }))),
            t: (key, vars) => {
                if (key === 'balance_tooltip_daily_reset') {
                    tCalls.push({ key, vars });
                    return `RESET:${vars && vars.time}`;
                }
                return key;
            },
            now: () => Date.UTC(2026, 11, 21, 18, 30, 0),
            setInterval: vi.fn(() => 1),
            clearInterval: vi.fn(),
            setTimeout: vi.fn(() => 1),
            clearTimeout: vi.fn(),
            getRuntimeState: () => ({
                connectionMode: 'relay',
                backendLoggedIn: true,
                hasToken: false,
                translationProvider: 'gemini',
                uiTranslationMode: 'one_way',
                translationUiMode: 'fast',
                sonioxNoTranslationFactor: 1,
                systemHour12: true,
            }),
            elements: {
                balanceBar: document.getElementById('balanceBar'),
                balanceActionItem: document.getElementById('balanceActionItem'),
                balanceOpenSettingsButton: document.getElementById('balanceOpenSettingsButton'),
            },
        });
        await controller.fetchBalance({ force: true });
        expect(tCalls.length).toBeGreaterThan(0);
        for (const call of tCalls) {
            expect(call).toEqual({ key: 'balance_tooltip_daily_reset', vars: { time: expectedTime } });
        }
        expect(document.getElementById('balanceBar').title).toContain(`RESET:${expectedTime}`);
        dom.window.close();
    });

    it('excludes subscription-covered STT and LLM credits from tooltip Listen/Speak session usage', async () => {
        const formatTooltip = (key, vars) => {
            if (key === 'balance_tooltip_listen') return `LISTEN:${vars.cost}`;
            if (key === 'balance_tooltip_speak') return `SPEAK:${vars.cost}`;
            return key;
        };
        const dom = new JSDOM(`<!doctype html><body>
            <div id="balanceBar" hidden>
                <span id="balanceLabel"></span><span id="balanceValue"></span>
                <span id="sessionLabel"></span><span id="sessionValue"></span>
                <div id="freePools"></div>
                <div id="subscriptionPools"></div>
                <div id="llmSubscriptionPools"></div>
                <div id="balanceActionItem" hidden></div>
                <button id="balanceOpenSettingsButton"></button>
            </div>
        </body>`, { url: 'http://localhost/' });
        const document = dom.window.document;
        let clock = 1000;
        const runtime = {
            connectionMode: 'relay',
            backendLoggedIn: true,
            hasToken: false,
            translationProvider: 'gemini',
            speakProvider: 'gemini',
            vrchatPackEnabled: true,
            uiTranslationMode: 'one_way',
            translationUiMode: 'fast',
            sonioxNoTranslationFactor: 1,
        };
        const controller = HostedBalance.create({
            Billing: Hosted.Billing,
            document,
            fetch: vi.fn(),
            t: formatTooltip,
            now: () => clock,
            setInterval: vi.fn(() => 1),
            clearInterval: vi.fn(),
            setTimeout: vi.fn(() => 1),
            clearTimeout: vi.fn(),
            getRuntimeState: () => runtime,
            elements: {
                balanceBar: document.getElementById('balanceBar'),
                balanceActionItem: document.getElementById('balanceActionItem'),
                balanceOpenSettingsButton: document.getElementById('balanceOpenSettingsButton'),
            },
        });
        const bar = document.getElementById('balanceBar');
        const snapshot = (remaining, ids, llmRemaining = 5, prepaid = 100) => balance({
            provider: 'gemini',
            prepaid_balance: prepaid,
            price_per_second: 1,
            subscriptions: [{ period: 'daily', remaining_credits: remaining, quota_credits: 20 }],
            llm_subscription: { pools: [{ period: 'daily', remaining: llmRemaining, max_credits: 10 }] },
            unsettled_session_ids: ids,
        });

        controller.renderBalance(snapshot(10, [], 5, 100));
        // Before the first billing.state frame, local estimate is absorbed by the 10-credit sub.
        controller.sessionCostResume({ session_id: 'listen_1', provider: 'gemini', billing_factor: 1 });
        clock += 4000;
        controller.renderBalanceView();
        expect(bar.title).toContain('LISTEN:0');
        expect(controller.currentBalanceView().subscriptions[0].remaining_credits).toBe(6);

        // Authoritative sync reports 4 sub credits; extra tick stays at 0 while sub has quota left.
        controller.handleRelayBillingState({
            session_id: 'listen_1',
            provider: 'gemini',
            price_per_second: 1,
            stt_credits: 4,
            stt_subscription_credits: 4,
            stt_prepaid_credits: 0,
        });
        clock += 2000;
        controller.renderBalanceView();
        expect(bar.title).toContain('LISTEN:0');

        // Speak shares the same Gemini subscription: after 3s more, listen_1 is at 9 (4 synced + 5 extra)
        // and speak_1 is at 3 (total 12 vs 10 sub) -> listen_1 absorbs the remaining 6, speak_1 overflows 2.
        controller.handleSpeakBillingState({
            session_id: 'speak_1',
            provider: 'gemini',
            billing_run: 1,
            stream: { type: 'session_connected' },
        });
        clock += 3000;
        controller.renderBalanceView();
        expect(bar.title).toContain('LISTEN:0');
        expect(bar.title).toContain('SPEAK:2.00');

        // Authoritative split on listen_1 + LLM split (3 sub + 1.5 prepaid): only prepaid LLM shows.
        controller.handleRelayBillingState({
            session_id: 'listen_1',
            provider: 'gemini',
            price_per_second: 1,
            stt_credits: 6,
            stt_subscription_credits: 6,
            stt_prepaid_credits: 0,
            llm_credits: 4.5,
            llm_subscription_credits: 3,
            llm_prepaid_credits: 1.5,
            final: true,
        });
        controller.handleSpeakBillingState({
            session_id: 'speak_1',
            provider: 'gemini',
            billing_run: 1,
            stream: {
                price_per_second: 1,
                stt_credits: 5,
                stt_subscription_credits: 4,
                stt_prepaid_credits: 1,
                llm_credits: 2,
                llm_subscription_credits: 2,
                llm_prepaid_credits: 0,
                final: true,
            },
        });
        expect(bar.title).toContain('LISTEN:1.50');
        expect(bar.title).toContain('SPEAK:1.00');
        expect(controller.getDebugState().speakSessionTotalCost).toBe(7);

        // Once settled in D1, displayed non-sub totals must stay stable (no jump when remaining drops).
        controller.renderBalance(snapshot(0, [], 0, 97.5));
        expect(bar.title).toContain('LISTEN:1.50');
        expect(bar.title).toContain('SPEAK:1.00');

        // Reset clears Listen only.
        controller.sessionCostReset();
        expect(bar.title).toContain('LISTEN:0');
        expect(bar.title).toContain('SPEAK:1.00');
        dom.window.close();
    });

    it('keeps legacy subscription-covered LLM and STT excluded across polls and excludes free-tier STT', async () => {
        const formatTooltip = (key, vars) => (key === 'balance_tooltip_listen' ? `LISTEN:${vars.cost}` : key);
        const dom = new JSDOM(`<!doctype html><body>
            <div id="balanceBar" hidden>
                <span id="balanceLabel"></span><span id="balanceValue"></span>
                <span id="sessionLabel"></span><span id="sessionValue"></span>
                <div id="freePools"></div>
                <div id="subscriptionPools"></div>
                <div id="llmSubscriptionPools"></div>
                <div id="balanceActionItem" hidden></div>
                <button id="balanceOpenSettingsButton"></button>
            </div>
        </body>`, { url: 'http://localhost/' });
        const document = dom.window.document;
        let clock = 1000;
        const controller = HostedBalance.create({
            Billing: Hosted.Billing,
            document,
            fetch: vi.fn(),
            t: formatTooltip,
            now: () => clock,
            setInterval: vi.fn(() => 1),
            clearInterval: vi.fn(),
            setTimeout: vi.fn(() => 1),
            clearTimeout: vi.fn(),
            getRuntimeState: () => ({
                connectionMode: 'relay',
                backendLoggedIn: true,
                hasToken: false,
                translationProvider: 'soniox',
                uiTranslationMode: 'one_way',
                translationUiMode: 'hybrid',
                sonioxNoTranslationFactor: 1,
            }),
            elements: {
                balanceBar: document.getElementById('balanceBar'),
                balanceActionItem: document.getElementById('balanceActionItem'),
                balanceOpenSettingsButton: document.getElementById('balanceOpenSettingsButton'),
            },
        });
        const bar = document.getElementById('balanceBar');

        // Legacy mode (no session_id): 10 STT sub + 10 LLM sub.
        controller.renderBalance(balance({
            provider: 'soniox',
            prepaid_balance: 50,
            price_per_second: 1,
            subscriptions: [{ period: 'daily', remaining_credits: 10, quota_credits: 10 }],
            llm_subscription: { pools: [{ period: 'daily', remaining: 10, max_credits: 10 }] },
        }));
        controller.sessionCostResume();
        clock += 12000;
        controller.addLlmCost(3, { prepaidCredits: 0, subscriptionCredits: 3 });
        controller.addLlmCost(8.5, { prepaidCredits: 1.5, subscriptionCredits: 7 });
        // 12 STT - 10 sub = 2; LLM prepaid = 1.5 => 3.50
        expect(bar.title).toContain('LISTEN:3.50');

        // Poll settles the subscription down to 0 and prepaid down to 46.5: total stays 3.50.
        controller.renderBalance(balance({
            provider: 'soniox',
            prepaid_balance: 46.5,
            price_per_second: 1,
            subscriptions: [{ period: 'daily', remaining_credits: 0, quota_credits: 10 }],
            llm_subscription: { pools: [{ period: 'daily', remaining: 0, max_credits: 10 }] },
        }));
        expect(bar.title).toContain('LISTEN:3.50');

        // Subsequent 3s after sub exhausted counts fully -> 6.50.
        clock += 3000;
        controller.renderBalanceView();
        expect(bar.title).toContain('LISTEN:6.50');

        // Free tier without a subscription is also excluded; only prepaid overflow counts.
        controller.sessionCostReset();
        controller.renderBalance(balance({
            provider: 'soniox',
            prepaid_balance: 50,
            price_per_second: 1,
            free: { pools: [{ period: 'daily', remaining: 5, max_credits: 5 }] },
            subscriptions: [],
            unsettled_session_ids: [],
        }));
        controller.sessionCostResume({ session_id: 'free_1', provider: 'soniox', billing_factor: 1 });
        clock += 3000;
        controller.renderBalanceView();
        expect(bar.title).toContain('LISTEN:0');
        clock += 4000;
        controller.renderBalanceView();
        expect(bar.title).toContain('LISTEN:2');
        controller.handleRelayBillingState({
            session_id: 'free_1',
            provider: 'soniox',
            price_per_second: 1,
            stt_credits: 8,
            stt_free_credits: { daily: 5 },
            stt_subscription_credits: 0,
            stt_prepaid_credits: 3,
            final: true,
        });
        expect(bar.title).toContain('LISTEN:3');
        dom.window.close();
    });
});
