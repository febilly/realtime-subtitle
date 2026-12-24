(function (root) {
    'use strict';
    const labels = {
        ko: {"title": "공지", "unread": "읽지 않은 공지", "loading": "공지를 불러오는 중…", "empty": "공지가 없습니다", "error": "공지를 불러오지 못했습니다. 다시 시도해 주세요.", "retry": "다시 시도", "close": "닫기", "refresh": "새로 고침", "read": "읽음", "markRead": "읽음으로 표시"},
        ru: {"title": "Объявления", "unread": "Непрочитанные объявления", "loading": "Загрузка объявлений…", "empty": "Объявлений нет", "error": "Не удалось загрузить объявления. Повторите попытку.", "retry": "Повторить", "close": "Закрыть", "refresh": "Обновить", "read": "Прочитано", "markRead": "Отметить прочитанным"},
        es: {"title": "Anuncios", "unread": "Anuncios sin leer", "loading": "Cargando anuncios…", "empty": "No hay anuncios", "error": "No se pudieron cargar los anuncios. Vuelve a intentarlo.", "retry": "Reintentar", "close": "Cerrar", "refresh": "Actualizar", "read": "Leído", "markRead": "Marcar como leído"},
        pt: {"title": "Avisos", "unread": "Avisos não lidos", "loading": "Carregando avisos…", "empty": "Não há avisos", "error": "Não foi possível carregar os avisos. Tente novamente.", "retry": "Tentar novamente", "close": "Fechar", "refresh": "Atualizar", "read": "Lido", "markRead": "Marcar como lido"},

        zh: { title: '公告', unread: '未读公告', loading: '正在加载公告…', empty: '暂无公告', error: '公告加载失败，请重试', retry: '重试', close: '关闭', refresh: '刷新' },
        en: { title: 'Announcements', unread: 'Unread announcements', loading: 'Loading announcements…', empty: 'No announcements', error: 'Unable to load announcements. Please retry.', retry: 'Retry', close: 'Close', refresh: 'Refresh' },
        ja: { title: 'お知らせ', unread: '未読のお知らせ', loading: '読み込み中…', empty: 'お知らせはありません', error: 'お知らせを読み込めませんでした。再試行してください。', retry: '再試行', close: '閉じる', refresh: '更新' },
    };
    // Same markup as the server's shared/announcement-format.ts: **bold**, ==highlight==,
    // [text](https://url), [size=small|large|huge]…[/size], [color=name]…[/color].
    const COLORS = { red: '#e5484d', orange: '#f76b15', green: '#30a46c', blue: '#3e7bfa', purple: '#8e4ec6', gray: '#8b8d98' };
    const SIZES = { small: '0.875em', large: '1.25em', huge: '1.5em' };
    const TOKEN = /\*\*([^*\n]+)\*\*|==([^=\n]+)==|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|\[(size|color)=([a-z]+)\]/g;
    function closingTag(text, name, from) {
        const tags = new RegExp(`\\[${name}=[a-z]+\\]|\\[/${name}\\]`, 'g');
        tags.lastIndex = from;
        let open = 1;
        for (let match = tags.exec(text); match; match = tags.exec(text)) {
            open += match[0][1] === '/' ? -1 : 1;
            if (!open) return match.index;
        }
        return -1;
    }
    function renderContent(element, content, depth = 0) {
        const doc = element.ownerDocument;
        const text = String(content || '');
        element.replaceChildren();
        if (depth === 0) element.style.whiteSpace = 'pre-wrap';
        if (depth > 6) { element.textContent = text; return; }
        const token = new RegExp(TOKEN.source, 'g');
        let offset = 0;
        for (let match = token.exec(text); match; match = token.exec(text)) {
            let node = null, inner = null, end = token.lastIndex;
            if (match[1] || match[2]) {
                node = doc.createElement(match[1] ? 'strong' : 'mark'); inner = match[1] || match[2];
            } else if (match[3]) {
                try {
                    const url = new URL(match[4]);
                    node = doc.createElement('a');
                    node.href = url.href;
                    node.target = '_blank';
                    node.rel = 'noopener noreferrer';
                    inner = match[3];
                } catch { node = null; }
            } else {
                const name = match[5], value = match[6];
                const table = name === 'size' ? SIZES : COLORS;
                const close = Object.prototype.hasOwnProperty.call(table, value) ? closingTag(text, name, token.lastIndex) : -1;
                if (close >= 0) {
                    node = doc.createElement('span');
                    if (name === 'size') { node.style.fontSize = SIZES[value]; node.style.lineHeight = '1.4'; }
                    else node.style.color = COLORS[value];
                    inner = text.slice(token.lastIndex, close);
                    end = close + name.length + 3;
                }
            }
            if (!node) continue;
            element.append(doc.createTextNode(text.slice(offset, match.index)));
            renderContent(node, inner, depth + 1);
            element.append(node);
            offset = end;
            token.lastIndex = end;
        }
        element.append(doc.createTextNode(text.slice(offset)));
    }
    const css = `
        .announcement-backdrop{position:fixed;inset:0;z-index:20000;background:rgba(0,0,0,0.45);display:flex;align-items:center;justify-content:center;padding:12px;font-family:var(--app-font-stack,-apple-system,BlinkMacSystemFont,'Segoe UI','Roboto','Helvetica','Arial',sans-serif);font-size:14px;line-height:1.6;color:#1f2937}
        .announcement-dialog{background:#ffffff;color:#1f2937;width:100%;max-width:660px;max-height:85vh;max-height:85dvh;border-radius:12px;box-shadow:0 12px 40px rgba(0,0,0,0.25);display:flex;flex-direction:column;overflow:hidden}
        .dark-theme .announcement-dialog{background:#1e1e2e;color:#e5e7eb;border:1px solid rgba(255,255,255,0.08)}
        .announcement-header{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:16px 20px 12px;border-bottom:1px solid rgba(0,0,0,0.08);flex-shrink:0}
        .dark-theme .announcement-header{border-bottom-color:rgba(255,255,255,0.08)}
        .announcement-header h2{font-size:17px;font-weight:700;margin:0;overflow-wrap:anywhere}
        .announcement-close-button{width:32px;height:32px;border-radius:50%;border:none;background:rgba(0,0,0,0.06);color:inherit;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto;padding:0;transition:background-color 0.15s ease,transform 0.1s ease}
        .announcement-close-icon{width:18px;height:18px;display:block;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;pointer-events:none;flex-shrink:0}
        .announcement-close-button:hover{background:rgba(0,0,0,0.12)}
        .announcement-close-button:active{transform:scale(0.95)}
        .dark-theme .announcement-close-button{background:rgba(255,255,255,0.10)}
        .dark-theme .announcement-close-button:hover{background:rgba(255,255,255,0.18)}
        .announcement-retry-button{min-width:76px;min-height:36px;border-radius:8px;border:none;background:rgba(0,0,0,0.06);color:#374151;cursor:pointer;padding:8px 14px;font:inherit;font-size:14px;font-weight:500;margin-top:10px;transition:background-color 0.15s ease,transform 0.1s ease}
        .announcement-retry-button:hover{background:rgba(0,0,0,0.11)}
        .announcement-retry-button:active{background:rgba(0,0,0,0.16)}
        .dark-theme .announcement-retry-button{background:rgba(255,255,255,0.10);color:#e5e7eb}
        .dark-theme .announcement-retry-button:hover{background:rgba(255,255,255,0.16)}
        .dark-theme .announcement-retry-button:active{background:rgba(255,255,255,0.22)}
        .announcement-close-button:focus-visible,.announcement-retry-button:focus-visible{outline:2px solid #60a5fa;outline-offset:2px}
        .announcement-body{overflow-y:auto;overscroll-behavior:contain;padding:16px 20px;min-height:0}
        .announcement-item{padding:0 0 16px;margin:0 0 16px;border-bottom:1px solid rgba(0,0,0,0.08);overflow-wrap:anywhere}
        .dark-theme .announcement-item{border-bottom-color:rgba(255,255,255,0.08)}
        .announcement-item:last-child{border-bottom:none;margin-bottom:0;padding-bottom:0}
        .announcement-item h3{font-size:16px;margin:0 0 4px;line-height:1.5}
        .announcement-item time{display:block;font-size:12px;opacity:.7;margin:0 0 10px}
        .announcement-item a{color:#2563eb;text-decoration:none}
        .announcement-item a:hover{text-decoration:underline}
        .dark-theme .announcement-item a{color:#60a5fa}
        .announcement-item mark{background:#fce68b;color:#302400;border-radius:3px;padding:0 2px}
        .announcement-unread-dot{position:absolute;top:2px;right:2px;width:10px;height:10px;border-radius:50%;background:#ef4444;box-shadow:0 0 0 2px #222}
        .announcement-unread-dot[hidden]{display:none}
    `;
    function create(options = {}) {
        const fetchRef = options.fetch || root.fetch.bind(root);
        const storage = options.storage || root.localStorage;
        const getKey = options.getStorageKey || (() => 'announcementReads:v1');
        const getDocument = options.getDocument || (() => root.document);
        const getLanguage = options.getLanguage || (() => (root.I18N && root.I18N.lang) || 'en');
        const endpoint = options.endpoint || '/public/announcements';
        const onUnreadChange = typeof options.onUnreadChange === 'function' ? options.onUnreadChange : null;
        const onAutoPopup = typeof options.onAutoPopup === 'function' ? options.onAutoPopup : null;
        const docs = new Set();
        const bound = new WeakSet();
        let rows = [], read = {}, key = null, inFlight = null, lastCheck = 0, loaded = false;
        let dialog = null, failed = false, dialogLoading = false;
        let lastNotifiedPending = null;
        function refreshRead() { key = null; loadRead(); updateButtons(); }
        function onStorage(event) {
            if (event.key === getKey()) refreshRead();
        }
        if (root.addEventListener) root.addEventListener('storage', onStorage);
        function strings() { return labels[getLanguage()] || labels.en; }
        function loadRead() {
            const nextKey = getKey();
            if (nextKey === key) return;
            key = nextKey;
            try {
                const value = JSON.parse(storage.getItem(key) || '{}');
                read = value && typeof value === 'object' && !Array.isArray(value) ? value : {};
            } catch { read = {}; }
        }
        function unread(row) { return read[row.id] !== row.revision; }
        function updateButtons() {
            loadRead();
            const pending = rows.some(unread), l = strings();
            for (const doc of docs) {
                if (doc.defaultView && doc.defaultView.closed) { docs.delete(doc); continue; }
                const button = doc.getElementById('announcementsButton');
                if (!button) continue;
                button.style.position = 'relative';
                button.hidden = rows.length === 0;
                button.title = pending ? l.unread : l.title;
                button.setAttribute('aria-label', button.title);
                button.setAttribute('data-custom-title', button.title);
                let dot = button.querySelector('.announcement-unread-dot');
                if (!dot) { dot = doc.createElement('span'); dot.className = 'announcement-unread-dot'; dot.setAttribute('aria-hidden', 'true'); button.append(dot); }
                dot.hidden = !pending;
            }
            if (onUnreadChange && pending !== lastNotifiedPending) {
                lastNotifiedPending = pending;
                onUnreadChange(pending);
            }
        }
        function markShown() {
            loadRead();
            for (const row of rows) { delete read[row.id]; read[row.id] = row.revision; }
            // Keep recent receipts for temporarily hidden announcements, with a fixed bound.
            const next = Object.fromEntries(Object.entries(read).slice(-500));
            read = next;
            try { storage.setItem(key, JSON.stringify(read)); } catch { /* Keep in-memory state. */ }
            updateButtons();
        }
        function injectStyle(doc) {
            if (doc.getElementById('announcementStyle')) return;
            const style = doc.createElement('style'); style.id = 'announcementStyle'; style.textContent = css; doc.head.append(style);
        }
        function bind(doc = getDocument()) {
            if (!doc) return;
            docs.add(doc); injectStyle(doc);
            const button = doc.getElementById('announcementsButton');
            if (button && !bound.has(button)) { bound.add(button); button.addEventListener('click', () => { void open(doc); }); }
            updateButtons();
        }
        function close() {
            if (!dialog) return;
            const current = dialog; dialog = null;
            current.doc.removeEventListener('keydown', current.onKey);
            current.backdrop.remove();
            if (current.previous && current.previous.isConnected) current.previous.focus();
        }
        function renderDialog() {
            if (!dialog) return;
            const { doc, body } = dialog, l = strings();
            body.replaceChildren();
            if (dialogLoading) { body.textContent = l.loading; return; }
            if (failed) {
                const message = doc.createElement('p'); message.setAttribute('role', 'alert'); message.textContent = l.error; body.append(message);
                const retry = doc.createElement('button'); retry.type = 'button'; retry.className = 'secondary-button announcement-retry-button'; retry.textContent = l.retry; retry.onclick = () => { void check({ force: true }); }; body.append(retry); return;
            }
            if (!loaded) { body.textContent = l.loading; return; }
            if (!rows.length) body.textContent = l.empty;
            for (const row of rows) {
                const article = doc.createElement('article'); article.className = 'announcement-item';
                const title = doc.createElement('h3'); title.textContent = root.ContentI18n ? root.ContentI18n.localizedField(row, 'title', getLanguage()) : row.title;
                const time = doc.createElement('time'); time.dateTime = row.published_at; time.textContent = new Date(row.published_at).toLocaleString(getLanguage());
                const content = doc.createElement('div'); renderContent(content, root.ContentI18n ? root.ContentI18n.localizedField(row, 'content', getLanguage()) : row.content);
                article.append(title, time, content); body.append(article);
            }
            markShown();
        }
        function show(doc = getDocument()) {
            if (!doc) return;
            close(); bind(doc);
            const l = strings(), previous = doc.activeElement;
            const backdrop = doc.createElement('div'); backdrop.className = 'announcement-backdrop';
            const panel = doc.createElement('section'); panel.className = 'announcement-dialog'; panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-modal', 'true'); panel.setAttribute('aria-label', l.title); panel.tabIndex = -1;
            const header = doc.createElement('div'); header.className = 'announcement-header';
            const title = doc.createElement('h2'); title.textContent = l.title;
            const closeButton = doc.createElement('button'); closeButton.type = 'button'; closeButton.className = 'panel-close-button announcement-close-button'; closeButton.setAttribute('aria-label', l.close); closeButton.title = l.close; closeButton.onclick = close;
            if (typeof doc.createElementNS === 'function') {
                const svgNS = 'http://www.w3.org/2000/svg';
                const closeIcon = doc.createElementNS(svgNS, 'svg');
                closeIcon.setAttribute('class', 'panel-close-icon announcement-close-icon');
                closeIcon.setAttribute('viewBox', '0 0 24 24');
                closeIcon.setAttribute('aria-hidden', 'true');
                for (const d of ['M18 6 6 18', 'm6 6 12 12']) {
                    const path = doc.createElementNS(svgNS, 'path');
                    path.setAttribute('d', d);
                    closeIcon.append(path);
                }
                closeButton.append(closeIcon);
            }
            header.append(title, closeButton);
            const body = doc.createElement('div'); body.className = 'announcement-body';
            panel.append(header, body); backdrop.append(panel);
            backdrop.addEventListener('click', event => { if (event.target === backdrop) close(); });
            function onKey(event) {
                if (event.key === 'Escape') { event.preventDefault(); event.stopImmediatePropagation(); close(); }
                if (event.key === 'Tab') {
                    const targets = [...panel.querySelectorAll('button:not(:disabled),a[href]')];
                    const first = targets[0], last = targets[targets.length - 1];
                    if (event.shiftKey && (doc.activeElement === first || doc.activeElement === panel)) { event.preventDefault(); last.focus(); }
                    else if (!event.shiftKey && (doc.activeElement === last || doc.activeElement === panel)) { event.preventDefault(); first.focus(); }
                }
            }
            dialog = { doc, body, backdrop, onKey, previous };
            doc.body.append(backdrop); doc.addEventListener('keydown', onKey);
            renderDialog(); closeButton.focus();
        }
        async function check({ autoPopup = false, force = false, document: doc = getDocument() } = {}) {
            bind(doc); loadRead();
            if (!inFlight && (force || !loaded || Date.now() - lastCheck >= 60000)) {
                inFlight = (async () => {
                    try {
                        const response = await fetchRef(endpoint, { cache: 'no-store', signal: AbortSignal.timeout(15000) });
                        if (!response.ok) throw new Error(`Announcement request failed: ${response.status}`);
                        const data = await response.json();
                        if (!Array.isArray(data.announcements)) throw new Error('Invalid announcement response');
                        rows = data.announcements.filter(row => row && row.visible === true && typeof row.id === 'string' && row.id.length > 0 && Number.isSafeInteger(row.revision)).slice(0, 200);
                        loaded = true; failed = false; lastCheck = Date.now();
                        updateButtons();
                    } catch (error) { failed = true; }
                })();
            }
            if (inFlight) { const pending = inFlight; await pending; if (inFlight === pending) inFlight = null; }
            if (dialog) renderDialog();
            else if (!failed && autoPopup && rows.some(row => row.popup && unread(row))) {
                if (onAutoPopup) onAutoPopup(rows.filter(row => row.popup && unread(row)), doc);
                else show(doc);
            }
            return !failed;
        }
        async function open(doc = getDocument()) {
            // Always revalidate when opening so hidden or deleted announcements disappear.
            dialogLoading = true;
            show(doc);
            const opened = dialog;
            await check({ force: true, document: doc });
            dialogLoading = false;
            if (dialog === opened) renderDialog();
        }
        function renderInto(container, { loading = false, markRead = true, onRetry = null } = {}) {
            if (!container) return;
            const doc = container.ownerDocument || getDocument();
            const l = strings();
            container.replaceChildren();
            if (loading || (!loaded && !failed)) {
                const p = doc.createElement('p');
                p.className = 'announcements-empty-state';
                p.textContent = l.loading;
                container.append(p);
                return;
            }
            if (failed) {
                const wrap = doc.createElement('div');
                wrap.className = 'announcements-empty-state';
                const message = doc.createElement('p');
                message.setAttribute('role', 'alert');
                message.textContent = l.error;
                const retry = doc.createElement('button');
                retry.type = 'button';
                retry.className = 'btn btn-secondary btn-sm';
                retry.textContent = l.retry;
                retry.onclick = () => {
                    if (typeof onRetry === 'function') onRetry();
                    else void check({ force: true });
                };
                wrap.append(message, retry);
                container.append(wrap);
                return;
            }
            if (!rows.length) {
                const p = doc.createElement('p');
                p.className = 'announcements-empty-state';
                p.textContent = l.empty;
                container.append(p);
                return;
            }
            for (const row of rows) {
                const article = doc.createElement('article');
                article.className = 'card announcement-card';
                const title = doc.createElement('h3');
                title.className = 'announcement-card-title';
                title.textContent = root.ContentI18n ? root.ContentI18n.localizedField(row, 'title', getLanguage()) : row.title;
                const time = doc.createElement('time');
                time.className = 'announcement-card-time';
                time.dateTime = row.published_at;
                time.textContent = new Date(row.published_at).toLocaleString(getLanguage());
                const content = doc.createElement('div');
                content.className = 'announcement-card-body';
                renderContent(content, root.ContentI18n ? root.ContentI18n.localizedField(row, 'content', getLanguage()) : row.content);
                article.append(title, time, content);
                container.append(article);
            }
            if (markRead) markShown();
        }
        function destroy() { close(); docs.clear(); if (root.removeEventListener) root.removeEventListener('storage', onStorage); }
        return { bind, check, open, close, destroy, refreshRead, renderInto, markShown, getRows: () => rows.slice(), hasUnread: () => { loadRead(); return rows.some(unread); }, getLabels: strings };
    }
    const api = { create, renderContent };
    root.SubtitleAnnouncements = api;
    if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
