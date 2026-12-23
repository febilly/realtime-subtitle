(function (root) {
    'use strict';

    const TIERS = Object.freeze(['premium', 'standard', 'local']);
    const MIGRATION_NOTICE_KEY = 'v6MigrationNoticeShown.v1';
    const LOCAL_TRANSLATION_MODE_KEY = 'localTranslationUiMode';
    const DEFAULT_GEMINI_CREDITS_PER_SECOND = 0.25;

    function isSelfHosted(provider) {
        return provider === 'local' || provider === 'remote' || provider === 'self_hosted';
    }

    function tierForListenProvider(provider) {
        if (provider === 'gemini') return 'standard';
        if (isSelfHosted(provider)) return 'local';
        return 'premium';
    }

    function listenProviderForTier(tier) {
        if (tier === 'standard') return 'gemini';
        if (tier === 'local') return 'local';
        return 'soniox';
    }

    function tierForSpeakProvider(provider) {
        if (provider === 'gemini') return 'standard';
        if (isSelfHosted(provider)) return 'local';
        return 'premium';
    }

    function speakProviderForTier(tier, deployment = 'local') {
        if (tier === 'standard') return 'gemini';
        if (tier === 'local') return deployment === 'remote' ? 'remote' : 'local';
        return 'qwen';
    }

    function defaultTranslationModeForListenProvider(provider) {
        if (provider === 'gemini') return 'fast';
        return 'hybrid';
    }

    function isListenCustomized({
        provider = 'soniox',
        translationMode = 'hybrid',
        model = '',
        latestModel = '',
    } = {}) {
        if (isSelfHosted(provider)) return false;
        const expectedMode = defaultTranslationModeForListenProvider(provider);
        if (translationMode && translationMode !== expectedMode) return true;
        if (model && latestModel && model !== latestModel) return true;
        return false;
    }

    function formatWholeCredits(value) {
        if (value === null || value === undefined) return '—';
        const num = Number(value);
        if (!Number.isFinite(num)) return '—';
        return Math.floor(Math.max(0, num)).toLocaleString('en-US');
    }

    const SUB_SWITCH_SEEN_KEY = 'v6SubscriptionSwitchSeen.v1';

    function translateDuration(t, key, vars, fallback) {
        if (typeof t !== 'function') return fallback;
        const translated = t(key, vars);
        if (!translated || translated === key || String(translated).startsWith(`${key}:`)) return fallback;
        return translated;
    }

    function formatQuotaDuration(remainingCredits, pricePerSecond, { unlimited = false, unlimitedLabel = '∞', t = null, includeSeconds = false, topTwoUnits = false } = {}) {
        if (unlimited || remainingCredits === null || remainingCredits === undefined) {
            return unlimitedLabel;
        }
        const rem = Math.max(0, Number(remainingCredits) || 0);
        const rate = Number(pricePerSecond);
        const effectiveRate = Number.isFinite(rate) && rate > 0 ? rate : DEFAULT_GEMINI_CREDITS_PER_SECOND;
        if (topTwoUnits) {
            const totalSeconds = rem <= 0 ? 0 : Math.floor(rem / effectiveRate + 1e-9);
            const hours = Math.floor(totalSeconds / 3600);
            const mins = Math.floor((totalSeconds % 3600) / 60);
            const secs = totalSeconds % 60;
            if (hours > 0) {
                return translateDuration(t, 'duration_hm', { h: hours, m: mins }, `${hours}h ${mins}m`);
            }
            if (mins > 0) {
                return translateDuration(t, 'duration_min_s', { m: mins, s: secs }, `${mins}m ${secs}s`);
            }
            return translateDuration(t, 'duration_s', { s: secs }, `${secs}s`);
        }
        if (includeSeconds) {
            const totalSeconds = rem <= 0 ? 0 : Math.floor(rem / effectiveRate + 1e-9);
            const hours = Math.floor(totalSeconds / 3600);
            const mins = Math.floor((totalSeconds % 3600) / 60);
            const secs = totalSeconds % 60;
            if (hours > 0) {
                return translateDuration(t, 'duration_hms', { h: hours, m: mins, s: secs }, `${hours}h ${mins}m ${secs}s`);
            }
            return translateDuration(t, 'duration_ms', { m: mins, s: secs }, `${mins}m ${secs}s`);
        }
        if (rem <= 0) return translateDuration(t, 'duration_zero', {}, '0m');
        const totalMinutes = Math.floor(rem / (effectiveRate * 60));
        if (totalMinutes <= 0) return translateDuration(t, 'duration_lt1m', {}, '<1m');
        const hours = Math.floor(totalMinutes / 60);
        const mins = totalMinutes % 60;
        if (hours > 0 && mins > 0) return translateDuration(t, 'duration_hm', { h: hours, m: mins }, `${hours}h ${mins}m`);
        if (hours > 0) return translateDuration(t, 'duration_h', { h: hours }, `${hours}h`);
        return translateDuration(t, 'duration_m', { m: mins }, `${mins}m`);
    }

    function computeQuotaRingRatio(quota) {
        if (!quota || typeof quota !== 'object') return 0;
        if (quota.unlimited || quota.remaining === null || quota.remaining === undefined) return 1;
        const rem = Math.max(0, Number(quota.remaining) || 0);
        const cap = Number(quota.quota);
        if (Number.isFinite(cap) && cap > 0) {
            return Math.max(0, Math.min(1, rem / cap));
        }
        return rem > 0 ? 1 : 0;
    }

    function computeSubscriptionDaysLeft(expiresAt, nowMs = Date.now()) {
        if (!expiresAt) return null;
        const expiryMs = Date.parse(expiresAt);
        if (!Number.isFinite(expiryMs)) return null;
        const diff = expiryMs - nowMs;
        return diff <= 0 ? 0 : Math.max(1, Math.ceil(diff / 86_400_000));
    }

    function detectSubscriptionSwitchPrompt({
        balance = null,
        listenProvider = 'soniox',
        speakProvider = 'qwen',
        speakEnabled = false,
        storage = null,
        nowMs = Date.now(),
    } = {}) {
        if (!balance || typeof balance !== 'object') return { shouldPrompt: false };
        // When prepaid credits are already exhausted, the red "Credits exhausted"
        // toast takes over with the same remaining-time info and switch action.
        if (
            balance.prepaid_balance !== undefined
            && balance.prepaid_balance !== null
            && Number.isFinite(Number(balance.prepaid_balance))
            && Number(balance.prepaid_balance) <= 0
        ) {
            return { shouldPrompt: false };
        }
        // Only prompt for an actual Gemini subscription (from gemini_summary or a Gemini-scoped balance),
        // never a Soniox/other-provider subscription row.
        const geminiSource = (balance.gemini_summary && typeof balance.gemini_summary === 'object')
            ? balance.gemini_summary
            : (balance.provider === 'gemini' ? balance : null);
        if (!geminiSource) return { shouldPrompt: false };
        const activeSubs = (Array.isArray(geminiSource.subscriptions) ? geminiSource.subscriptions : [])
            .filter((pool) => pool && !isPoolExpired(pool, nowMs));
        if (!activeSubs.length) return { shouldPrompt: false };
        const pool = currentPool(activeSubs, true);
        const unlimited = subscriptionPoolIsUnlimited(pool);
        const rate = Number(geminiSource.price_per_second) > 0
            ? Number(geminiSource.price_per_second)
            : DEFAULT_GEMINI_CREDITS_PER_SECOND;
        const quota = {
            kind: 'subscription',
            period: pool.period || 'daily',
            remaining: unlimited ? null : Math.max(0, Number(pool.remaining_credits || 0)),
            quota: unlimited ? null : Math.max(0, Number(pool.quota_credits || 0)),
            unlimited,
            pricePerSecond: rate,
            pool,
            upgradeTier: Number(pool.upgrade_tier ?? 1),
            expiresAt: pool.expires_at || null,
        };
        if (!quota.unlimited && !(quota.remaining > 0)) return { shouldPrompt: false };
        const listenIsPremium = listenProvider === 'soniox';
        const speakIsPremium = !!speakEnabled && speakProvider === 'qwen';
        if (!listenIsPremium && !speakIsPremium) return { shouldPrompt: false };
        const subId = pool.subscription_id || pool.plan_name || 'sub';
        const subKey = `${subId}:${quota.expiresAt || ''}`;
        try {
            if (storage && typeof storage.getItem === 'function' && storage.getItem(SUB_SWITCH_SEEN_KEY) === subKey) {
                return { shouldPrompt: false };
            }
        } catch (_) {}
        return {
            shouldPrompt: true,
            subKey,
            quota,
            listenIsPremium,
            speakIsPremium,
        };
    }

    function markSubscriptionSwitchSeen(storage = null, subKey = '') {
        if (!subKey) return;
        try {
            if (storage && typeof storage.setItem === 'function') {
                storage.setItem(SUB_SWITCH_SEEN_KEY, String(subKey));
            }
        } catch (_) {}
    }

    function isPoolExpired(pool, nowMs = Date.now()) {
        if (!pool || !pool.expires_at) return false;
        const expiryMs = Date.parse(pool.expires_at);
        return Number.isFinite(expiryMs) && expiryMs <= nowMs;
    }

    // The relay spends pools in sequence. Follow the next funded period
    // instead of pinning the bar to an exhausted daily allocation.
    function currentPool(pools, subscription) {
        const available = pools.find(pool => subscription
            ? subscriptionPoolIsUnlimited(pool) || Number(pool.remaining_credits) > 1e-9
            : pool.unlimited || pool.remaining === null || Number(pool.max_credits) < 0 || Number(pool.remaining) > 1e-9);
        return available || pools[0];
    }

    function subscriptionPoolIsUnlimited(pool) {
        return !!pool && (
            pool.remaining_credits === null
            || pool.remaining_credits === undefined
            || Number(pool.quota_credits) < 0
        );
    }

    /**
     * Resolves the single active subscription or free quota slice for one provider.
     * Returns null when that provider has neither an active subscription nor a free pool.
     */
    function resolveProviderQuotaSlice(source, providerName, { nowMs = Date.now(), fallbackRate = DEFAULT_GEMINI_CREDITS_PER_SECOND } = {}) {
        if (!source || typeof source !== 'object') return null;
        const provider = String(providerName || source.provider || '').trim().toLowerCase() || null;
        const rate = Number(source.price_per_second) > 0
            ? Number(source.price_per_second)
            : (Number(fallbackRate) > 0 ? Number(fallbackRate) : DEFAULT_GEMINI_CREDITS_PER_SECOND);

        const activeSubs = (Array.isArray(source.subscriptions) ? source.subscriptions : [])
            .filter((pool) => pool && !isPoolExpired(pool, nowMs));
        if (activeSubs.length > 0) {
            const daily = currentPool(activeSubs, true);
            const unlimited = subscriptionPoolIsUnlimited(daily);
            return {
                provider,
                kind: 'subscription',
                period: daily.period || 'daily',
                remaining: unlimited ? null : Math.max(0, Number(daily.remaining_credits || 0)),
                quota: unlimited ? null : Math.max(0, Number(daily.quota_credits || 0)),
                unlimited,
                pricePerSecond: rate,
                pool: daily,
                upgradeTier: Number(daily.upgrade_tier ?? 1),
                expiresAt: daily.expires_at || null,
            };
        }

        const freePools = source.free && Array.isArray(source.free.pools) ? source.free.pools : [];
        if (freePools.length > 0) {
            const daily = currentPool(freePools, false);
            const unlimited = !!daily.unlimited || daily.remaining === null || Number(daily.max_credits) < 0;
            return {
                provider,
                kind: 'free',
                period: daily.period || 'daily',
                remaining: unlimited ? null : Math.max(0, Number(daily.remaining || 0)),
                quota: unlimited ? null : Math.max(0, Number(daily.max_credits || 0)),
                unlimited,
                pricePerSecond: rate,
                pool: daily,
                upgradeTier: 0,
                expiresAt: null,
            };
        }

        return null;
    }

    /**
     * Resolves 0, 1, or 2 active top-bar quota entries based on the APIs currently
     * in use by Listen and Speak:
     * - Neither uses an API with subscription/free pools -> { mode: 'none', entries: [] }
     * - Only one uses such an API, or both use the same API -> { mode: 'single', entries: [one] }
     * - Both use different APIs with subscription/free pools -> { mode: 'dual', entries: [listen, speak] }
     */
    function resolveActiveTopBarQuotas(view, {
        nowMs = Date.now(),
        listenEnabled = true,
        listenProvider = null,
        speakEnabled = false,
        speakProvider = null,
    } = {}) {
        if (!view || typeof view !== 'object') return { mode: 'none', entries: [] };
        const summaries = (view.provider_summaries && typeof view.provider_summaries === 'object')
            ? view.provider_summaries
            : null;
        const viewProvider = String(view.provider || '').trim().toLowerCase() || null;

        function sliceForProvider(name) {
            const normalized = String(name || '').trim().toLowerCase();
            if (!normalized) return view;
            if (summaries && summaries[normalized] && typeof summaries[normalized] === 'object') {
                return summaries[normalized];
            }
            if (normalized === 'gemini' && view.gemini_summary && typeof view.gemini_summary === 'object') {
                return view.gemini_summary;
            }
            if (!viewProvider || viewProvider === normalized) {
                return view;
            }
            return null;
        }

        const effectiveListenProvider = String(listenProvider || viewProvider || '').trim().toLowerCase() || null;
        const listenQuota = listenEnabled
            ? resolveProviderQuotaSlice(
                sliceForProvider(effectiveListenProvider),
                effectiveListenProvider,
                { nowMs, fallbackRate: Number(view.price_per_second) || DEFAULT_GEMINI_CREDITS_PER_SECOND },
            )
            : null;

        const effectiveSpeakProvider = String(speakProvider || '').trim().toLowerCase() || null;
        const speakQuota = (speakEnabled && effectiveSpeakProvider)
            ? resolveProviderQuotaSlice(
                sliceForProvider(effectiveSpeakProvider),
                effectiveSpeakProvider,
                { nowMs, fallbackRate: DEFAULT_GEMINI_CREDITS_PER_SECOND },
            )
            : null;

        if (!listenQuota && !speakQuota) {
            return { mode: 'none', entries: [] };
        }
        if (listenQuota && speakQuota) {
            if (listenQuota.provider && speakQuota.provider && listenQuota.provider === speakQuota.provider) {
                return { mode: 'single', entries: [{ role: 'shared', quota: listenQuota }] };
            }
            return {
                mode: 'dual',
                entries: [
                    { role: 'listen', quota: listenQuota },
                    { role: 'speak', quota: speakQuota },
                ],
            };
        }
        return {
            mode: 'single',
            entries: [listenQuota ? { role: 'listen', quota: listenQuota } : { role: 'speak', quota: speakQuota }],
        };
    }

    /**
     * Picks the single authoritative Gemini/subscription-or-free quota slice for
     * the top bar. Active paid subscription always replaces the free tier (never stacks).
     */
    function resolveTopBarQuota(view, { nowMs = Date.now() } = {}) {
        if (!view || typeof view !== 'object') return null;
        const gemini = view.gemini_summary && typeof view.gemini_summary === 'object'
            ? view.gemini_summary
            : null;
        const source = gemini || view;
        const rate = Number(source.price_per_second) > 0
            ? Number(source.price_per_second)
            : (source.provider === 'gemini' || gemini ? DEFAULT_GEMINI_CREDITS_PER_SECOND : Number(view.price_per_second) || DEFAULT_GEMINI_CREDITS_PER_SECOND);

        const activeSubs = (Array.isArray(source.subscriptions) ? source.subscriptions : [])
            .filter((pool) => pool && !isPoolExpired(pool, nowMs));
        if (activeSubs.length > 0) {
            const daily = currentPool(activeSubs, true);
            const unlimited = subscriptionPoolIsUnlimited(daily);
            return {
                kind: 'subscription',
                period: daily.period || 'daily',
                remaining: unlimited ? null : Math.max(0, Number(daily.remaining_credits || 0)),
                quota: unlimited ? null : Math.max(0, Number(daily.quota_credits || 0)),
                unlimited,
                pricePerSecond: rate,
                pool: daily,
                upgradeTier: Number(daily.upgrade_tier ?? 1),
                expiresAt: daily.expires_at || null,
            };
        }

        const freePools = source.free && Array.isArray(source.free.pools) ? source.free.pools : [];
        if (freePools.length > 0) {
            const daily = currentPool(freePools, false);
            const unlimited = !!daily.unlimited || daily.remaining === null || Number(daily.max_credits) < 0;
            return {
                kind: 'free',
                period: daily.period || 'daily',
                remaining: unlimited ? null : Math.max(0, Number(daily.remaining || 0)),
                quota: unlimited ? null : Math.max(0, Number(daily.max_credits || 0)),
                unlimited,
                pricePerSecond: rate,
                pool: daily,
                upgradeTier: 0,
                expiresAt: null,
            };
        }

        // Fallback: if gemini_summary had nothing, check current provider pools directly.
        if (gemini) {
            const fallbackSubs = (Array.isArray(view.subscriptions) ? view.subscriptions : [])
                .filter((pool) => pool && !isPoolExpired(pool, nowMs));
            if (fallbackSubs.length > 0) {
                const daily = currentPool(fallbackSubs, true);
                const unlimited = subscriptionPoolIsUnlimited(daily);
                return {
                    kind: 'subscription',
                    period: daily.period || 'daily',
                    remaining: unlimited ? null : Math.max(0, Number(daily.remaining_credits || 0)),
                    quota: unlimited ? null : Math.max(0, Number(daily.quota_credits || 0)),
                    unlimited,
                    pricePerSecond: Number(view.price_per_second) || DEFAULT_GEMINI_CREDITS_PER_SECOND,
                    pool: daily,
                    upgradeTier: Number(daily.upgrade_tier ?? 1),
                    expiresAt: daily.expires_at || null,
                };
            }
            const fallbackFree = view.free && Array.isArray(view.free.pools) ? view.free.pools : [];
            if (fallbackFree.length > 0) {
                const daily = currentPool(fallbackFree, false);
                const unlimited = !!daily.unlimited || daily.remaining === null || Number(daily.max_credits) < 0;
                return {
                    kind: 'free',
                    period: daily.period || 'daily',
                    remaining: unlimited ? null : Math.max(0, Number(daily.remaining || 0)),
                    quota: unlimited ? null : Math.max(0, Number(daily.max_credits || 0)),
                    unlimited,
                    pricePerSecond: Number(view.price_per_second) || DEFAULT_GEMINI_CREDITS_PER_SECOND,
                    pool: daily,
                    upgradeTier: 0,
                    expiresAt: null,
                };
            }
        }
        return null;
    }

    /**
     * Classifies the user's current Gemini subscription tier for exhaustion messaging:
     * 'free' | 'medium' | 'large'.
     */
    function classifyGeminiTier(geminiBalance, { nowMs = Date.now() } = {}) {
        const subs = (geminiBalance && Array.isArray(geminiBalance.subscriptions) ? geminiBalance.subscriptions : [])
            .filter((pool) => pool && !isPoolExpired(pool, nowMs));
        if (!subs.length) return 'free';
        const highest = subs.reduce((best, item) => {
            const tier = Number(item.upgrade_tier ?? -1);
            const bestTier = Number(best.upgrade_tier ?? -1);
            if (tier !== bestTier) return tier > bestTier ? item : best;
            const quota = subscriptionPoolIsUnlimited(item) ? Infinity : Number(item.quota_credits || 0);
            const bestQuota = subscriptionPoolIsUnlimited(best) ? Infinity : Number(best.quota_credits || 0);
            return quota > bestQuota ? item : best;
        }, subs[0]);
        if (Number(highest.upgrade_tier) >= 2) return 'large';
        if (Number(highest.upgrade_tier) === 1 || Number(highest.upgrade_tier) === 0) return 'medium';
        // Fallback for servers that have not set upgrade_tier yet: >= 12,000 daily credits (~13.3h) is Large.
        if (subscriptionPoolIsUnlimited(highest) || Number(highest.quota_credits || 0) >= 12000) return 'large';
        return 'medium';
    }

    /**
     * Builds the 6.0.0 quota exhaustion guidance funnel.
     * Invariant: NEVER recommends switching to 'local' mode.
     */
    function buildExhaustionPlan({
        exhaustedTier = 'premium',
        geminiBalance = null,
        hasPurchaseUrl = false,
        hasInvite = false,
        nowMs = Date.now(),
    } = {}) {
        if (exhaustedTier === 'premium') {
            const actions = [{ id: 'switch_standard', primary: true }];
            if (hasPurchaseUrl) {
                actions.push({ id: 'top_up', primary: false });
            }
            const geminiPlan = classifyGeminiTier(geminiBalance, { nowMs });
            const geminiQuota = geminiBalance ? resolveTopBarQuota(geminiBalance, { nowMs }) : null;
            const hasActiveSubWithQuota = !!(
                geminiQuota
                && geminiQuota.kind === 'subscription'
                && (geminiQuota.unlimited || Number(geminiQuota.remaining || 0) > 0)
            );
            return {
                tier: 'premium',
                geminiPlan,
                hasActiveSubWithQuota,
                subQuota: hasActiveSubWithQuota ? geminiQuota : null,
                titleKey: 'v6_exhausted_premium_title',
                bodyKey: hasActiveSubWithQuota ? 'v6_exhausted_premium_has_sub_body' : 'v6_exhausted_premium_body',
                actions,
            };
        }

        const geminiPlan = classifyGeminiTier(geminiBalance, { nowMs });
        const actions = [];
        if (geminiPlan === 'free') {
            if (hasPurchaseUrl) actions.push({ id: 'subscribe_gemini', primary: true });
            if (hasInvite) actions.push({ id: 'invite', primary: !hasPurchaseUrl });
            return {
                tier: 'standard',
                geminiPlan,
                titleKey: 'v6_exhausted_standard_free_title',
                bodyKey: 'v6_exhausted_standard_free_body',
                actions,
            };
        }
        if (geminiPlan === 'medium') {
            if (hasPurchaseUrl) {
                actions.push({ id: 'upgrade_large', primary: true });
                actions.push({ id: 'top_up', primary: false });
            }
            if (hasInvite) actions.push({ id: 'invite', primary: !hasPurchaseUrl });
            return {
                tier: 'standard',
                geminiPlan,
                titleKey: 'v6_exhausted_standard_medium_title',
                bodyKey: 'v6_exhausted_standard_medium_body',
                actions,
            };
        }
        // Large plan exhausted
        if (hasPurchaseUrl) actions.push({ id: 'top_up', primary: true });
        if (hasInvite) actions.push({ id: 'invite', primary: !hasPurchaseUrl });
        return {
            tier: 'standard',
            geminiPlan: 'large',
            titleKey: 'v6_exhausted_standard_large_title',
            bodyKey: 'v6_exhausted_standard_large_body',
            actions,
        };
    }

    /**
     * Detects whether this launch is an existing 5.x user upgrading to 6.0.0.
     * Brand-new users (no saved 5.x settings) and users without the VRChat
     * feature pack enabled skip the migration card silently.
     */
    function detectV6Migration({
        storage = null,
        hadPriorSettings = null,
        vrchatPackEnabled = false,
        currentListenProvider = 'soniox',
        currentTranslationMode = 'hybrid',
        currentModel = '',
        latestModel = '',
    } = {}) {
        const read = (key) => {
            try {
                return storage && typeof storage.getItem === 'function' ? storage.getItem(key) : null;
            } catch (_) {
                return null;
            }
        };
        if (read(MIGRATION_NOTICE_KEY) === '1') {
            return { shouldShow: false };
        }
        const hasPriorSettings = typeof hadPriorSettings === 'boolean'
            ? hadPriorSettings
            : !!(
                read('providerSettings.v1')
                || read('subtitleServer.v1')
                || read('speakSettings.v1')
            );
        if (!hasPriorSettings || !vrchatPackEnabled) {
            try {
                if (storage && typeof storage.setItem === 'function') {
                    storage.setItem(MIGRATION_NOTICE_KEY, '1');
                }
            } catch (_) {}
            return { shouldShow: false };
        }
        const tier = tierForListenProvider(currentListenProvider);
        const customized = isListenCustomized({
            provider: currentListenProvider,
            translationMode: currentTranslationMode,
            model: currentModel,
            latestModel,
        });
        return {
            shouldShow: true,
            provider: currentListenProvider,
            tier,
            customized,
        };
    }

    function markV6MigrationShown(storage = null) {
        try {
            if (storage && typeof storage.setItem === 'function') {
                storage.setItem(MIGRATION_NOTICE_KEY, '1');
            }
        } catch (_) {}
    }

    const api = {
        TIERS,
        MIGRATION_NOTICE_KEY,
        SUB_SWITCH_SEEN_KEY,
        LOCAL_TRANSLATION_MODE_KEY,
        DEFAULT_GEMINI_CREDITS_PER_SECOND,
        isSelfHosted,
        tierForListenProvider,
        listenProviderForTier,
        tierForSpeakProvider,
        speakProviderForTier,
        defaultTranslationModeForListenProvider,
        isListenCustomized,
        formatWholeCredits,
        formatQuotaDuration,
        computeQuotaRingRatio,
        computeSubscriptionDaysLeft,
        detectSubscriptionSwitchPrompt,
        markSubscriptionSwitchSeen,
        isPoolExpired,
        subscriptionPoolIsUnlimited,
        resolveProviderQuotaSlice,
        resolveActiveTopBarQuotas,
        resolveTopBarQuota,
        classifyGeminiTier,
        buildExhaustionPlan,
        detectV6Migration,
        markV6MigrationShown,
    };

    root.TierPolicy = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
