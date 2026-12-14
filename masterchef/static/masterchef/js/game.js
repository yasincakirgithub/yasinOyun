(function () {
    'use strict';

    var body = document.body;
    var roomCode = (body.dataset.roomCode || '').toUpperCase();
    var roomExists = body.dataset.roomExists === '1';
    var MIN_PLAYERS = parseInt(body.dataset.minPlayers, 10) || 2;
    var MAX_PLAYERS = parseInt(body.dataset.maxPlayers, 10) || 10;

    var NAME_KEY = 'masterchef:name';
    var TOKEN_KEY = 'masterchef:session:' + roomCode;
    var SEAT_KEY = 'masterchef:seatname:' + roomCode;

    var SECTIONS = ['loading', 'gate', 'lobby', 'round', 'judging', 'result', 'missing'];
    var MAX_SELECTIONS = 6;

    var state = null;
    var socket = null;
    var authed = false;
    var intentionalClose = false;

    var reconnectTimer = null;
    var reconnectDelay = 1000;
    var pollTimer = null;
    var pingTimer = null;
    var clockTimer = null;

    var serverOffset = 0;
    var lastStatus = '';
    var lastOptionsKey = '';
    var autoSubmitted = false;
    var timeUp = false;
    var toastTimer = null;

    function $(id) { return document.getElementById(id); }

    var el = {
        loading: $('chef-loading'),
        loadingTitle: $('loading-title'),
        loadingText: $('loading-text'),

        gate: $('chef-gate'),
        gateName: $('gate-name'),
        gateError: $('gate-error'),
        gateJoin: $('gate-join-btn'),

        lobby: $('chef-lobby'),
        lobbyCount: $('lobby-count'),
        lobbyHint: $('lobby-hint'),
        lobbyError: $('lobby-error'),
        slots: $('chef-slots'),
        duration: $('duration-select'),
        totalRounds: $('total-rounds-select'),
        cuisine: $('cuisine-select'),
        startBtn: $('start-btn'),

        round: $('chef-round'),
        dishImage: $('dish-image'),
        dishCuisine: $('dish-cuisine'),
        dishName: $('dish-name'),
        dishDesc: $('dish-desc'),
        timer: $('timer'),
        roundLabel: $('round-label'),
        selectionSummary: $('selection-summary'),
        opponent: $('opponent-status'),
        options: $('options'),
        submitBtn: $('submit-btn'),

        judging: $('chef-judging'),
        judgingTitle: $('judging-title'),
        judgingCopy: $('judging-copy'),

        result: $('chef-result'),
        resultBanner: $('result-banner'),
        resultEyebrow: $('result-eyebrow'),
        resultTitle: $('result-title'),
        resultReason: $('result-reason'),
        resultGrid: $('result-grid'),
        trueIngredients: $('true-ingredients'),
        rematchBtn: $('rematch-btn'),
        rematchNote: $('rematch-note'),

        missing: $('chef-missing'),
        toast: $('toast'),
        copyCode: $('copy-code-btn'),
        shareBtn: $('share-btn')
    };

    /* ------------------------------------------------------------------
     * Storage helpers
     * ------------------------------------------------------------------ */

    function getToken() {
        return sessionStorage.getItem(TOKEN_KEY) ||
            localStorage.getItem(TOKEN_KEY) || '';
    }

    function getSeatName() {
        return sessionStorage.getItem(SEAT_KEY) ||
            localStorage.getItem(SEAT_KEY) || '';
    }

    function remember(token, name) {
        if (token) {
            sessionStorage.setItem(TOKEN_KEY, token);
            localStorage.setItem(TOKEN_KEY, token);
        }
        if (name) {
            sessionStorage.setItem(SEAT_KEY, name);
            localStorage.setItem(SEAT_KEY, name);
        }
    }

    function forget() {
        sessionStorage.removeItem(TOKEN_KEY);
        localStorage.removeItem(TOKEN_KEY);
        sessionStorage.removeItem(SEAT_KEY);
        localStorage.removeItem(SEAT_KEY);
    }

    /* ------------------------------------------------------------------
     * UI helpers
     * ------------------------------------------------------------------ */

    function show(section) {
        SECTIONS.forEach(function (name) {
            var node = el[name];
            if (!node) return;
            node.classList.toggle('hidden', name !== section);
        });
    }

    function setError(node, message) {
        if (!node) return;
        node.textContent = message || '';
        node.hidden = !message;
        node.classList.toggle('hidden', !message);
    }

    function toast(message, isError) {
        if (!el.toast) return;
        el.toast.textContent = message || '';
        el.toast.classList.toggle('error', !!isError);
        el.toast.classList.toggle('hidden', !message);
        if (toastTimer) clearTimeout(toastTimer);
        if (message) {
            toastTimer = setTimeout(function () {
                el.toast.classList.add('hidden');
            }, 3200);
        }
    }

    function busy(button, isBusy, label) {
        if (!button) return;
        if (!button.dataset.label) button.dataset.label = button.textContent;
        button.disabled = isBusy;
        button.textContent = isBusy ? label : button.dataset.label;
    }

    /* ------------------------------------------------------------------
     * Networking
     * ------------------------------------------------------------------ */

    function postJson(url, payload) {
        return fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload || {})
        }).then(function (response) {
            return response.json().catch(function () { return {}; }).then(function (data) {
                if (!response.ok || !data.success) {
                    var error = new Error(data.error || 'İstek tamamlanamadı.');
                    error.code = data.code || '';
                    error.status = response.status;
                    throw error;
                }
                return data;
            });
        });
    }

    function fetchState() {
        return fetch('/masterchef/api/rooms/' + encodeURIComponent(roomCode) + '/state/', {
            headers: { 'Authorization': 'Bearer ' + getToken() }
        }).then(function (response) {
            return response.json().catch(function () { return {}; }).then(function (data) {
                if (response.ok && data.success && data.state) {
                    applyState(data.state);
                    return true;
                }
                if (data.code === 'invalid_session') {
                    forget();
                    stopPolling();
                    showGate('Oturumun süresi dolmuş. Yeniden katıl.');
                    return false;
                }
                if (data.code === 'room_not_found') {
                    stopPolling();
                    show('missing');
                }
                return false;
            });
        }).catch(function () { return false; });
    }

    function wsUrl() {
        var scheme = window.location.protocol === 'https:' ? 'wss://' : 'ws://';
        return scheme + window.location.host + '/ws/masterchef/' + roomCode + '/';
    }

    function send(message) {
        if (!socket || socket.readyState !== WebSocket.OPEN || !authed) {
            toast('Bağlantı kuruluyor, biraz bekle.', true);
            return false;
        }
        socket.send(JSON.stringify(message));
        return true;
    }

    function connect() {
        if (intentionalClose) return;
        if (!getToken()) {
            showGate('');
            return;
        }
        if (socket && (socket.readyState === WebSocket.OPEN ||
                socket.readyState === WebSocket.CONNECTING)) {
            return;
        }

        authed = false;
        show('loading');
        if (el.loadingTitle) el.loadingTitle.textContent = 'Odaya bağlanılıyor';
        if (el.loadingText) el.loadingText.textContent = 'Güvenli bağlantı kuruluyor…';

        try {
            socket = new WebSocket(wsUrl());
        } catch (error) {
            scheduleReconnect();
            return;
        }

        socket.addEventListener('open', function () {
            reconnectDelay = 1000;
            stopPolling();
            socket.send(JSON.stringify({
                type: 'authenticate',
                session_token: getToken()
            }));
            if (pingTimer) clearInterval(pingTimer);
            pingTimer = setInterval(function () {
                if (socket && socket.readyState === WebSocket.OPEN) {
                    socket.send(JSON.stringify({ type: 'ping' }));
                }
            }, 25000);
        });

        socket.addEventListener('message', function (event) {
            var data;
            try {
                data = JSON.parse(event.data);
            } catch (error) {
                return;
            }
            handleMessage(data);
        });

        socket.addEventListener('close', function () {
            authed = false;
            if (pingTimer) {
                clearInterval(pingTimer);
                pingTimer = null;
            }
            if (!intentionalClose && getToken()) {
                scheduleReconnect();
                startPolling();
            }
        });

        socket.addEventListener('error', function () {
            /* handled by the close event */
        });
    }

    function scheduleReconnect() {
        if (intentionalClose || reconnectTimer) return;
        reconnectTimer = setTimeout(function () {
            reconnectTimer = null;
            connect();
        }, reconnectDelay);
        reconnectDelay = Math.min(Math.round(reconnectDelay * 1.7), 10000);
    }

    function startPolling() {
        if (pollTimer || !getToken()) return;
        pollTimer = setInterval(fetchState, 5000);
    }

    function stopPolling() {
        if (pollTimer) {
            clearInterval(pollTimer);
            pollTimer = null;
        }
    }

    function handleMessage(data) {
        if (!data || !data.type) return;

        if (data.type === 'state') {
            applyState(data.state);
            return;
        }
        if (data.type === 'auth_ok') {
            authed = true;
            return;
        }
        if (data.type === 'pong') {
            if (data.server_now) {
                serverOffset = Date.parse(data.server_now) - Date.now();
            }
            return;
        }
        if (data.type === 'auth_required') {
            return;
        }
        if (data.type === 'error') {
            handleServerError(data.code, data.message);
        }
    }

    function handleServerError(code, message) {
        if (code === 'auth_failed' || code === 'invalid_session') {
            forget();
            if (socket) {
                try { socket.close(); } catch (error) { /* ignore */ }
            }
            socket = null;
            showGate(message || 'Oturumun süresi dolmuş. Yeniden katıl.');
            return;
        }
        if (code === 'room_not_found') {
            stopPolling();
            show('missing');
            return;
        }
        if (code === 'selection_limit' || code === 'invalid_option' ||
                code === 'time_up' || code === 'already_submitted' ||
                code === 'invalid_status') {
            toast(message || 'İşlem tamamlanamadı.', true);
            send({ type: 'get_state' });
            return;
        }
        toast(message || 'Bir şeyler ters gitti.', true);
        send({ type: 'get_state' });
    }

    /* ------------------------------------------------------------------
     * State rendering
     * ------------------------------------------------------------------ */

    function applyState(next) {
        if (!next) return;
        state = next;
        if (next.server_now) {
            serverOffset = Date.parse(next.server_now) - Date.now();
        }
        if (next.max_selections) {
            MAX_SELECTIONS = next.max_selections;
        }
        if (next.min_players) MIN_PLAYERS = next.min_players;
        if (next.max_players) MAX_PLAYERS = next.max_players;

        var status = next.status;
        var previousStatus = lastStatus;
        if (status === 'WAITING') {
            timeUp = false;
            autoSubmitted = false;
            renderLobby();
            show('lobby');
        } else if (status === 'GENERATING') {
            if (el.loadingTitle) el.loadingTitle.textContent = 'Yemek hazırlanıyor';
            if (el.loadingText) {
                el.loadingText.textContent =
                    'Yapay zekâ yemeği ve malzemeleri hazırlıyor. Bu birkaç saniye sürebilir…';
            }
            show('loading');
        } else if (status === 'IN_PROGRESS') {
            if (lastStatus !== 'IN_PROGRESS') {
                timeUp = false;
                autoSubmitted = false;
            }
            renderRound();
            show('round');
        } else if (status === 'JUDGING') {
            if (el.judgingTitle) el.judgingTitle.textContent = 'Tabak değerlendiriliyor';
            if (el.judgingCopy) {
                el.judgingCopy.textContent =
                    'Seçimler karşılaştırılıyor; sonuç birazdan açıklanacak…';
            }
            show('judging');
        } else if (status === 'FINISHED') {
            renderResult();
            show('result');
        } else {
            show('missing');
        }

        if (status === 'IN_PROGRESS' && previousStatus === 'FINISHED') {
            window.scrollTo({ top: 0, behavior: 'smooth' });
        }
        lastStatus = status;
    }

    function makeSlotCard(index, nameText, metaText, classes) {
        var card = document.createElement('article');
        card.className = 'chef-slot' + (classes ? ' ' + classes : '');
        var idx = document.createElement('span');
        idx.className = 'chef-slot-index';
        idx.textContent = String(index + 1);
        var title = document.createElement('h3');
        title.textContent = nameText;
        var meta = document.createElement('p');
        meta.className = 'chef-muted';
        meta.textContent = metaText;
        card.appendChild(idx);
        card.appendChild(title);
        card.appendChild(meta);
        return card;
    }

    function renderLobby() {
        var players = state.players || [];
        var you = state.you || {};

        if (el.slots) {
            el.slots.textContent = '';
            players.forEach(function (player, index) {
                var isYou = player.id === you.id;
                var bits = [];
                if (player.is_host) bits.push('Oda sahibi');
                bits.push(player.connected ? 'Bağlı' : 'Bağlantı yok');
                var card = makeSlotCard(
                    index,
                    player.name + (isYou ? ' (sen)' : ''),
                    bits.join(' · '),
                    isYou ? 'is-you' : ''
                );
                if (!player.connected) {
                    card.querySelector('.chef-muted').style.color = 'var(--chef-red)';
                }
                el.slots.appendChild(card);
            });
            // Show empty seats only until the minimum player count is met.
            for (var i = players.length; i < MIN_PLAYERS; i += 1) {
                el.slots.appendChild(
                    makeSlotCard(i, 'Bekleniyor…', 'Oyuncu bekleniyor', 'is-empty'));
            }
        }

        if (el.lobbyCount) {
            el.lobbyCount.textContent = players.length + '/' + MAX_PLAYERS + ' oyuncu';
        }

        if (el.duration) {
            el.duration.value = String(state.duration_seconds);
            el.duration.disabled = !you.is_host;
        }
        if (el.totalRounds) {
            el.totalRounds.value = String(state.total_rounds || 3);
            el.totalRounds.disabled = !you.is_host;
        }
        if (el.cuisine) {
            el.cuisine.value = state.cuisine || 'world';
            el.cuisine.disabled = !you.is_host;
        }

        var needPlayers = players.length < MIN_PLAYERS;
        var offline = players.some(function (player) { return !player.connected; });

        if (el.startBtn) {
            el.startBtn.disabled = !state.can_start;
            el.startBtn.textContent = needPlayers
                ? 'OYUNCU BEKLENİYOR'
                : (offline ? 'BAĞLANTI BEKLENİYOR'
                    : (you.is_host ? 'OYUNU BAŞLAT' : 'ODA SAHİBİ BAŞLATACAK'));
        }

        if (el.lobbyHint) {
            if (needPlayers) {
                el.lobbyHint.textContent =
                    'Oda kodunu paylaş; en az iki oyuncu katılınca oyun başlayabilir.';
            } else if (offline) {
                el.lobbyHint.textContent =
                    'Bütün oyuncuların bağlantısı açık olmalı. Bağlantıların gelmesini bekle.';
            } else if (!you.is_host) {
                el.lobbyHint.textContent =
                    'Hazırsan bekle; oda sahibi yemeği hazırlayıp eli başlatacak.';
            } else {
                el.lobbyHint.textContent =
                    'Süreyi seç ve yemeği hazırla. Oyuncular bağlı; başlatabilirsin.';
            }
        }

        setError(el.lobbyError, '');
    }

    function optionSignature() {
        var ids = (state.options || []).map(function (option) { return option.id; });
        return state.round_number + ':' + ids.join(',');
    }

    function renderRound() {
        var dish = state.dish || {};
        var you = state.you || {};

        if (dish.name) {
            if (el.dishName) el.dishName.textContent = dish.name;
            if (el.dishDesc) el.dishDesc.textContent = dish.description || '';
            if (el.dishCuisine) el.dishCuisine.textContent = dish.cuisine || '';
            if (el.dishImage) {
                var source = dish.image_url || '';
                var fallbackSrc = el.dishImage.dataset.fallback || '';
                if (source && el.dishImage.dataset.failedSource !== source) {
                    if (el.dishImage.getAttribute('src') !== source) {
                        el.dishImage.classList.remove('is-fallback');
                        el.dishImage.onerror = function () {
                            el.dishImage.onerror = null;
                            el.dishImage.dataset.failedSource = source;
                            if (fallbackSrc) el.dishImage.src = fallbackSrc;
                            el.dishImage.classList.add('is-fallback');
                        };
                        el.dishImage.src = source;
                    }
                } else if (fallbackSrc &&
                        el.dishImage.getAttribute('src') !== fallbackSrc) {
                    el.dishImage.src = fallbackSrc;
                    el.dishImage.classList.add('is-fallback');
                }
            }
        }

        if (el.roundLabel) {
            var total = state.total_rounds || 1;
            var current = state.round_number || 1;
            el.roundLabel.textContent = current + '. el / ' + total + ' el';
        }

        var signature = optionSignature();
        if (signature !== lastOptionsKey) {
            lastOptionsKey = signature;
            buildOptions();
        }

        syncRoundControls();
        renderClock();
    }

    function buildOptions() {
        if (!el.options) return;
        el.options.textContent = '';
        (state.options || []).forEach(function (option) {
            var button = document.createElement('button');
            button.type = 'button';
            button.className = 'chef-option';
            button.dataset.optionId = option.id;
            button.setAttribute('aria-pressed', 'false');
            button.textContent = option.name;
            button.addEventListener('click', function () {
                toggleOption(option.id);
            });
            el.options.appendChild(button);
        });
    }

    function toggleOption(optionId) {
        if (!state || state.status !== 'IN_PROGRESS') return;
        var you = state.you || {};
        if (you.submitted || timeUp) {
            toast('Seçim süresi doldu.', true);
            return;
        }
        var selections = (you.selections || []).slice();
        var index = selections.indexOf(optionId);
        if (index === -1) {
            if (selections.length >= MAX_SELECTIONS) {
                toast('Daha fazla malzeme seçemezsin.', true);
                return;
            }
            selections.push(optionId);
        } else {
            selections.splice(index, 1);
        }
        you.selections = selections;
        syncRoundControls();

        if (socket && socket.readyState === WebSocket.OPEN && authed) {
            socket.send(JSON.stringify({ type: 'toggle_selection', option_id: optionId }));
        } else {
            toast('Bağlantı yok; seçim kaydedilemedi.', true);
            fetchState();
        }
    }

    function syncRoundControls() {
        if (!state) return;
        var you = state.you || {};
        var selections = you.selections || [];
        var frozen = state.status !== 'IN_PROGRESS' || !!you.submitted || timeUp;

        if (el.round) el.round.classList.toggle('is-frozen', frozen);

        Array.prototype.forEach.call(
            (el.options && el.options.children) || [],
            function (button) {
                var pressed = selections.indexOf(button.dataset.optionId) !== -1;
                button.setAttribute('aria-pressed', pressed ? 'true' : 'false');
                button.disabled = frozen;
            }
        );

        if (el.selectionSummary) {
            el.selectionSummary.textContent = selections.length
                ? selections.length + '/' + MAX_SELECTIONS + ' malzeme seçtin'
                : '0/' + MAX_SELECTIONS + ' malzeme seçtin';
        }

        if (el.submitBtn) {
            el.submitBtn.disabled = frozen || selections.length === 0;
            el.submitBtn.textContent = you.submitted
                ? 'SEÇİMLER GÖNDERİLDİ'
                : 'SEÇİMLERİ GÖNDER';
        }

        if (el.opponent) {
            var others = (state.players || []).filter(function (player) {
                return player.id !== you.id;
            });
            el.opponent.classList.remove('connected', 'disconnected', 'waiting');
            if (!others.length) {
                el.opponent.textContent = 'Rakip bekleniyor';
                el.opponent.classList.add('waiting');
            } else {
                var submittedCount = others.filter(function (p) { return p.submitted; }).length;
                var offlineNames = others.filter(function (p) { return !p.connected; })
                    .map(function (p) { return p.name; });
                var waitingNames = others.filter(function (p) { return !p.submitted; })
                    .map(function (p) { return p.name; });
                el.opponent.classList.add(offlineNames.length ? 'disconnected' : 'connected');
                if (offlineNames.length) {
                    el.opponent.textContent =
                        'Bağlantısı kopan: ' + offlineNames.join(', ');
                } else if (submittedCount === others.length) {
                    el.opponent.textContent = 'Rakipler seçimlerini gönderdi ✓';
                } else if (others.length === 1) {
                    el.opponent.textContent =
                        'Rakip: ' + others[0].selection_count + ' seçim';
                } else {
                    el.opponent.textContent =
                        submittedCount + '/' + others.length + ' rakip gönderdi' +
                        (waitingNames.length ? ' · beklenen: ' + waitingNames.join(', ') : '');
                }
            }
        }
    }

    function renderClock() {
        if (!state || state.status !== 'IN_PROGRESS' || !state.deadline_at) {
            return;
        }
        var deadline = Date.parse(state.deadline_at);
        var remaining = Math.max(0, deadline - (Date.now() + serverOffset));
        var totalSeconds = Math.ceil(remaining / 1000);
        var minutes = Math.floor(totalSeconds / 60);
        var seconds = totalSeconds % 60;

        if (el.timer) {
            el.timer.textContent =
                (minutes < 10 ? '0' : '') + minutes + ':' +
                (seconds < 10 ? '0' : '') + seconds;
            el.timer.classList.toggle('is-warning', remaining <= 20000 && remaining > 10000);
            el.timer.classList.toggle('is-danger', remaining <= 10000 && remaining > 0);
        }

        if (remaining <= 0) {
            handleTimeUp();
        }
    }

    function handleTimeUp() {
        if (timeUp) return;
        timeUp = true;
        if (el.timer) {
            el.timer.textContent = '00:00';
            el.timer.classList.remove('is-warning');
            el.timer.classList.add('is-danger');
        }
        syncRoundControls();
        if (autoSubmitted) return;
        autoSubmitted = true;
        if (socket && socket.readyState === WebSocket.OPEN && authed) {
            socket.send(JSON.stringify({ type: 'submit' }));
        }
        setTimeout(function () {
            if (state && state.status === 'IN_PROGRESS') {
                if (el.judgingTitle) el.judgingTitle.textContent = 'Süre doldu';
                if (el.judgingCopy) {
                    el.judgingCopy.textContent = 'Seçimler değerlendiriliyor…';
                }
                show('judging');
            }
        }, 1200);
    }

    function chip(text, variant) {
        var span = document.createElement('span');
        span.className = 'chef-chip' + (variant ? ' is-' + variant : '');
        span.textContent = text;
        return span;
    }

    function renderResultCountdown() {
        if (!el.rematchNote || !state || state.status !== 'FINISHED') return;
        if (state.result && state.result.match_over) return;
        var you = state.you || {};
        if (!state.auto_advance_at) {
            el.rematchNote.textContent = you.is_host
                ? 'Sonraki el için hazırsın; başlatabilirsin.'
                : 'Yeni eli oda sahibi başlatabilir.';
            return;
        }
        if (state.auto_advance_ready === false) {
            el.rematchNote.textContent =
                'Oyuncular yeniden bağlanınca yeni el otomatik başlayacak.';
            return;
        }
        var remaining = Math.max(
            0, Date.parse(state.auto_advance_at) - (Date.now() + serverOffset)
        );
        var seconds = Math.ceil(remaining / 1000);
        if (seconds <= 0) {
            el.rematchNote.textContent = 'Yeni el başlıyor…';
            return;
        }
        el.rematchNote.textContent = you.is_host
            ? 'Yeni el ' + seconds + ' sn içinde otomatik başlayacak · hemen başlatabilirsin.'
            : 'Yeni el ' + seconds + ' sn içinde otomatik başlayacak.';
    }

    function renderResult() {
        var result = state.result || {};
        var you = state.you || {};
        var winner = result.winner || 'TIE';
        var matchOver = result.match_over || false;
        var roundNumber = result.round_number || 1;
        var totalRounds = result.total_rounds || 1;
        var matchWinner = result.match_winner || 'TIE';
        var matchScores = result.match_scores || {};

        if (el.resultBanner) {
            el.resultBanner.classList.remove('is-win', 'is-lose', 'is-tie');
            el.resultBanner.classList.add(
                winner === 'TIE' ? 'is-tie' : (winner === you.label ? 'is-win' : 'is-lose')
            );
        }

        if (el.resultEyebrow) {
            el.resultEyebrow.textContent = matchOver ? 'Maç bitti' : 'El bitti';
        }

        if (el.resultTitle) {
            if (matchOver) {
                if (matchWinner === 'TIE') {
                    el.resultTitle.textContent = 'Maç berabere bitti!';
                } else {
                    el.resultTitle.textContent = matchWinner === you.label
                        ? 'Maç kazandın!'
                        : 'Maç başka oyuncuya gitti';
                }
            } else {
                el.resultTitle.textContent = winner === 'TIE'
                    ? 'Bu el berabere!'
                    : (winner === you.label ? 'Bu el kazandın!' : 'Bu el başka oyuncunun oldu');
            }
        }

        if (el.resultReason) {
            var reason = result.reason || '';
            if (result.judged_by === 'nvidia') {
                reason += (reason ? ' ' : '') + '(AI hakem)';
            }
            if (matchOver) {
                var scoreParts = Object.keys(result.players || {}).map(function (label) {
                    var pdata = (result.players || {})[label] || {};
                    return (pdata.name || ('Oyuncu ' + label)) + ': ' +
                        (matchScores[label] || 0);
                });
                reason += ' — Skor (el sayısı): ' + scoreParts.join(' · ');
            }
            el.resultReason.textContent = reason;
        }

        if (el.resultGrid) {
            el.resultGrid.textContent = '';
            var labels = Object.keys(result.players || {});
            if (!labels.length && (state.players || []).length) {
                labels = state.players.map(function (p) { return p.label; })
                    .filter(function (label) { return label; });
            }
            labels.forEach(function (label) {
                var data = (result.players || {})[label] || {};
                var card = document.createElement('article');
                card.className = 'chef-result-card' +
                    (winner === label ? ' is-winner' : '') +
                    (you.label === label ? ' is-you' : '');
                card.setAttribute('data-label', label);

                var heading = document.createElement('h3');
                heading.textContent =
                    (data.name || ('Oyuncu ' + label)) +
                    (you.label === label ? ' (sen)' : '');
                var badge = document.createElement('small');
                badge.textContent = 'Maç: ' + (matchScores[label] || 0);
                heading.appendChild(badge);
                card.appendChild(heading);

                var scoreLine = document.createElement('p');
                scoreLine.className = 'chef-result-score';
                var scoreValue = document.createElement('span');
                scoreValue.textContent = String(
                    (result.scores && result.scores[label] != null)
                        ? result.scores[label]
                        : (data.score || 0)
                );
                var scoreUnit = document.createElement('small');
                scoreUnit.textContent = 'puan';
                scoreLine.appendChild(scoreValue);
                scoreLine.appendChild(scoreUnit);
                card.appendChild(scoreLine);

                var counts = document.createElement('p');
                counts.className = 'chef-muted';
                counts.textContent =
                    (data.correct_count || 0) + ' doğru · ' +
                    (data.wrong_count || 0) + ' yanlış · ' +
                    (data.missed_count || 0) + ' kaçırılan';
                card.appendChild(counts);

                var picks = document.createElement('div');
                picks.className = 'chef-pick-list';
                (data.correct || []).forEach(function (name) {
                    picks.appendChild(chip(name, 'correct'));
                });
                (data.wrong || []).forEach(function (name) {
                    picks.appendChild(chip(name, 'wrong'));
                });
                card.appendChild(picks);

                el.resultGrid.appendChild(card);
            });
        }

        if (el.trueIngredients) {
            el.trueIngredients.textContent = '';
            (result.true_ingredients || []).forEach(function (name) {
                el.trueIngredients.appendChild(chip(name, 'correct'));
            });
        }

        if (el.rematchBtn) {
            el.rematchBtn.disabled = !state.can_rematch;
            el.rematchBtn.textContent = matchOver ? 'YENİ MAÇ' : 'HEMEN BAŞLAT';
        }
        if (el.rematchNote) {
            if (matchOver) {
                el.rematchNote.textContent = 'Maç bitti. Yeni maç için oda sahibi başlatabilir.';
            } else {
                renderResultCountdown();
            }
        }
    }

    /* ------------------------------------------------------------------
     * Join gate
     * ------------------------------------------------------------------ */

    function showGate(message) {
        stopPolling();
        if (el.gateName && !el.gateName.value) {
            el.gateName.value = getSeatName() || localStorage.getItem(NAME_KEY) || '';
        }
        setError(el.gateError, message || '');
        show('gate');
        if (el.gateName) setTimeout(function () { el.gateName.focus(); }, 50);
    }

    function joinFromGate() {
        setError(el.gateError, '');
        var name = (el.gateName && el.gateName.value || '').trim().slice(0, 30);
        if (!name) {
            setError(el.gateError, 'Odaya katılmak için bir görünen ad gir.');
            if (el.gateName) el.gateName.focus();
            return;
        }
        localStorage.setItem(NAME_KEY, name);

        var seatName = getSeatName();
        var resumeToken = (getToken() && seatName === name) ? getToken() : '';

        busy(el.gateJoin, true, 'KATILINIYOR…');
        postJson('/masterchef/api/rooms/join/', {
            room_code: roomCode,
            name: name,
            session_token: resumeToken
        }).then(function (data) {
            remember(data.session_token, name);
            authed = false;
            connect();
        }).catch(function (error) {
            setError(el.gateError, error.message);
            busy(el.gateJoin, false);
        });
    }

    /* ------------------------------------------------------------------
     * Actions
     * ------------------------------------------------------------------ */

    if (el.gateJoin) {
        el.gateJoin.addEventListener('click', joinFromGate);
    }
    if (el.gateName) {
        el.gateName.addEventListener('keydown', function (event) {
            if (event.key === 'Enter') joinFromGate();
        });
    }

    if (el.startBtn) {
        el.startBtn.addEventListener('click', function () {
            if (!state || !state.can_start) return;
            el.startBtn.disabled = true;
            if (send({ type: 'start_game' })) {
                if (el.loadingTitle) el.loadingTitle.textContent = 'Yemek hazırlanıyor';
                if (el.loadingText) {
                    el.loadingText.textContent =
                        'Yapay zekâ yemeği ve malzemeleri hazırlıyor…';
                }
                show('loading');
            } else {
                el.startBtn.disabled = false;
            }
        });
    }

    if (el.duration) {
        el.duration.addEventListener('change', function () {
            var seconds = parseInt(el.duration.value, 10);
            el.duration.disabled = true;
            if (!send({ type: 'set_settings', duration: seconds })) {
                el.duration.disabled = false;
            }
        });
    }

    if (el.totalRounds) {
        el.totalRounds.addEventListener('change', function () {
            var rounds = parseInt(el.totalRounds.value, 10);
            el.totalRounds.disabled = true;
            if (!send({ type: 'set_settings', total_rounds: rounds })) {
                el.totalRounds.disabled = false;
            }
        });
    }

    if (el.cuisine) {
        el.cuisine.addEventListener('change', function () {
            var cuisine = el.cuisine.value;
            el.cuisine.disabled = true;
            if (!send({ type: 'set_settings', cuisine: cuisine })) {
                el.cuisine.disabled = false;
            }
        });
    }

    if (el.submitBtn) {
        el.submitBtn.addEventListener('click', function () {
            if (!state || state.status !== 'IN_PROGRESS') return;
            var you = state.you || {};
            if (you.submitted) return;
            if (!you.selections || !you.selections.length) {
                toast('Önce en az bir malzeme seç.', true);
                return;
            }
            el.submitBtn.disabled = true;
            if (send({ type: 'submit' })) {
                you.submitted = true;
                syncRoundControls();
                toast('Seçimler gönderildi. Diğer oyuncular bekleniyor…');
            } else {
                el.submitBtn.disabled = false;
            }
        });
    }

    if (el.rematchBtn) {
        el.rematchBtn.addEventListener('click', function () {
            if (!state || !state.can_rematch) return;
            el.rematchBtn.disabled = true;
            if (!send({ type: 'rematch' })) {
                el.rematchBtn.disabled = false;
            }
        });
    }

    /* ------------------------------------------------------------------
     * Share
     * ------------------------------------------------------------------ */

    function copyText(text) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            return navigator.clipboard.writeText(text);
        }
        return new Promise(function (resolve, reject) {
            try {
                var area = document.createElement('textarea');
                area.value = text;
                area.setAttribute('readonly', '');
                area.style.position = 'fixed';
                area.style.opacity = '0';
                document.body.appendChild(area);
                area.select();
                document.execCommand('copy');
                document.body.removeChild(area);
                resolve();
            } catch (error) {
                reject(error);
            }
        });
    }

    if (el.copyCode) {
        el.copyCode.addEventListener('click', function () {
            copyText(roomCode).then(function () {
                toast('Oda kodu kopyalandı: ' + roomCode);
            }).catch(function () {
                toast('Oda kodu: ' + roomCode);
            });
        });
    }

    if (el.shareBtn) {
        el.shareBtn.addEventListener('click', function () {
            var link = window.location.origin + '/masterchef/?oda=' + roomCode;
            if (navigator.share) {
                navigator.share({
                    title: 'Master Chef',
                    text: 'Master Chef odama katıl! Oda kodu: ' + roomCode,
                    url: link
                }).catch(function () { /* dismissed */ });
                return;
            }
            copyText(link).then(function () {
                toast('Davet bağlantısı kopyalandı.');
            }).catch(function () {
                toast(link);
            });
        });
    }

    /* ------------------------------------------------------------------
     * Boot
     * ------------------------------------------------------------------ */

    document.addEventListener('visibilitychange', function () {
        if (document.visibilityState !== 'visible') return;
        if (!getToken()) return;
        if (!socket || socket.readyState === WebSocket.CLOSED ||
                socket.readyState === WebSocket.CLOSING) {
            connect();
        }
        if (state && state.status === 'IN_PROGRESS') renderClock();
    });

    window.addEventListener('beforeunload', function () {
        intentionalClose = true;
        if (socket) {
            try { socket.close(); } catch (error) { /* ignore */ }
        }
    });

    clockTimer = setInterval(function () {
        if (!state) return;
        if (state.status === 'IN_PROGRESS') {
            renderClock();
        } else if (state.status === 'FINISHED') {
            renderResultCountdown();
        }
    }, 250);

    if (!roomExists) {
        show('missing');
    } else if (getToken()) {
        connect();
    } else {
        showGate('');
    }
})();
