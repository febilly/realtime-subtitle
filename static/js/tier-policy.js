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

    function formatQuotaDuration(remainingCredits, pricePerSecond, { unlimited = false, unlimitedLabel = '∞' } = {}) {
        if (unlimited || remainingCredits === null || remainingCredits === undefined) {
            return unlimitedLabel;
        }
        const rem = Math.max(0, Number(remainingCredits) || 0);
        if (rem <= 0) return '0m';
        const rate = Number(pricePerSecond);
        const effectiveRate = Number.isFinite(rate) && rate > 0 ? rate : DEFAULT_GEMINI_CREDITS_PER_SECOND;
        const totalMinutes = Math.floor(rem / (effectiveRate * 60));
        if (totalMinutes <= 0) return '<1m';
        const hours = Math.floor(totalMinutes / 60);
        const mins = totalMinutes % 60;
        if (hours > 0 && mins > 0) return `${hours}h ${mins}m`;
        if (hours > 0) return `${hours}h`;
        return `${mins}m`;
    }

    function isPoolExpired(pool, nowMs = Date.now()) {
        if (!pool || !pool.expires_at) return false;
        const expiryMs = Date.parse(pool.expires_at);
        return Number.isFinite(expiryMs) && expiryMs <= nowMs;
    }

    function subscriptionPoolIsUnlimited(pool) {
        return !!pool && (
            pool.remaining_credits === null
            || pool.remaining_credits === undefined
            || Number(pool.quota_credits) < 0
        );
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
            const daily = activeSubs.find((p) => p.period === 'daily') || activeSubs[0];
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
            const daily = freePools.find((p) => p.period === 'daily') || freePools[0];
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
                const daily = fallbackSubs.find((p) => p.period === 'daily') || fallbackSubs[0];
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
                const daily = fallbackFree.find((p) => p.period === 'daily') || fallbackFree[0];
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
            return {
                tier: 'premium',
                geminiPlan: classifyGeminiTier(geminiBalance, { nowMs }),
                titleKey: 'v6_exhausted_premium_title',
                bodyKey: 'v6_exhausted_premium_body',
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
     * Brand-new users (no saved 5.x settings) skip the migration card silently.
     */
    function detectV6Migration({
        storage = null,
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
        const hadPriorSettings = !!(
            read('providerSettings.v1')
            || read('subtitleServer.v1')
            || read('speakSettings.v1')
        );
        if (!hadPriorSettings) {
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
        isPoolExpired,
        subscriptionPoolIsUnlimited,
        resolveTopBarQuota,
        classifyGeminiTier,
        buildExhaustionPlan,
        detectV6Migration,
        markV6MigrationShown,
    };

    root.TierPolicy = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
