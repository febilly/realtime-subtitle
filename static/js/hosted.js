(function (root) {
    'use strict';

    function formatRate(value) {
        const number = Number(value);
        if (!Number.isFinite(number)) return '—';
        if (number === 0) return '0';
        if (number < 1) return parseFloat(number.toPrecision(2)).toString();
        return (Math.round(number * 100) / 100).toString();
    }

    const VERSION_RE = /^(\d+(?:\.\d+)*)(?:[-_.]?(.*))?$/;
    const VERSION_TOKEN_RE = /\d+|[A-Za-z]+/g;

    function parseVersion(version) {
        if (version === null || version === undefined) return null;
        // SemVer build metadata does not affect precedence; strip an optional leading "v".
        const precedence = String(version).trim().split('+', 1)[0].replace(/^v/i, '');
        const match = VERSION_RE.exec(precedence);
        if (!match) return null;
        const core = match[1].split('.').map((part) => Number(part));
        const rawPre = (match[2] || '').replace(/^[-_.]+|[-_.]+$/g, '');
        if (!rawPre) {
            return { core, pre: null };
        }
        const tokens = (rawPre.match(VERSION_TOKEN_RE) || []).map((token) => (
            /^\d+$/.test(token) ? Number(token) : token.toLowerCase()
        ));
        return tokens.length ? { core, pre: tokens } : null;
    }

    function compareVersions(leftVersion, rightVersion) {
        const left = parseVersion(leftVersion);
        const right = parseVersion(rightVersion);
        if (!left || !right) return null;
        const coreLength = Math.max(left.core.length, right.core.length);
        for (let index = 0; index < coreLength; index += 1) {
            const leftPart = left.core[index] || 0;
            const rightPart = right.core[index] || 0;
            if (leftPart !== rightPart) return leftPart < rightPart ? -1 : 1;
        }
        if (left.pre === null || right.pre === null) {
            if (left.pre === right.pre) return 0;
            return left.pre === null ? 1 : -1;
        }
        const minPreLength = Math.min(left.pre.length, right.pre.length);
        for (let index = 0; index < minPreLength; index += 1) {
            const leftToken = left.pre[index];
            const rightToken = right.pre[index];
            if (leftToken === rightToken) continue;
            const leftIsNum = typeof leftToken === 'number';
            const rightIsNum = typeof rightToken === 'number';
            if (leftIsNum && rightIsNum) {
                return leftToken < rightToken ? -1 : 1;
            }
            if (leftIsNum !== rightIsNum) {
                // SemVer: numeric prerelease identifiers have lower precedence.
                return leftIsNum ? -1 : 1;
            }
            return leftToken < rightToken ? -1 : 1;
        }
        if (left.pre.length === right.pre.length) return 0;
        return left.pre.length > right.pre.length ? 1 : -1;
    }

    function formatCredits(value) {
        if (value === null || value === undefined) return '—';
        const number = Number(value);
        if (!Number.isFinite(number)) return '—';
        return (Math.round(number * 100) / 100).toString();
    }

    function systemPrefers12Hour() {
        try {
            const resolved = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' }).resolvedOptions();
            if (typeof resolved.hour12 === 'boolean') return resolved.hour12;
            if (resolved.hourCycle === 'h11' || resolved.hourCycle === 'h12') return true;
            if (resolved.hourCycle === 'h23' || resolved.hourCycle === 'h24') return false;
        } catch (_) {
            // Fall through to 24-hour fallback below.
        }
        return false;
    }

    /**
     * Formats the next UTC midnight (daily quota reset) in the local system
     * timezone, choosing 12-hour vs 24-hour format from the system locale
     * (or an explicit OS override) and localized AM/PM labels from ``lang``.
     */
    function formatDailyResetTime({ nowMs = Date.now(), lang = undefined, hour12 = null, timeZone = undefined } = {}) {
        const ref = new Date(Number.isFinite(Number(nowMs)) ? Number(nowMs) : Date.now());
        const reset = new Date(Date.UTC(ref.getUTCFullYear(), ref.getUTCMonth(), ref.getUTCDate() + 1));
        const use12Hour = typeof hour12 === 'boolean' ? hour12 : systemPrefers12Hour();
        const formatOptions = {
            hour: use12Hour ? 'numeric' : '2-digit',
            minute: '2-digit',
            hourCycle: use12Hour ? 'h12' : 'h23',
        };
        if (timeZone) formatOptions.timeZone = timeZone;
        try {
            return new Intl.DateTimeFormat(lang || undefined, formatOptions).format(reset);
        } catch (_) {
            try {
                return new Intl.DateTimeFormat(undefined, formatOptions).format(reset);
            } catch (_2) {
                const hh = String(reset.getHours()).padStart(2, '0');
                const mm = String(reset.getMinutes()).padStart(2, '0');
                return `${hh}:${mm}`;
            }
        }
    }

    function hasPositiveCredits(value) {
        return Number(value || 0) > 0;
    }

    function hasUsableFreePool(free) {
        const pools = free && Array.isArray(free.pools) ? free.pools : [];
        return pools.some((pool) => pool.unlimited || Number(pool.remaining || 0) > 0);
    }

    function isPoolExpired(pool, nowMs = Date.now()) {
        if (!pool || !pool.expires_at) return false;
        const expiryMs = Date.parse(pool.expires_at);
        return Number.isFinite(expiryMs) && expiryMs <= nowMs;
    }

    function subscriptionPools(data) {
        return data && Array.isArray(data.subscriptions) ? data.subscriptions : [];
    }

    function llmSubscriptionPools(data) {
        const value = data && data.llm_subscription;
        return value && Array.isArray(value.pools) ? value.pools : [];
    }

    function llmSubscriptionIsUnlimited(pool) {
        return !!pool
            && (pool.unlimited === true
                || pool.remaining === null
                || Number(pool.max_credits) < 0);
    }

    function llmSubscriptionRemaining(pool, nowMs = Date.now()) {
        if (!pool || isPoolExpired(pool, nowMs)) return 0;
        if (llmSubscriptionIsUnlimited(pool)) return Infinity;
        return Math.max(0, Number(pool.remaining || 0));
    }

    function llmSubscriptionTotalRemaining(data, { nowMs = Date.now() } = {}) {
        if (!data) return 0;
        let total = 0;
        for (const pool of llmSubscriptionPools(data)) {
            const remaining = llmSubscriptionRemaining(pool, nowMs);
            if (!Number.isFinite(remaining)) return Infinity;
            total += remaining;
        }
        return total;
    }

    /**
     * The server reports an unlimited pool as a -1 quota with a null remaining.
     * Reading that as 0 would treat the most generous plan there is as the most
     * exhausted one, so it has to be normalized before any arithmetic.
     */
    function subscriptionIsUnlimited(pool) {
        return !!pool
            && (pool.remaining_credits === null
                || pool.remaining_credits === undefined
                || Number(pool.quota_credits) < 0);
    }

    function subscriptionRemaining(pool) {
        if (subscriptionIsUnlimited(pool)) return Infinity;
        return Math.max(0, Number(pool.remaining_credits || 0));
    }

    function hasUsableSubscription(subscriptions) {
        return Array.isArray(subscriptions)
            && subscriptions.some((pool) => subscriptionRemaining(pool) > 0);
    }

    function hasActiveSubscriptionRecord(subscriptions, nowMs = Date.now()) {
        return Array.isArray(subscriptions)
            && subscriptions.some((pool) => pool && !isPoolExpired(pool, nowMs));
    }

    function isAccountExhausted(data, { nowMs = Date.now() } = {}) {
        if (!data) return false;
        const hasSub = hasActiveSubscriptionRecord(data.subscriptions, nowMs);
        return !hasPositiveCredits(data.prepaid_balance)
            && (hasSub || !hasUsableFreePool(data.free))
            && !hasUsableSubscription(data.subscriptions);
    }

    /**
     * Everything the account can still spend. An active paid subscription
     * replaces the free tier (never stacks). Unlimited pools return Infinity.
     */
    function balanceTotalRemaining(data, { nowMs = Date.now() } = {}) {
        if (!data) return 0;
        let total = Math.max(0, Number(data.prepaid_balance || 0));
        const hasSub = hasActiveSubscriptionRecord(data.subscriptions, nowMs);
        if (!hasSub) {
            const pools = data.free && Array.isArray(data.free.pools) ? data.free.pools : [];
            for (const pool of pools) {
                if (pool.unlimited) return Infinity;
                total += Math.max(0, Number(pool.remaining || 0));
            }
        }
        for (const pool of subscriptionPools(data)) {
            if (isPoolExpired(pool, nowMs)) continue;
            const remaining = subscriptionRemaining(pool);
            if (!Number.isFinite(remaining)) return Infinity;
            total += remaining;
        }
        return total;
    }

    function hasAtLeastCredits(data, minimum) {
        if (!data) return false;
        const required = Math.max(0, Number(minimum) || 0);
        return balanceTotalRemaining(data) >= required;
    }

    /**
     * Whether the account has less than `seconds` of listening left at the
     * given rate. Measured in time rather than credits so the threshold means
     * the same thing across providers, whose per-second rates differ several
     * fold. An unlimited free pool is never low.
     */
    function isBalanceLow(data, pricePerSecond, seconds) {
        if (!data) return false;
        const rate = Number(pricePerSecond);
        if (!Number.isFinite(rate) || rate <= 0) return false;
        return !hasAtLeastCredits(data, rate * Math.max(0, Number(seconds) || 0));
    }

    function sttRateMultiplier({
        translationProvider,
        uiTranslationMode,
        translationUiMode,
        sonioxNoTranslationFactor,
    } = {}) {
        if (
            translationProvider === 'soniox'
            && (uiTranslationMode === 'none' || translationUiMode === 'accurate')
        ) {
            const factor = Number(sonioxNoTranslationFactor);
            if (Number.isFinite(factor) && factor > 0) return factor;
        }
        return 1;
    }

    function effectivePricePerSecond(pricePerSecond, multiplier = 1) {
        return Number(pricePerSecond) * Number(multiplier);
    }

    function estimatedSessionCost(elapsedMs, pricePerSecond, multiplier = 1) {
        const price = effectivePricePerSecond(pricePerSecond, multiplier);
        if (!Number.isFinite(price) || price <= 0) return 0;
        return Math.max(0, Math.round(Number(elapsedMs || 0) / 1000) * price);
    }

    /**
     * Mirrors the server's billing waterfall so the bar can show what a running
     * session has spent before the next poll: free pools, then subscription
     * quota, then the prepaid balance. Skipping the middle tier would show the
     * balance draining while a subscription is in fact paying.
     *
     * When `options.breakdown` is supplied (from authoritative server
     * `billing.state` frames), each tier is deducted directly instead of
     * guessing the split.
     */
    function deductQuotaSlice(slice, estimatedCost, { nowMs, breakdown = null } = {}) {
        const result = {
            free: slice ? slice.free : undefined,
            subscriptions: slice ? slice.subscriptions : undefined,
            remaining: Math.max(0, Number(estimatedCost) || 0),
        };
        if (!slice || typeof slice !== 'object') return result;

        if (breakdown) {
            const freeByPeriod = breakdown.freeCredits && typeof breakdown.freeCredits === 'object'
                ? breakdown.freeCredits
                : {};
            if (slice.free && Array.isArray(slice.free.pools)) {
                const pools = slice.free.pools.map((pool) => {
                    const next = Object.assign({}, pool);
                    if (next.unlimited) return next;
                    const spent = Math.max(0, Number(freeByPeriod[next.period] || 0));
                    if (spent > 0) {
                        next.remaining = Math.max(0, Number(next.remaining || 0) - spent);
                    }
                    return next;
                });
                result.free = Object.assign({}, slice.free, { pools });
            }
            let subRemaining = Math.max(0, Number(breakdown.subscriptionCredits || 0));
            if (Array.isArray(slice.subscriptions)) {
                const pools = slice.subscriptions.map((pool) => Object.assign({}, pool));
                for (const pool of pools) {
                    if (subRemaining <= 0) break;
                    if (isPoolExpired(pool, nowMs)) continue;
                    if (subscriptionIsUnlimited(pool)) {
                        subRemaining = 0;
                        break;
                    }
                    const available = Math.max(0, Number(pool.remaining_credits || 0));
                    const taken = Math.min(available, subRemaining);
                    if (taken > 0) {
                        pool.remaining_credits = available - taken;
                        subRemaining -= taken;
                    }
                }
                result.subscriptions = pools;
            }
            result.remaining = Math.max(0, Number(breakdown.prepaidCredits || 0));
            return result;
        }

        let remaining = Math.max(0, Number(estimatedCost) || 0);
        const hasSub = hasActiveSubscriptionRecord(slice.subscriptions, nowMs);
        if (!hasSub && slice.free && Array.isArray(slice.free.pools)) {
            const pools = slice.free.pools.map((pool) => Object.assign({}, pool));
            for (const pool of pools) {
                if (remaining <= 0) break;
                if (pool.unlimited) {
                    remaining = 0;
                    break;
                }
                const available = Math.max(0, Number(pool.remaining || 0));
                const taken = Math.min(available, remaining);
                if (taken > 0) {
                    pool.remaining = available - taken;
                    remaining -= taken;
                }
            }
            result.free = Object.assign({}, slice.free, { pools });
        }
        if (Array.isArray(slice.subscriptions)) {
            const pools = slice.subscriptions.map((pool) => Object.assign({}, pool));
            for (const pool of pools) {
                if (remaining <= 0) break;
                if (isPoolExpired(pool, nowMs)) continue;
                if (subscriptionIsUnlimited(pool)) {
                    remaining = 0;
                    break;
                }
                const available = Math.max(0, Number(pool.remaining_credits || 0));
                const taken = Math.min(available, remaining);
                if (taken > 0) {
                    pool.remaining_credits = available - taken;
                    remaining -= taken;
                }
            }
            result.subscriptions = pools;
        }
        result.remaining = remaining;
        return result;
    }

    function applyEstimatedDeduction(data, estimatedCost, options = {}) {
        if (!data) return data;
        const nowMs = Number.isFinite(Number(options && options.nowMs)) ? Number(options.nowMs) : Date.now();
        const breakdown = options && options.breakdown && typeof options.breakdown === 'object'
            ? options.breakdown
            : null;
        const output = Object.assign({}, data);
        const baseProvider = String(data.provider || '').trim().toLowerCase();
        const targetProvider = String((options && options.provider) || baseProvider).trim().toLowerCase();
        const sameAsBase = !targetProvider || !baseProvider || targetProvider === baseProvider;

        const summaries = (data.provider_summaries && typeof data.provider_summaries === 'object')
            ? data.provider_summaries
            : null;
        const summaryEntry = (targetProvider && summaries && summaries[targetProvider] && typeof summaries[targetProvider] === 'object')
            ? summaries[targetProvider]
            : null;
        const geminiEntry = (targetProvider === 'gemini' && data.gemini_summary && typeof data.gemini_summary === 'object')
            ? data.gemini_summary
            : null;

        let prepaidDelta = 0;
        let hasAuthoritativeSlice = false;

        if (summaryEntry) {
            const nextSummary = deductQuotaSlice(summaryEntry, estimatedCost, { nowMs, breakdown });
            output.provider_summaries = Object.assign({}, summaries, {
                [targetProvider]: Object.assign({}, summaryEntry, {
                    free: nextSummary.free,
                    subscriptions: nextSummary.subscriptions,
                }),
            });
            prepaidDelta = nextSummary.remaining;
            hasAuthoritativeSlice = true;
        }

        if (geminiEntry) {
            const nextGemini = deductQuotaSlice(geminiEntry, estimatedCost, { nowMs, breakdown });
            output.gemini_summary = Object.assign({}, geminiEntry, {
                free: nextGemini.free,
                subscriptions: nextGemini.subscriptions,
            });
            if (!hasAuthoritativeSlice) {
                prepaidDelta = nextGemini.remaining;
                hasAuthoritativeSlice = true;
            }
        }

        if (sameAsBase) {
            const nextTop = deductQuotaSlice(data, estimatedCost, { nowMs, breakdown });
            if (data.free !== undefined) output.free = nextTop.free;
            if (data.subscriptions !== undefined) output.subscriptions = nextTop.subscriptions;
            if (!hasAuthoritativeSlice) {
                prepaidDelta = nextTop.remaining;
                hasAuthoritativeSlice = true;
            }
        } else if (!hasAuthoritativeSlice) {
            prepaidDelta = breakdown
                ? Math.max(0, Number(breakdown.prepaidCredits || 0))
                : Math.max(0, Number(estimatedCost) || 0);
        }

        if (prepaidDelta > 0) {
            const prepaid = Math.max(0, Number(data.prepaid_balance || 0));
            output.prepaid_balance = Math.max(0, prepaid - prepaidDelta);
        }
        return output;
    }

    function applyEstimatedLlmDeduction(data, estimatedCost, options = {}) {
        if (!data) return data;
        const nowMs = Number.isFinite(Number(options && options.nowMs)) ? Number(options.nowMs) : Date.now();
        const breakdown = options && options.breakdown && typeof options.breakdown === 'object'
            ? options.breakdown
            : null;
        const pools = llmSubscriptionPools(data).map((pool) => Object.assign({}, pool));

        if (breakdown) {
            let subRemaining = Math.max(0, Number(breakdown.subscriptionCredits || 0));
            for (const pool of pools) {
                if (subRemaining <= 0) break;
                if (isPoolExpired(pool, nowMs)) continue;
                if (llmSubscriptionIsUnlimited(pool)) {
                    subRemaining = 0;
                    break;
                }
                const available = Math.max(0, Number(pool.remaining || 0));
                const taken = Math.min(available, subRemaining);
                pool.remaining = available - taken;
                subRemaining -= taken;
            }
            const prepaidSpent = Math.max(0, Number(breakdown.prepaidCredits || 0));
            let unclassified = Math.max(0, Number(breakdown.unclassifiedCredits || 0));
            if (unclassified > 0) {
                for (const pool of pools) {
                    if (unclassified <= 0) break;
                    if (isPoolExpired(pool, nowMs)) continue;
                    if (llmSubscriptionIsUnlimited(pool)) {
                        unclassified = 0;
                        break;
                    }
                    const available = Math.max(0, Number(pool.remaining || 0));
                    const taken = Math.min(available, unclassified);
                    pool.remaining = available - taken;
                    unclassified -= taken;
                }
            }
            return {
                ...data,
                llm_subscription: { ...(data.llm_subscription || {}), pools },
                prepaid_balance: Math.max(0, Number(data.prepaid_balance || 0) - prepaidSpent - unclassified),
            };
        }

        let remaining = Math.max(0, Number(estimatedCost) || 0);
        for (const pool of pools) {
            if (remaining <= 0) break;
            if (isPoolExpired(pool, nowMs)) continue;
            if (llmSubscriptionIsUnlimited(pool)) {
                remaining = 0;
                break;
            }
            const available = Math.max(0, Number(pool.remaining || 0));
            const taken = Math.min(available, remaining);
            pool.remaining = available - taken;
            remaining -= taken;
        }
        return {
            ...data,
            llm_subscription: { ...(data.llm_subscription || {}), pools },
            prepaid_balance: Math.max(0, Number(data.prepaid_balance || 0) - remaining),
        };
    }

    function currentBalanceView({
        balanceBaseline,
        lastBalanceData,
        estimatedCost = 0,
        sttBreakdown = null,
        sessionLlmCost = 0,
        llmBreakdown = null,
        nowMs,
    } = {}) {
        const base = balanceBaseline || lastBalanceData;
        if (!base) return null;
        const view = applyEstimatedDeduction(base, estimatedCost, { nowMs, breakdown: sttBreakdown });
        const hasLlm = sessionLlmCost > 0
            || (llmBreakdown && (
                Number(llmBreakdown.prepaidCredits || 0) > 0
                || Number(llmBreakdown.subscriptionCredits || 0) > 0
                || Number(llmBreakdown.unclassifiedCredits || 0) > 0
            ));
        return hasLlm
            ? applyEstimatedLlmDeduction(view, sessionLlmCost, { nowMs, breakdown: llmBreakdown })
            : view;
    }

    function formatSessionCost(cost, pricePerSecond) {
        const price = Number(pricePerSecond);
        if (!Number.isFinite(price) || price <= 0) return formatCredits(cost);
        const roundedCost = Math.round(cost / price) * price;
        const priceString = price.toString();
        const dotIndex = priceString.indexOf('.');
        const decimals = dotIndex >= 0 ? priceString.length - dotIndex - 1 : 0;
        return Number(roundedCost.toFixed(Math.max(decimals, 0))).toString();
    }

    function createController(actions = {}) {
        const call = (name, ...args) => (typeof actions[name] === 'function'
            ? actions[name](...args)
            : undefined);

        async function startup() {
            call('preopenHostedLoginIfNeeded');
            await call('fetchUiConfig');
            await call('ensureStartupConnection');
            await call('prepareTimedNotifications');
            call('refreshPreopenedHostedLogin');
            await call('maybeRunFirstLaunchFlow');
            await call('ensureHostedVersionAllowed');
            call('refreshPreopenedHostedLogin');
            const startupLocalHandled = await call('ensureStartupLocalModels');
            if (startupLocalHandled !== false) {
                await call('syncProviderFromStorage', { startup: true });
            }
            await call('fetchLlmRefineStatus');
            call('fetchApiKeyStatus');
            call('fetchOscTranslationStatus');
            call('maybeForceOpenSettings');
            call('updateBalanceBarVisibility');
            await call('maybeShowInviteReminder');
            void call('startTicketNotifications');
            call('connect');
        }

        function handleSessionFrame(frame) {
            const type = frame && frame.type;
            if (type === 'recognition_paused') {
                if (frame.paused) call('sessionCostPause', frame);
                return true;
            }
            if (type === 'session_connected') {
                if (!call('isPaused')) call('sessionCostResume', frame);
                return true;
            }
            if (type === 'session_idle' || type === 'session_disconnected') {
                call('sessionCostPause', frame);
                return true;
            }
            return false;
        }

        return { startup, handleSessionFrame };
    }

    const Billing = {
        formatRate,
        parseVersion,
        compareVersions,
        formatCredits,
        formatDailyResetTime,
        hasPositiveCredits,
        hasUsableFreePool,
        hasUsableSubscription,
        isPoolExpired,
        subscriptionIsUnlimited,
        subscriptionRemaining,
        llmSubscriptionIsUnlimited,
        llmSubscriptionRemaining,
        llmSubscriptionTotalRemaining,
        isAccountExhausted,
        isBalanceLow,
        balanceTotalRemaining,
        hasAtLeastCredits,
        sttRateMultiplier,
        effectivePricePerSecond,
        estimatedSessionCost,
        applyEstimatedDeduction,
        applyEstimatedLlmDeduction,
        currentBalanceView,
        formatSessionCost,
    };
    const api = { Billing, createController };
    root.Hosted = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
