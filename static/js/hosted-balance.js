(function (root) {
    'use strict';

    const ACTIVE_POLL_MS = 45 * 1000;
    const IDLE_POLL_MS = 5 * 60 * 1000;
    // Short backoff sequence after a relay stream closes so D1 finalization is
    // reflected promptly without hammering the server.
    const SETTLEMENT_RETRY_DELAYS_MS = Object.freeze([500, 1500, 3000, 5000, 8000, 12000]);
    // Fallback grace window when talking to an older server that does not
    // return `unsettled_session_ids` in /billing/summary.
    const LEGACY_SETTLE_GRACE_MS = 12 * 1000;
    // Offer a top-up while there is still enough left to finish a conversation.
    // Waiting for the balance to hit zero only tells the user once the session
    // has already been cut off.
    const LOW_BALANCE_SECONDS = 10 * 60;

    function create(options = {}) {
        const Billing = options.Billing || (root.Hosted && root.Hosted.Billing);
        if (!Billing) throw new TypeError('HostedBalance.create requires Hosted.Billing');
        const documentRef = options.document || root.document;
        const fetchRef = typeof options.fetch === 'function'
            ? options.fetch
            : (typeof root.fetch === 'function' ? root.fetch.bind(root) : null);
        const t = typeof options.t === 'function' ? options.t : (key) => key;
        const now = typeof options.now === 'function' ? options.now : () => Date.now();
        const setIntervalRef = options.setInterval || root.setInterval.bind(root);
        const clearIntervalRef = options.clearInterval || root.clearInterval.bind(root);
        const setTimeoutRef = options.setTimeout || root.setTimeout.bind(root);
        const clearTimeoutRef = options.clearTimeout || root.clearTimeout.bind(root);
        const getRuntimeState = typeof options.getRuntimeState === 'function'
            ? options.getRuntimeState
            : () => ({});
        const onAccountSectionChanged = typeof options.onAccountSectionChanged === 'function'
            ? options.onAccountSectionChanged
            : () => {};
        const onAccountBalanceChanged = typeof options.onAccountBalanceChanged === 'function'
            ? options.onAccountBalanceChanged
            : () => {};
        const onOpenSettings = typeof options.onOpenSettings === 'function'
            ? options.onOpenSettings
            : () => {};
        const onPurchaseCredits = typeof options.onPurchaseCredits === 'function'
            ? options.onPurchaseCredits
            : null;
        const elements = options.elements || {};
        const balanceBar = elements.balanceBar || null;
        const balanceToggle = elements.balanceToggle || null;
        const balanceActionItem = elements.balanceActionItem || null;
        const balanceOpenSettingsButton = elements.balanceOpenSettingsButton || null;

        let balancePollTimer = null;
        let balancePollIntervalMs = 0;
        let settlementTimer = null;
        let settlementRetryIndex = 0;
        let sessionCostTimer = null;
        let fetchSeq = 0;
        let latestAppliedFetchSeq = 0;

        // Run-level ("This session") display state, accumulated piecewise so
        // switching translation mode or rate never rewrites historical cost.
        let sessionAccumMs = 0;
        let sessionRunSince = null;
        let sessionAccruedSttCost = 0;
        let sessionSegmentRate = 0;
        let pricePerSecond = 0;
        let priceLoaded = false;
        let sessionLlmCost = 0;
        let sessionHadLlmCost = false;
        let speakSessionSttCost = 0;
        let speakSessionLlmCost = 0;
        let speakSessionTotalCost = 0;
        let speakBaselineSttCost = 0;
        let speakBillingProvider = '';
        let speakBillingSessionId = '';
        const runStreamIds = new Set();
        let runSettledSttCost = 0;

        // Server balance snapshot & unsettled stream ledger.
        let lastBalanceData = null;
        let balanceBaseline = null;
        let balanceBaselineSttCost = 0;
        let balanceBaselineLlmCost = 0;
        let legacyLlmPrepaid = 0;
        let legacyLlmSubscription = 0;
        let legacyLlmUnclassified = 0;
        let legacyPendingHold = null;

        // Keyed by server public session_id: every open or closing-unsettled
        // relay stream owned by this client.
        const trackedStreams = new Map();
        let activePrimaryStreamId = null;

        let firstRedeemBonusCredits = 0;
        let firstRedeemBonusEligible = false;
        let initialized = false;
        let expanded = true;
        let toggleAvailable = false;

        function showToggleIfNeeded() {
            if (!balanceBar || !balanceToggle || toggleAvailable || balanceBar.hidden || !expanded) return;
            const rowTops = [];
            for (const item of balanceBar.querySelectorAll('.balance-item')) {
                if (item.hidden) continue;
                const rect = item.getBoundingClientRect();
                if (rect.width <= 0 || rect.height <= 0) continue;
                if (!rowTops.some((top) => Math.abs(top - rect.top) < 2)) rowTops.push(rect.top);
                if (rowTops.length < 3) continue;
                toggleAvailable = true;
                balanceBar.classList.add('has-toggle');
                balanceToggle.hidden = false;
                break;
            }
        }

        function setExpanded(value) {
            expanded = !!value;
            if (balanceBar) {
                balanceBar.classList.toggle('is-collapsed', !expanded);
                const balanceItem = documentRef.getElementById('balanceItem');
                if (balanceItem) balanceItem.hidden = false;
                for (const id of ['freePools', 'subscriptionPools', 'llmSubscriptionPools']) {
                    const item = documentRef.getElementById(id);
                    if (item) item.hidden = !expanded;
                }
            }
            if (balanceActionItem) {
                balanceActionItem.hidden = !expanded || !lastBalanceData || !balanceIsLow();
            }
            if (balanceToggle) {
                const label = t(expanded ? 'balance_collapse' : 'balance_expand');
                balanceToggle.setAttribute('aria-expanded', String(expanded));
                balanceToggle.setAttribute('aria-label', label);
                balanceToggle.title = label;
            }
        }

        function toggleExpanded() {
            setExpanded(!expanded);
        }

        function runtimeState() {
            const value = getRuntimeState();
            return value && typeof value === 'object' ? value : {};
        }

        function setText(id, value) {
            const element = documentRef && documentRef.getElementById(id);
            if (element && element.textContent !== value) element.textContent = value;
        }

        function formatCredits(value) {
            return Billing.formatCredits(value);
        }

        function formatWholeCredits(value) {
            if (root.TierPolicy && typeof root.TierPolicy.formatWholeCredits === 'function') {
                return root.TierPolicy.formatWholeCredits(value);
            }
            if (value === null || value === undefined) return '—';
            const number = Number(value);
            if (!Number.isFinite(number)) return '—';
            return Math.floor(Math.max(0, number)).toLocaleString('en-US');
        }

        function translateDurationFallback(key, vars, fallback) {
            const val = t(key, vars);
            return val && val !== key && !String(val).startsWith(`${key}:`) ? val : fallback;
        }

        function formatQuotaDuration(remainingCredits, rate, unlimited, { includeSeconds = false, topTwoUnits = false } = {}) {
            const unlimitedLabel = t('balance_free_unlimited');
            if (root.TierPolicy && typeof root.TierPolicy.formatQuotaDuration === 'function') {
                return root.TierPolicy.formatQuotaDuration(remainingCredits, rate, {
                    unlimited,
                    unlimitedLabel,
                    t,
                    includeSeconds,
                    topTwoUnits,
                });
            }
            if (unlimited || remainingCredits === null || remainingCredits === undefined) return unlimitedLabel;
            const rem = Math.max(0, Number(remainingCredits) || 0);
            const r = Number(rate) > 0 ? Number(rate) : 0.25;
            if (topTwoUnits) {
                const totalSeconds = rem <= 0 ? 0 : Math.floor(rem / r + 1e-9);
                const h = Math.floor(totalSeconds / 3600);
                const m = Math.floor((totalSeconds % 3600) / 60);
                const s = totalSeconds % 60;
                if (h > 0) return translateDurationFallback('duration_hm', { h, m }, `${h}h ${m}m`);
                if (m > 0) return translateDurationFallback('duration_min_s', { m, s }, `${m}m ${s}s`);
                return translateDurationFallback('duration_s', { s }, `${s}s`);
            }
            if (includeSeconds) {
                const totalSeconds = rem <= 0 ? 0 : Math.floor(rem / r + 1e-9);
                const h = Math.floor(totalSeconds / 3600);
                const m = Math.floor((totalSeconds % 3600) / 60);
                const s = totalSeconds % 60;
                if (h > 0) return translateDurationFallback('duration_hms', { h, m, s }, `${h}h ${m}m ${s}s`);
                return translateDurationFallback('duration_ms', { m, s }, `${m}m ${s}s`);
            }
            if (rem <= 0) return translateDurationFallback('duration_zero', {}, '0m');
            const mins = Math.floor(rem / (r * 60));
            if (mins <= 0) return translateDurationFallback('duration_lt1m', {}, '<1m');
            const h = Math.floor(mins / 60);
            const m = mins % 60;
            if (h > 0 && m > 0) return translateDurationFallback('duration_hm', { h, m }, `${h}h ${m}m`);
            if (h > 0) return translateDurationFallback('duration_h', { h }, `${h}h`);
            return translateDurationFallback('duration_m', { m }, `${m}m`);
        }

        function balanceBarShouldShow() {
            const current = runtimeState();
            return current.connectionMode === 'relay'
                && (!!current.backendLoggedIn || !!current.hasToken);
        }

        function hasActiveTrackedStream() {
            for (const stream of trackedStreams.values()) {
                if (stream.active) return true;
            }
            return false;
        }

        function hasClosingTrackedStream() {
            for (const stream of trackedStreams.values()) {
                if (!stream.active) return true;
            }
            return false;
        }

        function balanceIsMetering() {
            return sessionRunSince != null || hasActiveTrackedStream();
        }

        function desiredBalancePollMs() {
            return balanceIsMetering() ? ACTIVE_POLL_MS : IDLE_POLL_MS;
        }

        function cancelSettlementPoll() {
            if (settlementTimer) {
                clearTimeoutRef(settlementTimer);
                settlementTimer = null;
            }
            settlementRetryIndex = 0;
        }

        function scheduleSettlementPoll(resetBackoff = false) {
            if (!balanceBarShouldShow()) {
                cancelSettlementPoll();
                return;
            }
            if (resetBackoff) {
                if (settlementTimer) {
                    clearTimeoutRef(settlementTimer);
                    settlementTimer = null;
                }
                settlementRetryIndex = 0;
            }
            if (settlementTimer) return;
            if (settlementRetryIndex >= SETTLEMENT_RETRY_DELAYS_MS.length) return;
            const delayMs = SETTLEMENT_RETRY_DELAYS_MS[settlementRetryIndex];
            settlementRetryIndex += 1;
            settlementTimer = setTimeoutRef(() => {
                settlementTimer = null;
                if (!hasClosingTrackedStream() && !legacyPendingHold) return;
                void fetchBalance();
            }, delayMs);
        }

        function startBalancePolling({ immediate = true } = {}) {
            if (immediate) void fetchBalance();
            scheduleBalancePolling();
        }

        function scheduleBalancePolling() {
            if (!balanceBarShouldShow()) {
                stopBalancePolling();
                return;
            }
            const desired = desiredBalancePollMs();
            if (balancePollTimer && balancePollIntervalMs === desired) return;
            if (balancePollTimer) clearIntervalRef(balancePollTimer);
            balancePollIntervalMs = desired;
            balancePollTimer = setIntervalRef(fetchBalance, desired);
        }

        function stopBalancePolling() {
            if (balancePollTimer) {
                clearIntervalRef(balancePollTimer);
                balancePollTimer = null;
            }
            balancePollIntervalMs = 0;
            cancelSettlementPoll();
        }

        function ensureSessionCostTimer() {
            if (balanceIsMetering()) {
                if (!sessionCostTimer) {
                    sessionCostTimer = setIntervalRef(renderBalanceView, 1000);
                }
            } else if (sessionCostTimer) {
                clearIntervalRef(sessionCostTimer);
                sessionCostTimer = null;
            }
        }

        function updateBalanceBarVisibility() {
            if (!balanceBar) return;
            if (balanceBarShouldShow()) {
                setText('balanceLabel', t('balance_label'));
                const sessionItemEl = documentRef && documentRef.getElementById('sessionItem');
                if (sessionItemEl) sessionItemEl.hidden = true;
                balanceBar.hidden = false;
                showToggleIfNeeded();
                startBalancePolling();
            } else {
                balanceBar.hidden = true;
                stopBalancePolling();
            }
        }

        function freePoolLabel(period) {
            if (period === 'weekly') return t('balance_free_week');
            if (period === 'monthly') return t('balance_free_month');
            return t('balance_free_day');
        }

        function freePoolPeriodShort(period) {
            if (period === 'weekly') return t('free_period_week');
            if (period === 'monthly') return t('free_period_month');
            return t('free_period_day');
        }

        function freePoolsSummary(pools) {
            if (!Array.isArray(pools) || !pools.length) return '';
            return pools
                .map((pool) => `${freePoolPeriodShort(pool.period)} ${pool.unlimited
                    ? t('balance_free_unlimited')
                    : formatCredits(pool.max_credits)}`)
                .join(' / ');
        }

        function freePoolValue(pool) {
            if (pool.unlimited) return t('balance_free_unlimited');
            return t('balance_free_remaining', {
                remaining: formatCredits(pool.remaining),
                cap: formatCredits(pool.max_credits),
            });
        }

        const QUOTA_RING_RADIUS = 6.5;
        const QUOTA_RING_CIRCUMFERENCE = 2 * Math.PI * QUOTA_RING_RADIUS;

        function createQuotaRingSvg(ratioValue) {
            const SVG_NS = 'http://www.w3.org/2000/svg';
            const svg = documentRef.createElementNS(SVG_NS, 'svg');
            svg.setAttribute('viewBox', '0 0 18 18');
            svg.setAttribute('aria-hidden', 'true');

            const outline = documentRef.createElementNS(SVG_NS, 'circle');
            outline.setAttribute('cx', '9');
            outline.setAttribute('cy', '9');
            outline.setAttribute('r', '8');
            outline.setAttribute('class', 'quota-ring-outline');

            const used = documentRef.createElementNS(SVG_NS, 'circle');
            used.setAttribute('cx', '9');
            used.setAttribute('cy', '9');
            used.setAttribute('r', String(QUOTA_RING_RADIUS));
            used.setAttribute('class', 'quota-ring-used');

            const remaining = documentRef.createElementNS(SVG_NS, 'circle');
            remaining.setAttribute('cx', '9');
            remaining.setAttribute('cy', '9');
            remaining.setAttribute('r', String(QUOTA_RING_RADIUS));
            remaining.setAttribute('class', 'quota-ring-remaining');
            remaining.setAttribute('transform', 'rotate(-90 9 9)');
            remaining.setAttribute('stroke-dasharray', QUOTA_RING_CIRCUMFERENCE.toFixed(2));

            svg.append(outline, used, remaining);
            updateQuotaRingSvg(svg, ratioValue);
            return svg;
        }

        function updateQuotaRingSvg(svg, ratioValue) {
            const ratio = Math.max(0, Math.min(1, Number.isFinite(Number(ratioValue)) ? Number(ratioValue) : 0));
            const nextClass = ratio > 0 && ratio <= 0.15 ? 'quota-ring is-low' : 'quota-ring';
            if (svg.getAttribute('class') !== nextClass) svg.setAttribute('class', nextClass);
            const remaining = svg.querySelector('.quota-ring-remaining');
            if (remaining) {
                const offset = (QUOTA_RING_CIRCUMFERENCE * (1 - ratio)).toFixed(2);
                if (remaining.getAttribute('stroke-dashoffset') !== offset) {
                    remaining.setAttribute('stroke-dashoffset', offset);
                }
            }
        }

        function renderBalanceItems(container, entries) {
            if (!container) return;
            const count = entries.length;
            if (count === 0) {
                if (container.childNodes.length > 0) container.innerHTML = '';
                return;
            }
            const existing = container.children;
            const canReuse = existing.length === count && Array.from(existing).every((el, idx) => {
                if (el.className !== 'balance-item') return false;
                const wantsRing = entries[idx].ringRatio !== undefined;
                if (wantsRing) {
                    return el.children.length === 3
                        && el.children[0].className === 'balance-label'
                        && el.children[1].tagName.toLowerCase() === 'svg'
                        && el.children[2].className === 'balance-value';
                }
                return el.children.length === 2
                    && el.children[0].className === 'balance-label'
                    && el.children[1].className === 'balance-value';
            });
            if (canReuse) {
                for (let index = 0; index < count; index += 1) {
                    const entry = entries[index];
                    const wantsRing = entry.ringRatio !== undefined;
                    const labelEl = existing[index].children[0];
                    const valueEl = existing[index].children[wantsRing ? 2 : 1];
                    if (labelEl.textContent !== entry.label) {
                        labelEl.textContent = entry.label;
                    }
                    if (wantsRing) {
                        updateQuotaRingSvg(existing[index].children[1], entry.ringRatio);
                    }
                    if (valueEl.textContent !== entry.value) {
                        valueEl.textContent = entry.value;
                    }
                }
                return;
            }
            container.innerHTML = '';
            for (const entry of entries) {
                const item = documentRef.createElement('span');
                item.className = 'balance-item';
                const label = documentRef.createElement('span');
                label.className = 'balance-label';
                label.textContent = entry.label;
                const value = documentRef.createElement('span');
                value.className = 'balance-value';
                value.textContent = entry.value;
                if (entry.ringRatio !== undefined) {
                    item.append(label, createQuotaRingSvg(entry.ringRatio), value);
                } else {
                    item.append(label, value);
                }
                container.appendChild(item);
            }
        }

        function renderFreePools(container, pools) {
            if (!container) return;
            if (!Array.isArray(pools) || !pools.length) {
                renderBalanceItems(container, []);
                return;
            }
            renderBalanceItems(container, pools.map((pool) => ({
                label: freePoolLabel(pool.period),
                value: freePoolValue(pool),
            })));
        }

        function subscriptionPoolLabel(period) {
            if (period === 'weekly') return t('balance_subscription_week');
            if (period === 'monthly') return t('balance_subscription_month');
            return t('balance_subscription_day');
        }

        function subscriptionPoolValue(pool) {
            if (Billing.subscriptionIsUnlimited(pool)) return t('balance_free_unlimited');
            return t('balance_free_remaining', {
                remaining: formatCredits(pool.remaining_credits),
                cap: formatCredits(pool.quota_credits),
            });
        }

        function formatExpiry(value) {
            if (!value) return '';
            const parsed = new Date(value);
            if (Number.isNaN(parsed.getTime())) return '';
            return parsed.toLocaleDateString();
        }

        /**
         * Unlike the free pools this renders nothing when there is no
         * subscription: a missing free allowance is worth telling the user
         * about, not having bought a plan is not.
         */
        function renderSubscriptionPools(container, pools, { detailed = false, llm = false } = {}) {
            if (!container) return;
            if (!Array.isArray(pools) || !pools.length) {
                renderBalanceItems(container, []);
                return;
            }
            renderBalanceItems(container, pools.map((pool) => {
                const periodLabel = llm
                    ? `LLM ${subscriptionPoolLabel(pool.period)}`
                    : subscriptionPoolLabel(pool.period);
                const label = detailed && pool.plan_name
                    ? `${root.ContentI18n ? root.ContentI18n.localizedField(pool, 'plan_name', (root.I18N || {}).lang || 'en') : pool.plan_name} · ${periodLabel}`
                    : periodLabel;
                const expiry = detailed ? formatExpiry(pool.expires_at) : '';
                const poolValue = llm
                    ? ((Billing.llmSubscriptionIsUnlimited
                        ? Billing.llmSubscriptionIsUnlimited(pool)
                        : (pool.unlimited || Number(pool.max_credits) < 0))
                        ? t('balance_free_unlimited')
                        : t('balance_free_remaining', {
                            remaining: formatCredits(pool.remaining), cap: formatCredits(pool.max_credits),
                        }))
                    : subscriptionPoolValue(pool);
                return {
                    label,
                    value: expiry
                        ? `${poolValue} (${t('balance_subscription_expires', { date: expiry })})`
                        : poolValue,
                };
            }));
        }

        function sttRateMultiplier() {
            const current = runtimeState();
            return Billing.sttRateMultiplier({
                translationProvider: current.translationProvider,
                uiTranslationMode: current.uiTranslationMode,
                translationUiMode: current.translationUiMode,
                sonioxNoTranslationFactor: current.sonioxNoTranslationFactor,
            });
        }

        function effectivePricePerSecond() {
            return Billing.effectivePricePerSecond(pricePerSecond, sttRateMultiplier());
        }

        function streamRate(stream) {
            if (stream.serverPricePerSecond != null && Number.isFinite(stream.serverPricePerSecond)) {
                return Math.max(0, stream.serverPricePerSecond);
            }
            if (stream.provider === 'local') return 0;
            const factor = Number.isFinite(stream.billingFactor) && stream.billingFactor >= 0
                ? stream.billingFactor
                : sttRateMultiplier();
            return Math.max(0, Billing.effectivePricePerSecond(pricePerSecond, factor));
        }

        function commitRunSegment(atMs = now()) {
            if (sessionRunSince == null) return;
            const elapsed = Math.max(0, atMs - sessionRunSince);
            if (elapsed > 0) {
                sessionAccumMs += elapsed;
                sessionAccruedSttCost += (elapsed / 1000) * Math.max(0, sessionSegmentRate);
                sessionRunSince = atMs;
            }
        }

        function commitStreamSegment(stream, atMs = now()) {
            if (!stream || stream.segmentStartMs == null) return;
            const elapsed = Math.max(0, atMs - stream.segmentStartMs);
            if (elapsed > 0) {
                stream.accruedSttCost += (elapsed / 1000) * Math.max(0, stream.segmentRate);
                stream.segmentStartMs = atMs;
            }
        }

        function syncPiecewiseRate(atMs = now()) {
            const nextRate = Math.max(0, effectivePricePerSecond());
            if (sessionRunSince != null) {
                if (!priceLoaded && sessionSegmentRate === 0 && nextRate > 0) {
                    sessionSegmentRate = nextRate;
                } else if (Math.abs(nextRate - sessionSegmentRate) > 1e-12) {
                    commitRunSegment(atMs);
                    sessionSegmentRate = nextRate;
                }
            }
            for (const stream of trackedStreams.values()) {
                if (!stream.active || stream.segmentStartMs == null) continue;
                const desired = streamRate(stream);
                if (!stream.rateLocked && stream.segmentRate === 0 && desired > 0) {
                    stream.segmentRate = desired;
                    stream.rateLocked = true;
                } else if (Math.abs(desired - stream.segmentRate) > 1e-12) {
                    commitStreamSegment(stream, atMs);
                    stream.segmentRate = desired;
                }
            }
        }

        function streamSttCost(stream, atMs = now()) {
            if (stream.serverSyncedAt != null && stream.serverSttCost != null) {
                if (!stream.active || stream.final) {
                    return Math.max(0, stream.serverSttCost);
                }
                const deltaSec = Math.max(0, Math.round((atMs - stream.serverSyncedAt) / 1000));
                return Math.max(0, stream.serverSttCost + deltaSec * streamRate(stream));
            }
            let total = Math.max(0, stream.accruedSttCost);
            if (stream.active && stream.segmentStartMs != null) {
                const deltaSec = Math.max(0, Math.round((atMs - stream.segmentStartMs) / 1000));
                total += deltaSec * Math.max(0, stream.segmentRate);
            }
            return total;
        }

        function streamLlmSpend(stream) {
            if (stream.serverLlmTotal != null && stream.serverLlmTotal >= stream.llmTotal - 1e-9) {
                return {
                    total: Math.max(0, stream.serverLlmTotal),
                    breakdown: {
                        prepaidCredits: Math.max(0, stream.serverLlmPrepaid || 0),
                        subscriptionCredits: Math.max(0, stream.serverLlmSubscription || 0),
                        unclassifiedCredits: 0,
                    },
                };
            }
            if (stream.llmExactPrepaid > 0 || stream.llmExactSubscription > 0) {
                return {
                    total: Math.max(0, stream.llmTotal),
                    breakdown: {
                        prepaidCredits: Math.max(0, stream.llmExactPrepaid),
                        subscriptionCredits: Math.max(0, stream.llmExactSubscription),
                        unclassifiedCredits: Math.max(0, stream.llmUnclassified),
                    },
                };
            }
            return {
                total: Math.max(0, stream.llmTotal),
                breakdown: null,
            };
        }

        function sessionElapsedMs(atMs = now()) {
            let total = sessionAccumMs;
            if (sessionRunSince != null) total += Math.max(0, atMs - sessionRunSince);
            return total;
        }

        function estimatedSessionCost(atMs = now()) {
            syncPiecewiseRate(atMs);
            if (runStreamIds.size > 0 || runSettledSttCost > 0) {
                let total = runSettledSttCost;
                for (const id of runStreamIds) {
                    const stream = trackedStreams.get(id);
                    if (stream) total += streamSttCost(stream, atMs);
                }
                return Math.max(0, total);
            }
            let total = sessionAccruedSttCost;
            if (sessionRunSince != null) {
                const elapsed = Math.max(0, atMs - sessionRunSince);
                total += Math.round(elapsed / 1000) * Math.max(0, sessionSegmentRate);
            }
            return Math.max(0, total);
        }

        function legacyLlmBreakdown() {
            const pendingLlm = Math.max(0, sessionLlmCost - balanceBaselineLlmCost);
            if (pendingLlm <= 0) return null;
            if (legacyLlmPrepaid <= 0 && legacyLlmSubscription <= 0) return null;
            const totalRecorded = legacyLlmPrepaid + legacyLlmSubscription + legacyLlmUnclassified;
            if (totalRecorded <= 0) return null;
            const ratio = Math.min(1, pendingLlm / totalRecorded);
            return {
                prepaidCredits: legacyLlmPrepaid * ratio,
                subscriptionCredits: legacyLlmSubscription * ratio,
                unclassifiedCredits: legacyLlmUnclassified * ratio,
            };
        }

        /**
         * Checked against the live view so it flips mid-session, not only on
         * poll. Without a known rate there is no way to price the remaining
         * seconds, so fall back to the plain "nothing left" test.
         */
        function balanceIsLow() {
            const view = currentBalanceView();
            const rate = effectivePricePerSecond();
            if (!Number.isFinite(rate) || rate <= 0) return Billing.isAccountExhausted(view);
            return Billing.isBalanceLow(view, rate, LOW_BALANCE_SECONDS);
        }

        function canPurchaseCredits() {
            return !!onPurchaseCredits && !!runtimeState().creditsPurchaseUrl;
        }

        function applyTrackedStreamsToSnapshot(base, atMs = now()) {
            let view = base;
            const baseProvider = base && base.provider ? String(base.provider).trim().toLowerCase() : '';
            for (const stream of trackedStreams.values()) {
                const streamProvider = stream.provider ? String(stream.provider).trim().toLowerCase() : '';
                const sameProvider = !baseProvider || !streamProvider || streamProvider === baseProvider;
                const hasProviderSlice = !!(
                    streamProvider
                    && base
                    && ((base.provider_summaries && base.provider_summaries[streamProvider])
                        || (streamProvider === 'gemini' && base.gemini_summary))
                );
                const sttTotal = streamSttCost(stream, atMs);
                if (sttTotal > 0) {
                    if (sameProvider || hasProviderSlice) {
                        const targetProvider = streamProvider || baseProvider || undefined;
                        if (stream.serverSyncedAt != null && stream.serverSttBreakdown) {
                            const extraDelta = Math.max(0, sttTotal - (stream.serverSttCost || 0));
                            view = Billing.applyEstimatedDeduction(view, 0, {
                                nowMs: atMs,
                                provider: targetProvider,
                                breakdown: stream.serverSttBreakdown,
                            });
                            if (extraDelta > 0) {
                                view = Billing.applyEstimatedDeduction(view, extraDelta, {
                                    nowMs: atMs,
                                    provider: targetProvider,
                                });
                            }
                        } else {
                            view = Billing.applyEstimatedDeduction(view, sttTotal, {
                                nowMs: atMs,
                                provider: targetProvider,
                            });
                        }
                    } else if (stream.serverSttBreakdown && stream.serverSttBreakdown.prepaidCredits > 0) {
                        // A closing stream from a different provider only shares prepaid balance.
                        view = Billing.applyEstimatedDeduction(view, 0, {
                            nowMs: atMs,
                            breakdown: {
                                freeCredits: {},
                                subscriptionCredits: 0,
                                prepaidCredits: stream.serverSttBreakdown.prepaidCredits,
                            },
                        });
                    }
                }
                const llm = streamLlmSpend(stream);
                if (llm.total > 0) {
                    view = Billing.applyEstimatedLlmDeduction(view, llm.total, {
                        nowMs: atMs,
                        breakdown: llm.breakdown,
                    });
                }
            }
            return view;
        }

        function applySpeakBillingDelta(view, atMs = now()) {
            if (!view) return view;
            const speakDelta = Math.max(0, speakSessionSttCost - speakBaselineSttCost);
            if (speakDelta <= 0) return view;
            if (speakBillingSessionId && trackedStreams.has(speakBillingSessionId)) return view;
            const targetProvider = String(speakBillingProvider || runtimeState().speakProvider || '').trim().toLowerCase();
            return Billing.applyEstimatedDeduction(view, speakDelta, {
                nowMs: atMs,
                provider: targetProvider || undefined,
            });
        }

        function currentBalanceView() {
            const atMs = now();
            syncPiecewiseRate(atMs);
            if (trackedStreams.size > 0) {
                const base = balanceBaseline || lastBalanceData;
                if (!base) return null;
                return applySpeakBillingDelta(applyTrackedStreamsToSnapshot(base, atMs), atMs);
            }
            if (legacyPendingHold && atMs < legacyPendingHold.expiresAt) {
                return legacyPendingHold.viewSnapshot;
            }
            const view = Billing.currentBalanceView({
                balanceBaseline,
                lastBalanceData,
                estimatedCost: Math.max(0, estimatedSessionCost(atMs) - balanceBaselineSttCost),
                sessionLlmCost: Math.max(0, sessionLlmCost - balanceBaselineLlmCost),
                llmBreakdown: legacyLlmBreakdown(),
                nowMs: atMs,
            });
            return applySpeakBillingDelta(view, atMs);
        }

        function reanchorBalance(data) {
            const atMs = now();
            balanceBaseline = data;
            balanceBaselineSttCost = estimatedSessionCost(atMs);
            balanceBaselineLlmCost = sessionLlmCost;
            speakBaselineSttCost = speakSessionSttCost;
            legacyLlmPrepaid = 0;
            legacyLlmSubscription = 0;
            legacyLlmUnclassified = 0;
        }

        function updateSessionCostDisplay() {
            const atMs = now();
            const rate = effectivePricePerSecond();
            const sttCost = estimatedSessionCost(atMs);
            const displayRate = rate > 0 ? rate : sessionSegmentRate;
            if (sessionHadLlmCost || sessionLlmCost > 0) {
                const sttString = Billing.formatSessionCost(sttCost, displayRate);
                const sttRounded = Number(sttString);
                const llmCost = Math.max(0, sessionLlmCost);
                const total = (Number.isFinite(sttRounded) ? sttRounded : 0) + llmCost;
                const totalString = (Math.round(total * 100) / 100).toFixed(2);
                const llmString = (Math.round(llmCost * 100) / 100).toFixed(2);
                setText('sessionValue', `${totalString} (${sttString} + LLM ${llmString})`);
            } else {
                setText('sessionValue', Billing.formatSessionCost(sttCost, displayRate));
            }
        }

        function topBarQuotaLabel(quota) {
            if (!quota) return '';
            const period = quota.period || 'daily';
            if (quota.kind === 'subscription') {
                if (period === 'weekly') return t('balance_quota_sub_week');
                if (period === 'monthly') return t('balance_quota_sub_month');
                return t('balance_quota_sub_today');
            }
            if (period === 'weekly') return t('balance_quota_free_week');
            if (period === 'monthly') return t('balance_quota_free_month');
            return t('balance_quota_free_today');
        }

        function resetHintForPeriod(period) {
            if (period === 'weekly') return t('balance_tooltip_weekly_reset');
            if (period === 'monthly') return t('balance_tooltip_monthly_reset');
            return t('balance_tooltip_daily_reset');
        }

        function quotaRingRatio(quota) {
            if (root.TierPolicy && typeof root.TierPolicy.computeQuotaRingRatio === 'function') {
                return root.TierPolicy.computeQuotaRingRatio(quota);
            }
            if (!quota) return 0;
            if (quota.unlimited || quota.remaining === null || quota.remaining === undefined) return 1;
            const cap = Number(quota.quota);
            const rem = Math.max(0, Number(quota.remaining) || 0);
            if (Number.isFinite(cap) && cap > 0) return Math.max(0, Math.min(1, rem / cap));
            return rem > 0 ? 1 : 0;
        }

        function subscriptionDaysLeft(expiresAt, atMs) {
            if (root.TierPolicy && typeof root.TierPolicy.computeSubscriptionDaysLeft === 'function') {
                return root.TierPolicy.computeSubscriptionDaysLeft(expiresAt, atMs);
            }
            if (!expiresAt) return null;
            const expiryMs = Date.parse(expiresAt);
            if (!Number.isFinite(expiryMs)) return null;
            const diff = expiryMs - atMs;
            return diff <= 0 ? 0 : Math.max(1, Math.ceil(diff / 86_400_000));
        }

        function providerDisplayName(provider) {
            const p = String(provider || '').trim().toLowerCase();
            if (p === 'soniox') return 'Soniox';
            if (p === 'gemini') return 'Gemini';
            if (p === 'qwen') return 'Qwen';
            if (p === 'local') return t('provider_local');
            return provider ? String(provider) : '';
        }

        function resolveQuotaTierName(quota) {
            if (!quota) return '';
            if (quota.kind === 'subscription') {
                if (quota.pool && quota.pool.plan_name) {
                    return root.ContentI18n
                        ? root.ContentI18n.localizedField(quota.pool, 'plan_name', (root.I18N || {}).lang || 'en')
                        : quota.pool.plan_name;
                }
                return topBarQuotaLabel(quota);
            }
            return t('balance_tooltip_free_tier');
        }

        function buildQuotaTooltipLines(entry, { isDual = false, atMs = now() } = {}) {
            const quota = entry && entry.quota;
            if (!quota) return [];
            const lines = [];
            const tierName = resolveQuotaTierName(quota);
            const providerName = providerDisplayName(quota.provider);
            if (isDual) {
                const roleLabel = entry.role === 'speak'
                    ? t('balance_quota_speak_short')
                    : t('balance_quota_listen_short');
                const providerPart = providerName ? ` (${providerName})` : '';
                lines.push(`${roleLabel}${providerPart} · ${tierName}`);
            } else if (quota.kind === 'subscription') {
                if (tierName) {
                    lines.push(t('balance_tooltip_sub_plan', { plan: tierName }));
                }
            } else {
                const tierLabel = providerName ? `${tierName} (${providerName})` : tierName;
                lines.push(t('balance_tooltip_tier', { tier: tierLabel }));
            }

            if (quota.unlimited) {
                lines.push(t('balance_tooltip_quota_total', { time: t('balance_free_unlimited') }));
            } else {
                const totalCredits = Math.max(0, Number(
                    quota.quota
                    ?? (quota.pool && (quota.pool.quota_credits ?? quota.pool.max_credits))
                    ?? 0
                ));
                const remCredits = Math.max(0, Number(quota.remaining ?? 0));
                const usedCredits = Math.max(0, totalCredits - remCredits);
                lines.push(t('balance_tooltip_quota_total', { time: formatQuotaDuration(totalCredits, quota.pricePerSecond, false, { includeSeconds: true }) }));
                lines.push(t('balance_tooltip_quota_used', { time: formatQuotaDuration(usedCredits, quota.pricePerSecond, false, { includeSeconds: true }) }));
                lines.push(t('balance_tooltip_quota_remaining', { time: formatQuotaDuration(remCredits, quota.pricePerSecond, false, { includeSeconds: true }) }));
            }

            if (quota.kind === 'subscription' && quota.pool) {
                const expiryIso = quota.expiresAt || quota.pool.expires_at;
                const expiry = formatExpiry(expiryIso);
                const daysLeft = subscriptionDaysLeft(expiryIso, atMs);
                if (daysLeft !== null && expiry) {
                    lines.push(t('balance_tooltip_days_left', { days: daysLeft, date: expiry }));
                } else if (expiry) {
                    lines.push(t('balance_tooltip_expires', { date: expiry }));
                }
            }
            lines.push(resetHintForPeriod(quota.period));
            return lines;
        }

        function buildBalanceTooltip(view, quotaResult) {
            const atMs = now();
            const rate = effectivePricePerSecond();
            const sttCost = estimatedSessionCost(atMs);
            const displayRate = rate > 0 ? rate : sessionSegmentRate;
            const listenTotal = sttCost + Math.max(0, sessionLlmCost);
            const listenCostStr = (sessionHadLlmCost || sessionLlmCost > 0)
                ? (Math.round(listenTotal * 100) / 100).toFixed(2)
                : Billing.formatSessionCost(sttCost, displayRate);
            const sections = [];
            const entries = quotaResult && Array.isArray(quotaResult.entries)
                ? quotaResult.entries
                : (quotaResult && quotaResult.kind ? [{ role: 'listen', quota: quotaResult }] : []);
            const isDual = entries.length > 1;
            for (const entry of entries) {
                const block = buildQuotaTooltipLines(entry, { isDual, atMs });
                if (block.length > 0) sections.push(block.join('\n'));
            }
            const costLines = [t('balance_tooltip_listen', { cost: listenCostStr })];
            const current = runtimeState();
            if (speakSessionTotalCost > 0 || current.vrchatPackEnabled) {
                const speakStr = (Math.round(Math.max(0, speakSessionTotalCost) * 100) / 100).toFixed(2);
                costLines.push(t('balance_tooltip_speak', { cost: speakStr }));
            }
            sections.push(costLines.join('\n'));
            return sections.join('\n──────────\n');
        }

        function resolveActiveTopBarQuotas(view) {
            const current = runtimeState();
            const listenEnabled = current.listenEnabled !== false;
            const listenProvider = current.translationProvider || (view && view.provider) || null;
            const speakEnabled = !!current.speakEnabled;
            const speakProvider = current.speakProvider || null;
            if (root.TierPolicy && typeof root.TierPolicy.resolveActiveTopBarQuotas === 'function') {
                return root.TierPolicy.resolveActiveTopBarQuotas(view, {
                    nowMs: now(),
                    listenEnabled,
                    listenProvider,
                    speakEnabled,
                    speakProvider,
                });
            }
            const single = resolveTopBarQuota(view);
            return single
                ? { mode: 'single', entries: [{ role: 'listen', quota: single }] }
                : { mode: 'none', entries: [] };
        }

        function resolveTopBarQuota(view) {
            if (root.TierPolicy && typeof root.TierPolicy.resolveTopBarQuota === 'function') {
                return root.TierPolicy.resolveTopBarQuota(view, { nowMs: now() });
            }
            if (!view) return null;
            const subs = Array.isArray(view.subscriptions) ? view.subscriptions : [];
            if (subs.length > 0) {
                const daily = subs.find((p) => p.period === 'daily') || subs[0];
                const unlimited = Billing.subscriptionIsUnlimited(daily);
                return {
                    kind: 'subscription',
                    period: daily.period || 'daily',
                    remaining: unlimited ? null : Math.max(0, Number(daily.remaining_credits || 0)),
                    quota: unlimited ? null : Math.max(0, Number(daily.quota_credits || 0)),
                    unlimited,
                    pricePerSecond: Number(view.price_per_second) || 0.25,
                    pool: daily,
                    expiresAt: daily.expires_at || null,
                };
            }
            const freePools = view.free && Array.isArray(view.free.pools) ? view.free.pools : [];
            if (freePools.length > 0) {
                const daily = freePools.find((p) => p.period === 'daily') || freePools[0];
                const unlimited = !!daily.unlimited || daily.remaining === null || Number(daily.max_credits) < 0;
                return {
                    kind: 'free',
                    period: daily.period || 'daily',
                    remaining: unlimited ? null : Math.max(0, Number(daily.remaining || 0)),
                    quota: unlimited ? null : Math.max(0, Number(daily.max_credits || 0)),
                    unlimited,
                    pricePerSecond: Number(view.price_per_second) || 0.25,
                    pool: daily,
                    expiresAt: null,
                };
            }
            return null;
        }

        function renderBalanceView() {
            updateSessionCostDisplay();
            const view = currentBalanceView();
            if (!view) return;
            setText('balanceLabel', t('balance_label'));
            setText('balanceValue', formatWholeCredits(view.prepaid_balance));
            setText('sessionLabel', t('balance_session'));
            const sessionItemEl = documentRef && documentRef.getElementById('sessionItem');
            if (sessionItemEl) {
                sessionItemEl.hidden = true;
            }
            if (balanceOpenSettingsButton) {
                const actionText = t(canPurchaseCredits() ? 'balance_topup_btn' : 'open_settings');
                if (balanceOpenSettingsButton.textContent !== actionText) {
                    balanceOpenSettingsButton.textContent = actionText;
                }
            }
            if (balanceActionItem) {
                balanceActionItem.hidden = !expanded || !balanceIsLow();
            }
            const activeQuotas = resolveActiveTopBarQuotas(view);
            const freeContainer = documentRef && documentRef.getElementById('freePools');
            const subContainer = documentRef && documentRef.getElementById('subscriptionPools');
            const llmContainer = documentRef && documentRef.getElementById('llmSubscriptionPools');
            if (balanceBar) {
                balanceBar.classList.toggle('is-dual-quota', activeQuotas.mode === 'dual');
            }
            if (activeQuotas.mode === 'dual' && activeQuotas.entries.length === 2) {
                const listenQuota = activeQuotas.entries[0].quota;
                const speakQuota = activeQuotas.entries[1].quota;
                renderBalanceItems(freeContainer, [{
                    label: t('balance_quota_listen_short'),
                    ringRatio: quotaRingRatio(listenQuota),
                    value: formatQuotaDuration(listenQuota.remaining, listenQuota.pricePerSecond, listenQuota.unlimited, { topTwoUnits: true }),
                }]);
                renderBalanceItems(subContainer, [{
                    label: t('balance_quota_speak_short'),
                    ringRatio: quotaRingRatio(speakQuota),
                    value: formatQuotaDuration(speakQuota.remaining, speakQuota.pricePerSecond, speakQuota.unlimited, { topTwoUnits: true }),
                }]);
            } else if (activeQuotas.mode === 'single' && activeQuotas.entries.length === 1) {
                const quota = activeQuotas.entries[0].quota;
                if (quota.kind === 'subscription') {
                    renderBalanceItems(freeContainer, []);
                    renderBalanceItems(subContainer, [{
                        label: topBarQuotaLabel(quota),
                        ringRatio: quotaRingRatio(quota),
                        value: formatQuotaDuration(quota.remaining, quota.pricePerSecond, quota.unlimited, { topTwoUnits: true }),
                    }]);
                } else {
                    renderBalanceItems(subContainer, []);
                    renderBalanceItems(freeContainer, [{
                        label: topBarQuotaLabel(quota),
                        ringRatio: quotaRingRatio(quota),
                        value: formatQuotaDuration(quota.remaining, quota.pricePerSecond, quota.unlimited, { topTwoUnits: true }),
                    }]);
                }
            } else {
                renderBalanceItems(freeContainer, []);
                renderBalanceItems(subContainer, []);
            }
            renderBalanceItems(llmContainer, []);
            if (balanceBar) {
                const tip = buildBalanceTooltip(view, activeQuotas);
                if (balanceBar.title !== tip) balanceBar.title = tip;
            }
            showToggleIfNeeded();
            onAccountBalanceChanged();
        }

        function snapshotSignature(data, atMs = now()) {
            return {
                sttTotal: Billing.balanceTotalRemaining(data),
                llmTotal: Billing.llmSubscriptionTotalRemaining
                    ? Billing.llmSubscriptionTotalRemaining(data, { nowMs: atMs })
                    : 0,
                prepaid: Math.max(0, Number((data && data.prepaid_balance) || 0)),
            };
        }

        function sameSnapshotSignature(left, right) {
            return left.sttTotal === right.sttTotal
                && left.llmTotal === right.llmTotal
                && left.prepaid === right.prepaid;
        }

        function renderBalance(data, meta = {}) {
            const atMs = now();
            const requestStartedAt = Number.isFinite(Number(meta.requestStartedAt))
                ? Number(meta.requestStartedAt)
                : atMs;
            if (data && data.price_per_second !== undefined) {
                syncPiecewiseRate(atMs);
                pricePerSecond = Number(data.price_per_second) || 0;
                priceLoaded = true;
                syncPiecewiseRate(atMs);
            }
            lastBalanceData = data;

            // Path 1: Server provides authoritative `unsettled_session_ids`.
            // Prune any closed tracked streams that D1 has already settled, then
            // always accept the fresh D1 snapshot as the baseline because every
            // still-unsettled stream remains accounted for in `trackedStreams`.
            if (data && Array.isArray(data.unsettled_session_ids) && (trackedStreams.size > 0 || !legacyPendingHold)) {
                const unsettledSet = new Set(data.unsettled_session_ids.map((id) => String(id)));
                for (const [id, stream] of trackedStreams.entries()) {
                    if (!stream.active && !unsettledSet.has(id) && stream.startedAt <= requestStartedAt) {
                        if (runStreamIds.has(id)) {
                            runSettledSttCost += streamSttCost(stream, atMs);
                            runStreamIds.delete(id);
                        }
                        trackedStreams.delete(id);
                    }
                }
                legacyPendingHold = null;
                reanchorBalance(data);
                if (hasClosingTrackedStream()) {
                    scheduleSettlementPoll(false);
                } else {
                    cancelSettlementPoll();
                }
                renderBalanceView();
                return;
            }

            // Path 2: Legacy/fallback path when the server does not return
            // `unsettled_session_ids` (e.g. older server or unit tests).
            const nextSig = snapshotSignature(data, atMs);
            if (legacyPendingHold) {
                const staleSnapshot = atMs < legacyPendingHold.expiresAt
                    && sameSnapshotSignature(nextSig, legacyPendingHold.preReset);
                if (staleSnapshot) {
                    scheduleSettlementPoll(false);
                    renderBalanceView();
                    return;
                }
                legacyPendingHold = null;
                cancelSettlementPoll();
                reanchorBalance(data);
                renderBalanceView();
                return;
            }

            const baselineSig = snapshotSignature(balanceBaseline, atMs);
            const currentView = currentBalanceView();
            const viewSig = snapshotSignature(currentView, atMs);
            const pendingStt = Math.max(0, estimatedSessionCost(atMs) - balanceBaselineSttCost);
            const pendingLlm = Math.max(0, sessionLlmCost - balanceBaselineLlmCost);
            const hasUnsettledSpend = pendingStt > 0 || pendingLlm > 0 || trackedStreams.size > 0;

            const unlimitedAllowanceExpired = (!Number.isFinite(baselineSig.sttTotal) && Number.isFinite(nextSig.sttTotal))
                || (!Number.isFinite(baselineSig.llmTotal) && Number.isFinite(nextSig.llmTotal));
            const topUpDetected = nextSig.sttTotal > baselineSig.sttTotal
                || nextSig.llmTotal > baselineSig.llmTotal
                || (!Number.isFinite(baselineSig.sttTotal) && nextSig.prepaid > baselineSig.prepaid);
            const externalDropBelowView = (Number.isFinite(viewSig.sttTotal) && Number.isFinite(nextSig.sttTotal)
                    && nextSig.sttTotal < viewSig.sttTotal - 1e-6)
                || (Number.isFinite(viewSig.llmTotal) && Number.isFinite(nextSig.llmTotal)
                    && nextSig.llmTotal < viewSig.llmTotal - 1e-6);
            const providerChanged = !!(balanceBaseline && data
                && data.provider && balanceBaseline.provider
                && data.provider !== balanceBaseline.provider);

            if (!balanceBaseline
                || !hasUnsettledSpend
                || unlimitedAllowanceExpired
                || topUpDetected
                || externalDropBelowView
                || providerChanged) {
                if (trackedStreams.size > 0 && topUpDetected && !providerChanged) {
                    // Keep active tracked streams deducted so a top-up adds cleanly
                    // without forgiving in-flight spend.
                    balanceBaseline = data;
                } else {
                    reanchorBalance(data);
                }
            } else if (sameSnapshotSignature(nextSig, baselineSig)) {
                // Refresh plan metadata without forgiving cost accrued since
                // the current anchor; an equal server snapshot may simply lag
                // behind the client-side estimate.
                balanceBaseline = data;
            }
            renderBalanceView();
        }

        async function fetchBalance({ provider = null, force = false } = {}) {
            if (!force && !balanceBarShouldShow()) return false;
            const currentProvider = runtimeState().translationProvider;
            const previewOnly = !!provider
                && !!currentProvider
                && provider !== currentProvider
                && (balanceIsMetering() || trackedStreams.size > 0);
            const seq = ++fetchSeq;
            const requestStartedAt = now();
            try {
                const url = provider
                    ? `/account/balance?provider=${encodeURIComponent(provider)}`
                    : '/account/balance';
                const response = await fetchRef(url);
                if (!response.ok) return false;
                const data = await response.json();
                if (seq < latestAppliedFetchSeq) return false;
                latestAppliedFetchSeq = seq;
                firstRedeemBonusCredits = Math.max(
                    0,
                    Number(data.first_redeem_bonus_credits) || firstRedeemBonusCredits || 0,
                );
                firstRedeemBonusEligible = !!data.first_redeem_bonus_eligible
                    && firstRedeemBonusCredits > 0;
                if (!previewOnly) {
                    renderBalance(data, { requestStartedAt });
                }
                onAccountSectionChanged();
                return true;
            } catch (error) {
                return false;
            }
        }

        async function fetchProviderBalance(provider) {
            if (!fetchRef || !['soniox', 'gemini', 'qwen'].includes(provider)) return null;
            try {
                const response = await fetchRef(`/account/balance?provider=${encodeURIComponent(provider)}`);
                if (!response.ok) return null;
                return await response.json();
            } catch (error) {
                return null;
            }
        }

        function handleSpeakBillingState(frame = {}) {
            if (!frame || typeof frame !== 'object') return false;
            const stt = Number(frame.stt_credits);
            const llm = Number(frame.llm_credits);
            const total = Number(frame.total_credits);
            if (typeof frame.provider === 'string' && frame.provider.trim()) {
                speakBillingProvider = frame.provider.trim().toLowerCase();
            }
            if (typeof frame.session_id === 'string' && frame.session_id.trim()) {
                speakBillingSessionId = frame.session_id.trim();
            }
            if (Number.isFinite(stt) && stt >= 0) speakSessionSttCost = stt;
            if (Number.isFinite(llm) && llm >= 0) speakSessionLlmCost = llm;
            if (Number.isFinite(total) && total >= 0) {
                speakSessionTotalCost = total;
            } else {
                speakSessionTotalCost = Math.max(0, speakSessionSttCost) + Math.max(0, speakSessionLlmCost);
            }
            renderBalanceView();
            return true;
        }

        function ensureTrackedStream(sessionId, {
            provider = null,
            billingFactor = null,
            active = true,
            includeInRun = true,
        } = {}) {
            const id = typeof sessionId === 'string' && sessionId.trim() ? sessionId.trim() : '';
            if (!id) return null;
            const atMs = now();
            let stream = trackedStreams.get(id);
            const resolvedProvider = provider || runtimeState().translationProvider || '';
            const resolvedFactor = Number.isFinite(Number(billingFactor)) && Number(billingFactor) >= 0
                ? Number(billingFactor)
                : (resolvedProvider === 'local' ? 0 : sttRateMultiplier());
            if (!stream) {
                const initialRate = resolvedProvider === 'local'
                    ? 0
                    : Math.max(0, Billing.effectivePricePerSecond(pricePerSecond, resolvedFactor));
                stream = {
                    id,
                    provider: resolvedProvider,
                    billingFactor: resolvedFactor,
                    active: !!active,
                    startedAt: atMs,
                    closedAt: active ? null : atMs,
                    accruedSttCost: 0,
                    segmentStartMs: active ? atMs : null,
                    segmentRate: initialRate,
                    rateLocked: initialRate > 0 || resolvedProvider === 'local',
                    serverSyncedAt: null,
                    serverSttCost: null,
                    serverSttBreakdown: null,
                    serverPricePerSecond: null,
                    serverLlmTotal: null,
                    serverLlmPrepaid: null,
                    serverLlmSubscription: null,
                    final: false,
                    llmTotal: 0,
                    llmExactPrepaid: 0,
                    llmExactSubscription: 0,
                    llmUnclassified: 0,
                };
                trackedStreams.set(id, stream);
            } else {
                if (provider) stream.provider = provider;
                if (Number.isFinite(Number(billingFactor)) && Number(billingFactor) >= 0) {
                    stream.billingFactor = Number(billingFactor);
                }
                if (active && !stream.active) {
                    stream.active = true;
                    stream.closedAt = null;
                    stream.segmentStartMs = atMs;
                    stream.segmentRate = streamRate(stream);
                }
            }
            if (includeInRun) runStreamIds.add(id);
            return stream;
        }

        function closeTrackedStream(sessionId, atMs = now()) {
            const id = typeof sessionId === 'string' && sessionId.trim() ? sessionId.trim() : '';
            if (!id) return false;
            const stream = trackedStreams.get(id);
            if (!stream) return false;
            if (stream.active) {
                commitStreamSegment(stream, atMs);
                stream.active = false;
                stream.segmentStartMs = null;
                stream.closedAt = atMs;
            }
            if (activePrimaryStreamId === id) activePrimaryStreamId = null;
            return true;
        }

        function handleRelayStreamStarted(frame = {}) {
            if (runtimeState().connectionMode !== 'relay') return false;
            const sessionId = frame && frame.session_id;
            if (!sessionId) return false;
            const stream = ensureTrackedStream(sessionId, {
                provider: frame.provider || null,
                billingFactor: frame.billing_factor,
                active: true,
                includeInRun: true,
            });
            if (!stream) return false;
            if (!frame.warmup) {
                activePrimaryStreamId = stream.id;
            }
            legacyPendingHold = null;
            ensureSessionCostTimer();
            renderBalanceView();
            scheduleBalancePolling();
            return true;
        }

        function handleRelayStreamEnded(frame = {}) {
            const sessionId = frame && frame.session_id;
            if (!sessionId) return false;
            const closed = closeTrackedStream(sessionId, now());
            if (!closed) return false;
            ensureSessionCostTimer();
            renderBalanceView();
            scheduleBalancePolling();
            scheduleSettlementPoll(true);
            return true;
        }

        function handleRelayBillingState(frame = {}) {
            if (runtimeState().connectionMode !== 'relay') return false;
            const atMs = now();
            const sessionId = (frame && frame.session_id) || activePrimaryStreamId;
            if (!sessionId) return false;
            const isFinal = !!frame.final;
            const stream = ensureTrackedStream(sessionId, {
                active: !isFinal,
                includeInRun: sessionRunSince != null || runStreamIds.has(sessionId),
            });
            if (!stream) return false;
            const pps = Number(frame.price_per_second);
            if (Number.isFinite(pps) && pps >= 0) {
                stream.serverPricePerSecond = pps;
                stream.segmentRate = pps;
                stream.rateLocked = true;
            }
            const sttCredits = Number(frame.stt_credits);
            if (Number.isFinite(sttCredits) && sttCredits >= 0) {
                stream.serverSttCost = sttCredits;
                stream.serverSyncedAt = atMs;
                stream.serverSttBreakdown = {
                    freeCredits: frame.stt_free_credits && typeof frame.stt_free_credits === 'object'
                        ? { ...frame.stt_free_credits }
                        : {},
                    subscriptionCredits: Math.max(0, Number(frame.stt_subscription_credits || 0)),
                    prepaidCredits: Math.max(0, Number(frame.stt_prepaid_credits || 0)),
                };
            }
            const llmCredits = Number(frame.llm_credits);
            if (Number.isFinite(llmCredits) && llmCredits >= 0) {
                const llmDelta = llmCredits - Math.max(stream.llmTotal, stream.serverLlmTotal || 0);
                stream.serverLlmTotal = llmCredits;
                stream.serverLlmPrepaid = Math.max(0, Number(frame.llm_prepaid_credits || 0));
                stream.serverLlmSubscription = Math.max(0, Number(frame.llm_subscription_credits || 0));
                if (llmDelta > 1e-9 && runStreamIds.has(stream.id)) {
                    sessionLlmCost += llmDelta;
                    sessionHadLlmCost = true;
                }
            }
            if (isFinal) {
                stream.final = true;
                closeTrackedStream(stream.id, atMs);
                scheduleSettlementPoll(true);
            }
            ensureSessionCostTimer();
            renderBalanceView();
            return true;
        }

        function sessionCostResume(frame = null) {
            if (runtimeState().connectionMode !== 'relay') return;
            const atMs = now();
            legacyPendingHold = null;
            if (frame && frame.session_id) {
                const stream = ensureTrackedStream(frame.session_id, {
                    provider: frame.provider || null,
                    billingFactor: frame.billing_factor,
                    active: true,
                    includeInRun: true,
                });
                if (stream) activePrimaryStreamId = stream.id;
            }
            if (sessionRunSince == null) {
                sessionRunSince = atMs;
                sessionSegmentRate = Math.max(0, effectivePricePerSecond());
            } else {
                syncPiecewiseRate(atMs);
            }
            ensureSessionCostTimer();
            renderBalanceView();
            scheduleBalancePolling();
        }

        function sessionCostPause(frame = null) {
            const atMs = now();
            syncPiecewiseRate(atMs);
            if (sessionRunSince != null) {
                commitRunSegment(atMs);
                sessionRunSince = null;
            }
            let closedAny = false;
            if (frame && frame.session_id) {
                closedAny = closeTrackedStream(frame.session_id, atMs);
            } else if (frame && (frame.type === 'recognition_paused' || frame.type === 'session_idle' || frame.type === 'session_disconnected')) {
                for (const stream of trackedStreams.values()) {
                    if (stream.active) {
                        closeTrackedStream(stream.id, atMs);
                        closedAny = true;
                    }
                }
            }
            ensureSessionCostTimer();
            renderBalanceView();
            scheduleBalancePolling();
            if (closedAny) scheduleSettlementPoll(true);
        }

        function sessionCostReset() {
            const atMs = now();
            syncPiecewiseRate(atMs);
            const preResetView = currentBalanceView();
            const hadTrackedStreams = trackedStreams.size > 0;
            const pendingStt = Math.max(0, estimatedSessionCost(atMs) - balanceBaselineSttCost);
            const pendingLlm = Math.max(0, sessionLlmCost - balanceBaselineLlmCost);
            const hadLegacyUnsettled = !hadTrackedStreams
                && !!balanceBaseline
                && !!preResetView
                && (pendingStt > 0 || pendingLlm > 0);

            // Freeze any still-open streams as closing-unsettled so balance
            // never bounces back up to stale D1 before server finalize lands.
            for (const stream of trackedStreams.values()) {
                if (stream.active) {
                    closeTrackedStream(stream.id, atMs);
                }
            }
            activePrimaryStreamId = null;

            sessionAccumMs = 0;
            sessionRunSince = null;
            sessionAccruedSttCost = 0;
            sessionSegmentRate = 0;
            sessionLlmCost = 0;
            sessionHadLlmCost = false;
            runStreamIds.clear();
            runSettledSttCost = 0;

            if (sessionCostTimer) {
                clearIntervalRef(sessionCostTimer);
                sessionCostTimer = null;
            }

            if (hadTrackedStreams) {
                // Keep balanceBaseline + trackedStreams intact until server
                // confirms settlement via `unsettled_session_ids`.
                legacyPendingHold = null;
                balanceBaselineSttCost = 0;
                balanceBaselineLlmCost = 0;
                legacyLlmPrepaid = 0;
                legacyLlmSubscription = 0;
                legacyLlmUnclassified = 0;
            } else if (hadLegacyUnsettled) {
                legacyPendingHold = {
                    preReset: snapshotSignature(balanceBaseline, atMs),
                    viewSnapshot: preResetView,
                    expiresAt: atMs + LEGACY_SETTLE_GRACE_MS,
                };
                reanchorBalance(preResetView);
            } else {
                legacyPendingHold = null;
                reanchorBalance(lastBalanceData);
            }

            renderBalanceView();
            scheduleBalancePolling();
            if (hadTrackedStreams || hadLegacyUnsettled) {
                scheduleSettlementPoll(true);
            }
            void fetchBalance();
        }

        function addLlmCost(credits, details = null) {
            const amount = Number(credits);
            if (!Number.isFinite(amount) || amount <= 0) return false;
            legacyPendingHold = null;
            sessionLlmCost += amount;
            sessionHadLlmCost = true;
            const info = details && typeof details === 'object' ? details : null;
            const hasBreakdown = !!(info
                && Number.isFinite(Number(info.prepaidCredits))
                && Number.isFinite(Number(info.subscriptionCredits)));
            const prepaidPart = hasBreakdown ? Math.max(0, Number(info.prepaidCredits)) : 0;
            const subscriptionPart = hasBreakdown ? Math.max(0, Number(info.subscriptionCredits)) : 0;

            const targetId = (info && info.sessionId) || activePrimaryStreamId;
            const stream = targetId ? trackedStreams.get(targetId) : null;
            if (stream) {
                stream.llmTotal += amount;
                if (hasBreakdown) {
                    stream.llmExactPrepaid += prepaidPart;
                    stream.llmExactSubscription += subscriptionPart;
                } else {
                    stream.llmUnclassified += amount;
                }
            } else if (hasBreakdown) {
                legacyLlmPrepaid += prepaidPart;
                legacyLlmSubscription += subscriptionPart;
            } else {
                legacyLlmUnclassified += amount;
            }

            renderBalanceView();
            return true;
        }

        function resetFirstRedeemBonus(credits) {
            firstRedeemBonusCredits = Math.max(0, Number(credits) || 0);
            firstRedeemBonusEligible = false;
        }

        function getFirstRedeemBonus() {
            return {
                credits: firstRedeemBonusCredits,
                eligible: firstRedeemBonusEligible,
            };
        }

        function getLastBalanceData() {
            return lastBalanceData;
        }

        function getDebugState() {
            return {
                balancePollIntervalMs,
                balanceIsMetering: balanceIsMetering(),
                sessionAccumMs,
                sessionAccruedSttCost,
                sessionLlmCost,
                sessionHadLlmCost,
                speakSessionSttCost,
                speakSessionLlmCost,
                speakSessionTotalCost,
                pricePerSecond,
                firstRedeemBonusCredits,
                firstRedeemBonusEligible,
                lastBalanceData,
                balanceBaseline,
                balanceBaselineSttCost,
                balanceBaselineLlmCost,
                trackedStreamCount: trackedStreams.size,
                hasLegacyPendingHold: !!legacyPendingHold,
            };
        }

        // Send the user straight to the shop when there is one; the settings
        // panel is only the fallback route to the same link.
        function handleBalanceAction() {
            if (canPurchaseCredits()) onPurchaseCredits();
            else onOpenSettings({ forced: false });
        }

        function init() {
            if (initialized) return false;
            initialized = true;
            setExpanded(true);
            if (balanceToggle) {
                balanceToggle.hidden = !toggleAvailable;
                balanceToggle.addEventListener('click', toggleExpanded);
            }
            if (documentRef && documentRef.defaultView) {
                documentRef.defaultView.addEventListener('resize', showToggleIfNeeded);
            }
            if (balanceOpenSettingsButton) {
                balanceOpenSettingsButton.addEventListener('click', handleBalanceAction);
            }
            return true;
        }

        function destroy() {
            stopBalancePolling();
            if (balanceToggle) balanceToggle.removeEventListener('click', toggleExpanded);
            if (documentRef && documentRef.defaultView) {
                documentRef.defaultView.removeEventListener('resize', showToggleIfNeeded);
            }
            if (sessionCostTimer) {
                clearIntervalRef(sessionCostTimer);
                sessionCostTimer = null;
            }
            if (balanceOpenSettingsButton) {
                balanceOpenSettingsButton.removeEventListener('click', handleBalanceAction);
            }
            initialized = false;
        }

        return {
            addLlmCost,
            balanceBarShouldShow,
            currentBalanceView,
            destroy,
            expand: () => setExpanded(true),
            fetchBalance,
            fetchProviderBalance,
            formatCredits,
            formatWholeCredits,
            freePoolsSummary,
            getDebugState,
            getFirstRedeemBonus,
            getLastBalanceData,
            handleRelayBillingState,
            handleRelayStreamEnded,
            handleRelayStreamStarted,
            handleSpeakBillingState,
            init,
            renderBalance,
            renderBalanceView,
            renderFreePools,
            renderSubscriptionPools,
            resetFirstRedeemBonus,
            scheduleBalancePolling,
            sessionCostPause,
            sessionCostReset,
            sessionCostResume,
            startBalancePolling,
            stopBalancePolling,
            updateBalanceBarVisibility,
        };
    }

    const api = {
        ACTIVE_POLL_MS,
        IDLE_POLL_MS,
        SETTLEMENT_RETRY_DELAYS_MS,
        LEGACY_SETTLE_GRACE_MS,
        create,
    };
    root.HostedBalance = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
