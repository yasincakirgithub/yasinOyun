(function () {
    'use strict';

    var body = document.body;
    var roomCode = (body.dataset.roomCode || '').toUpperCase();
    var roomExists = body.dataset.roomExists === '1';

    var NAME_KEY = 'turta:name';
    var TOKEN_KEY = 'turta:session:' + roomCode;
    var SEAT_KEY = 'turta:seatname:' + roomCode;

    var SECTIONS = [
        'turta-loading', 'turta-gate', 'turta-lobby', 'turta-generating',
        'turta-writing', 'turta-picking', 'turta-reveal', 'turta-finished',
        'turta-missing'
    ];

    var state = null;
    var socket = null;
    var authed = false;
    var intentionalClose = false;

    var reconnectTimer = null;
    var reconnectDelay = 1000;
    var pollTimer = null;
    var pingTimer = null;
    var phaseClockTimer = null;
    var revealTimer = null;
    var toastTimer = null;

    var serverOffset = 0;
    var lastStatus = '';
    var lastPhaseKey = '';
    var selectedOptionId = '';
    var writingDirty = false;
    var bluffSubmitting = false;
    var jokerPending = false;
    var timeUpRequested = '';
    var revealAdvanceRequested = '';
    var suppressSettings = false;

    var el = {
        loading: document.getElementById('turta-loading'),
        loadingTitle: document.getElementById('loading-title'),
        loadingText: document.getElementById('loading-text'),

        gate: document.getElementById('turta-gate'),
        gateName: document.getElementById('gate-name'),
        gateError: document.getElementById('gate-error'),
        gateJoin: document.getElementById('gate-join-btn'),

        lobby: document.getElementById('turta-lobby'),
        lobbyCount: document.getElementById('lobby-count'),
        lobbyHint: document.getElementById('lobby-hint'),
        lobbyError: document.getElementById('lobby-error'),
        playerList: document.getElementById('player-list'),
        category: document.getElementById('category-select'),
        rounds: document.getElementById('rounds-select'),
        duration: document.getElementById('duration-select'),
        pick: document.getElementById('pick-select'),
        startBtn: document.getElementById('start-btn'),
        startNote: document.getElementById('start-note'),

        generating: document.getElementById('turta-generating'),
        generatingTitle: document.getElementById('generating-title'),

        writing: document.getElementById('turta-writing'),
        writingRound: document.getElementById('writing-round'),
        writingCategory: document.getElementById('writing-category'),
        writingTimer: document.getElementById('writing-timer'),
        writingQuestion: document.getElementById('writing-question'),
        bluffInput: document.getElementById('bluff-input'),
        bluffCounter: document.getElementById('bluff-counter'),
        jokerBtn: document.getElementById('joker-btn'),
        submitBluffBtn: document.getElementById('submit-bluff-btn'),
        bluffError: document.getElementById('bluff-error'),
        writingStatus: document.getElementById('writing-status'),
        writingPlayers: document.getElementById('writing-players'),
        writingHint: document.getElementById('writing-hint'),

        picking: document.getElementById('turta-picking'),
        pickingRound: document.getElementById('picking-round'),
        pickingCategory: document.getElementById('picking-category'),
        pickingTimer: document.getElementById('picking-timer'),
        pickingQuestion: document.getElementById('picking-question'),
        pickOptions: document.getElementById('pick-options'),
        submitPickBtn: document.getElementById('submit-pick-btn'),
        pickingStatus: document.getElementById('picking-status'),
        pickError: document.getElementById('pick-error'),

        reveal: document.getElementById('turta-reveal'),
        revealTrue: document.getElementById('reveal-true'),
        revealFact: document.getElementById('reveal-fact'),
        revealYourResult: document.getElementById('reveal-your-result'),
        revealOptions: document.getElementById('reveal-options'),
        revealLeaderboard: document.getElementById('reveal-leaderboard'),
        revealCountdown: document.getElementById('reveal-countdown'),

        finished: document.getElementById('turta-finished'),
        finishedWinner: document.getElementById('finished-winner'),
        finalLeaderboard: document.getElementById('final-leaderboard'),
        finalQuestion: document.getElementById('final-question'),
        finalAnswer: document.getElementById('final-answer'),
        rematchBtn: document.getElementById('rematch-btn'),
        rematchNote: document.getElementById('rematch-note'),

        missing: document.getElementById('turta-missing'),
        toast: document.getElementById('toast'),
        copyCode: document.getElementById('copy-code-btn'),
        shareBtn: document.getElementById('share-btn')
    };

    /* ------------------------------------------------------------------
     * Storage / small helpers
     * ------------------------------------------------------------------ */

    function getToken() {
        return sessionStorage.getItem(TOKEN_KEY) ||
            localStorage.getItem(TOKEN_KEY) || '';
    }

    function rememberToken(token) {
        if (!token) return;
        sessionStorage.setItem(TOKEN_KEY, token);
        localStorage.setItem(TOKEN_KEY, token);
    }

    function clearToken() {
        sessionStorage.removeItem(TOKEN_KEY);
        localStorage.removeItem(TOKEN_KEY);
    }

    function storedName() {
        return sessionStorage.getItem(SEAT_KEY) ||
            localStorage.getItem(SEAT_KEY) ||
            localStorage.getItem(NAME_KEY) || '';
    }

    function rememberName(name) {
        if (!name) return;
        sessionStorage.setItem(SEAT_KEY, name);
        localStorage.setItem(SEAT_KEY, name);
        localStorage.setItem(NAME_KEY, name);
    }

    function setText(id, text) {
        var node = typeof id === 'string' ? document.getElementById(id) : id;
        if (node) node.textContent = text == null ? '' : String(text);
    }

    function setBusy(button, busy, text) {
        if (!button) return;
        button.disabled = busy;
        if (!button.dataset.label) button.dataset.label = button.textContent;
        button.textContent = busy ? text : button.dataset.label;
    }

    function showError(id, message) {
        var node = typeof id === 'string' ? document.getElementById(id) : id;
        if (!node) return;
        node.textContent = message || '';
        node.hidden = !message;
        node.classList.toggle('hidden', !message);
    }

    function clearErrors() {
        showError(el.gateError, '');
        showError(el.lobbyError, '');
        showError(el.bluffError, '');
        showError(el.pickError, '');
    }

    function toast(message) {
        if (!el.toast) return;
        el.toast.textContent = message || '';
        el.toast.hidden = !message;
        el.toast.classList.toggle('hidden', !message);
        if (toastTimer) window.clearTimeout(toastTimer);
        if (message) {
            toastTimer = window.setTimeout(function () {
                el.toast.hidden = true;
                el.toast.classList.add('hidden');
            }, 3400);
        }
    }

    function showSection(id) {
        SECTIONS.forEach(function (sectionId) {
            var node = document.getElementById(sectionId);
            if (!node) return;
            node.classList.toggle('hidden', sectionId !== id);
        });
    }

    function formatClock(seconds) {
        seconds = Math.max(0, Math.ceil(seconds));
        var minutes = Math.floor(seconds / 60);
        var rest = seconds % 60;
        return (minutes < 10 ? '0' : '') + minutes + ':' + (rest < 10 ? '0' : '') + rest;
    }

    function firstName(name) {
        return String(name || '').split(' ')[0];
    }

    /* ------------------------------------------------------------------
     * WebSocket
     * ------------------------------------------------------------------ */

    function wsUrl() {
        var protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        return protocol + '//' + window.location.host + '/ws/turta/' +
            encodeURIComponent(roomCode) + '/';
    }

    function connect() {
        if (!roomCode || !getToken()) return;
        if (socket && (socket.readyState === WebSocket.OPEN ||
                       socket.readyState === WebSocket.CONNECTING)) {
            return;
        }
        try {
            socket = new WebSocket(wsUrl());
        } catch (error) {
            scheduleReconnect();
            return;
        }

        socket.addEventListener('open', function () {
            reconnectDelay = 1000;
            stopPolling();
            startPing();
            send({
                type: 'authenticate',
                session_token: getToken()
            });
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
            stopPing();
            if (intentionalClose) return;
            if (getToken()) {
                scheduleReconnect();
                startPolling();
            }
        });

        socket.addEventListener('error', function () {
            // The close handler drives the reconnect.
        });
    }

    function send(payload) {
        if (!socket || socket.readyState !== WebSocket.OPEN) {
            return false;
        }
        socket.send(JSON.stringify(payload));
        return true;
    }

    function requestState() {
        if (!send({ type: 'get_state' })) {
            pollState();
        }
    }

    function scheduleReconnect() {
        if (reconnectTimer || intentionalClose) return;
        reconnectTimer = window.setTimeout(function () {
            reconnectTimer = null;
            connect();
        }, reconnectDelay);
        reconnectDelay = Math.min(8000, reconnectDelay + 1200);
    }

    function startPing() {
        stopPing();
        pingTimer = window.setInterval(function () {
            send({ type: 'ping' });
        }, 25000);
    }

    function stopPing() {
        if (pingTimer) {
            window.clearInterval(pingTimer);
            pingTimer = null;
        }
    }

    function handleMessage(data) {
        if (!data || !data.type) return;
        if (data.type === 'state' && data.state) {
            render(data.state);
            return;
        }
        if (data.type === 'auth_ok') {
            authed = true;
            stopPolling();
            clearErrors();
            send({ type: 'get_state' });
            return;
        }
        if (data.type === 'auth_required') {
            if (!getToken()) showGate();
            return;
        }
        if (data.type === 'pong') {
            if (data.server_now) {
                serverOffset = new Date(data.server_now).getTime() - Date.now();
            }
            return;
        }
        if (data.type === 'joker') {
            jokerPending = false;
            if (el.bluffInput) {
                el.bluffInput.value = data.suggestion || '';
                writingDirty = true;
                updateCounter();
                updateBluffButton();
                el.bluffInput.focus();
            }
            updateJokerButton();
            toast('Joker bir blöf fısıldadı.');
            return;
        }
        if (data.type === 'error') {
            handleServerError(data);
        }
    }

    function handleServerError(data) {
        var code = data.code || '';
        var message = data.message || 'Bir şeyler ters gitti.';
        if (jokerPending) {
            jokerPending = false;
            updateJokerButton();
        }
        if (code === 'auth_failed' || code === 'room_not_found') {
            authed = false;
            if (code === 'auth_failed') {
                clearToken();
                showGate(message);
            } else {
                showSection('turta-missing');
            }
            return;
        }
        if (code === 'joker_failed') {
            jokerPending = false;
            toast(message);
            return;
        }
        if (code === 'auth_required') {
            if (!getToken()) showGate(message);
            return;
        }
        if (lastStatus === 'WRITING') {
            showError(el.bluffError, message);
            bluffSubmitting = false;
            updateBluffButton();
            return;
        }
        if (lastStatus === 'PICKING') {
            showError(el.pickError, message);
            return;
        }
        if (lastStatus === 'WAITING') {
            showError(el.lobbyError, message);
            return;
        }
        if (lastStatus === '') {
            showError(el.gateError, message);
            return;
        }
        toast(message);
    }

    /* ------------------------------------------------------------------
     * Polling fallback
     * ------------------------------------------------------------------ */

    function startPolling() {
        if (pollTimer) return;
        pollTimer = window.setInterval(pollState, 3500);
        pollState();
    }

    function stopPolling() {
        if (pollTimer) {
            window.clearInterval(pollTimer);
            pollTimer = null;
        }
    }

    async function pollState() {
        var token = getToken();
        if (!token) return;
        try {
            var response = await fetch('/turta/api/rooms/' + encodeURIComponent(roomCode) + '/state/', {
                headers: { 'X-Player-Token': token },
            });
            var data = await response.json().catch(function () { return {}; });
            if (response.status === 401) {
                clearToken();
                showGate('Oturum süresi doldu; yeniden katıl.');
                stopPolling();
                return;
            }
            if (response.status === 404) {
                showSection('turta-missing');
                stopPolling();
                return;
            }
            if (response.ok && data.success && data.state) {
                render(data.state);
            }
        } catch (error) {
            // Network hiccup: the WebSocket reconnect will take over.
        }
    }

    /* ------------------------------------------------------------------
     * Render entry point
     * ------------------------------------------------------------------ */

    function render(next) {
        var previousStatus = state ? state.status : '';
        var previousRound = state ? state.round_number : null;
        state = next;
        if (next.server_now) {
            serverOffset = new Date(next.server_now).getTime() - Date.now();
        }

        var status = next.status || '';
        var phaseKey = status + ':' + (next.round_number || 0);
        if (phaseKey !== lastPhaseKey) {
            onPhaseChange(previousStatus, status, previousRound, next.round_number);
            lastPhaseKey = phaseKey;
        }
        lastStatus = status;

        setText('copy-code-btn', next.room_code || roomCode);

        if (status === 'WAITING') {
            showSection('turta-lobby');
            renderLobby();
        } else if (status === 'GENERATING') {
            showSection('turta-generating');
            stopPhaseClock();
            stopRevealClock();
        } else if (status === 'WRITING') {
            showSection('turta-writing');
            renderWriting();
        } else if (status === 'PICKING') {
            showSection('turta-picking');
            renderPicking();
        } else if (status === 'REVEAL') {
            showSection('turta-reveal');
            stopPhaseClock();
            renderReveal();
        } else if (status === 'FINISHED') {
            showSection('turta-finished');
            stopPhaseClock();
            stopRevealClock();
            renderFinished();
        } else {
            showSection('turta-missing');
        }
    }

    function onPhaseChange(previousStatus, status, previousRound, roundNumber) {
        writingDirty = false;
        bluffSubmitting = false;
        jokerPending = false;
        timeUpRequested = '';
        clearErrors();
        stopPhaseClock();
        stopRevealClock();

        if (status === 'WRITING') {
            selectedOptionId = '';
            if (el.bluffInput) {
                el.bluffInput.value = state && state.you ? (state.you.fake_answer || '') : '';
                el.bluffInput.disabled = false;
            }
            updateCounter();
        }
        if (status === 'PICKING') {
            selectedOptionId = state && state.you ? (state.you.pick_option_id || '') : '';
        }
    }

    /* ------------------------------------------------------------------
     * Lobby
     * ------------------------------------------------------------------ */

    function renderLobby() {
        var players = state.players || [];
        var connected = players.filter(function (player) { return player.connected; }).length;
        var isHost = Boolean(state.you && state.you.is_host);

        setText(el.lobbyCount, players.length + '/' + (state.max_players || 10) + ' oyuncu');
        setText(el.lobbyHint,
            players.length < (state.min_players || 2)
                ? 'En az ' + (state.min_players || 2) + ' oyuncu gerekiyor. Oda kodunu paylaş.'
                : 'Herkes bağlıysa oda sahibi oyunu başlatabilir.');

        renderLobbyPlayers(players);
        updateSettingsSelects(isHost);
        updateStartButton(isHost, players, connected);
    }

    function renderLobbyPlayers(players) {
        if (!el.playerList) return;
        el.playerList.innerHTML = '';
        players.forEach(function (player) {
            var card = document.createElement('div');
            card.className = 'turta-player';
            if (player.id === state.you.id) card.classList.add('is-you');
            if (player.is_host) card.classList.add('is-host');

            var name = document.createElement('span');
            name.className = 'turta-player-name';
            name.textContent = player.name;
            card.appendChild(name);

            var meta = document.createElement('span');
            meta.className = 'turta-player-meta';
            var dot = document.createElement('span');
            dot.className = 'turta-dot' + (player.connected ? ' online' : '');
            meta.appendChild(dot);
            var label = document.createElement('span');
            if (player.id === state.you.id) {
                label.textContent = 'Sen';
            } else if (player.is_host) {
                label.textContent = player.connected ? 'Oda sahibi · bağlı' : 'Oda sahibi · çevrimdışı';
            } else {
                label.textContent = player.connected ? 'Bağlı' : 'Çevrimdışı';
            }
            meta.appendChild(label);
            card.appendChild(meta);
            el.playerList.appendChild(card);
        });
    }

    function updateSettingsSelects(isHost) {
        var disabled = !isHost;
        [el.category, el.rounds, el.duration, el.pick].forEach(function (select) {
            if (select) select.disabled = disabled;
        });
        suppressSettings = true;
        if (el.category) el.category.value = state.category || 'karisik';
        if (el.rounds) el.rounds.value = String(state.total_rounds || 3);
        if (el.duration) el.duration.value = String(state.duration_seconds || 90);
        if (el.pick) el.pick.value = String(state.pick_seconds || 45);
        window.setTimeout(function () { suppressSettings = false; }, 0);
    }

    function updateStartButton(isHost, players, connected) {
        if (!el.startBtn) return;
        var ready = Boolean(state.can_start);
        el.startBtn.disabled = !ready;
        if (!isHost) {
            el.startBtn.textContent = 'ODA SAHİBİ BAŞLATACAK';
            setText(el.startNote, 'Oda sahibi bekleniyor.');
            return;
        }
        el.startBtn.textContent = 'OYUNU BAŞLAT';
        if (players.length < (state.min_players || 2)) {
            setText(el.startNote, 'En az ' + (state.min_players || 2) + ' oyuncu gerekli.');
        } else if (connected < players.length) {
            setText(el.startNote, 'Bekleyen oyuncular var; herkesin bağlanması gerekiyor.');
        } else {
            setText(el.startNote, 'Herkes hazır. Turtayı fırına ver!');
        }
    }

    function sendSettings() {
        if (suppressSettings || !state || !state.you || !state.you.is_host) return;
        send({
            type: 'set_settings',
            category: el.category ? el.category.value : state.category,
            total_rounds: el.rounds ? parseInt(el.rounds.value, 10) : state.total_rounds,
            duration: el.duration ? parseInt(el.duration.value, 10) : state.duration_seconds,
            pick_seconds: el.pick ? parseInt(el.pick.value, 10) : state.pick_seconds,
        });
    }

    /* ------------------------------------------------------------------
     * Writing
     * ------------------------------------------------------------------ */

    function renderWriting() {
        var question = state.question || {};
        var players = state.players || [];

        setText(el.writingRound, (state.round_number || 1) + '. tur / ' + (state.total_rounds || 1));
        setText(el.writingCategory, question.category_label || state.category_label || 'Karışık');
        setText(el.writingQuestion, question.text || '');
        setText(el.writingStatus, state.submitted_count + '/' + players.length + ' blöf geldi');
        setText(el.writingHint, state.you.submitted
            ? 'Blöfün alındı. Diğer oyuncuları bekliyoruz; süre dolunca cevaplar karışacak.'
            : 'Herkes gönderince cevaplar karışacak ve doğruyu arayacaksın.');

        renderMiniPlayers(players, 'writing');

        var submitted = Boolean(state.you.submitted);
        if (el.bluffInput) {
            if (!writingDirty && document.activeElement !== el.bluffInput) {
                el.bluffInput.value = state.you.fake_answer || '';
            }
            el.bluffInput.disabled = submitted;
        }
        updateCounter();
        updateBluffButton();
        updateJokerButton();
        startPhaseClock(state.deadline_at, el.writingTimer);
    }

    function renderMiniPlayers(players, mode) {
        if (!el.writingPlayers) return;
        el.writingPlayers.innerHTML = '';
        players.forEach(function (player) {
            var row = document.createElement('div');
            row.className = 'turta-mini-player';
            if (player.id === state.you.id) row.classList.add('is-you');

            var name = document.createElement('span');
            name.className = 'turta-mini-name';
            name.textContent = player.name;
            row.appendChild(name);

            var status = document.createElement('span');
            status.className = 'turta-mini-state';
            if (!player.connected) {
                status.textContent = 'çevrimdışı';
                status.classList.add('offline');
            } else if (mode === 'writing') {
                status.textContent = player.submitted ? 'hazır' : 'yazıyor…';
                if (player.submitted) status.classList.add('done');
            } else {
                status.textContent = player.picked ? 'seçti' : 'düşünüyor…';
                if (player.picked) status.classList.add('done');
            }
            row.appendChild(status);
            el.writingPlayers.appendChild(row);
        });
    }

    function updateCounter() {
        if (!el.bluffCounter || !el.bluffInput) return;
        setText(el.bluffCounter, (el.bluffInput.value || '').length + '/90');
    }

    function updateBluffButton() {
        if (!el.submitBluffBtn) return;
        if (!state || !state.you) return;
        if (state.you.submitted) {
            el.submitBluffBtn.disabled = true;
            el.submitBluffBtn.textContent = 'BLÖFÜN GÖNDERİLDİ';
            return;
        }
        if (bluffSubmitting) {
            el.submitBluffBtn.disabled = true;
            el.submitBluffBtn.textContent = 'GÖNDERİLİYOR...';
            return;
        }
        el.submitBluffBtn.textContent = 'BLÖFÜ GÖNDER';
        var text = (el.bluffInput.value || '').trim();
        el.submitBluffBtn.disabled = !text || text.length > 90;
    }

    function updateJokerButton() {
        if (!el.jokerBtn) return;
        var used = Boolean(state && state.you && state.you.joker_used);
        var submitted = Boolean(state && state.you && state.you.submitted);
        // A state that already reports the joker as spent wins over a lost
        // response; otherwise the button would stay on "thinking" forever.
        if (jokerPending && used) jokerPending = false;
        el.jokerBtn.disabled = used || submitted || jokerPending;
        if (jokerPending) {
            el.jokerBtn.textContent = '🃏 Joker düşünüyor…';
        } else if (used) {
            el.jokerBtn.textContent = '🃏 Joker kullanıldı';
        } else {
            el.jokerBtn.textContent = '🃏 Joker önerisi';
        }
    }

    function submitBluff() {
        if (!el.bluffInput || bluffSubmitting) return;
        var text = (el.bluffInput.value || '').trim();
        if (!text) {
            showError(el.bluffError, 'Önce bir blöf yaz.');
            el.bluffInput.focus();
            return;
        }
        if (text.length > 90) {
            showError(el.bluffError, 'Blöf en fazla 90 karakter olabilir.');
            return;
        }
        bluffSubmitting = true;
        updateBluffButton();
        showError(el.bluffError, '');
        if (!send({ type: 'submit_bluff', text: text })) {
            bluffSubmitting = false;
            updateBluffButton();
            toast('Bağlantı yok; birazdan tekrar dene.');
        }
    }

    function useJoker() {
        if (!state || !state.you || state.you.submitted || jokerPending) return;
        if (!send({ type: 'suggest_bluff' })) {
            toast('Bağlantı yok; joker şu an kullanılamıyor.');
            return;
        }
        jokerPending = true;
        updateJokerButton();
    }

    /* ------------------------------------------------------------------
     * Picking
     * ------------------------------------------------------------------ */

    function renderPicking() {
        var question = state.question || {};
        var players = state.players || [];
        var picked = Boolean(state.you.picked);

        setText(el.pickingRound, (state.round_number || 1) + '. tur / ' + (state.total_rounds || 1));
        setText(el.pickingCategory, question.category_label || state.category_label || 'Karışık');
        setText(el.pickingQuestion, question.text || '');
        setText(el.pickingStatus, state.picked_count + '/' + players.length + ' oyuncu seçti');

        if (picked) {
            selectedOptionId = state.you.pick_option_id || '';
        } else if (selectedOptionId && !(state.options || []).some(function (option) {
            return option.id === selectedOptionId;
        })) {
            selectedOptionId = '';
        }

        renderPickOptions();
        updatePickButton();
        startPhaseClock(state.deadline_at, el.pickingTimer);
    }

    function renderPickOptions() {
        if (!el.pickOptions) return;
        var options = state.options || [];
        var picked = Boolean(state.you.picked);
        el.pickOptions.innerHTML = '';

        options.forEach(function (option, index) {
            var button = document.createElement('button');
            button.type = 'button';
            button.className = 'turta-option';
            if (option.id === selectedOptionId) button.classList.add('is-selected');
            button.disabled = picked;

            var key = document.createElement('span');
            key.className = 'turta-option-key';
            key.textContent = String.fromCharCode(65 + (index % 26));
            button.appendChild(key);

            var text = document.createElement('span');
            text.className = 'turta-option-text';
            text.textContent = option.text;
            button.appendChild(text);

            button.addEventListener('click', function () {
                if (state.you.picked) return;
                selectedOptionId = option.id;
                renderPickOptions();
                updatePickButton();
            });
            el.pickOptions.appendChild(button);
        });
    }

    function updatePickButton() {
        if (!el.submitPickBtn) return;
        var picked = Boolean(state && state.you && state.you.picked);
        if (picked) {
            el.submitPickBtn.disabled = true;
            el.submitPickBtn.textContent = 'CEVABIN KİLİTLENDİ';
        } else {
            el.submitPickBtn.disabled = !selectedOptionId;
            el.submitPickBtn.textContent = 'CEVABI KİLİTLE';
        }
    }

    function submitPick() {
        if (!selectedOptionId || !state || state.you.picked) return;
        showError(el.pickError, '');
        if (!send({ type: 'submit_pick', option_id: selectedOptionId })) {
            toast('Bağlantı yok; birazdan tekrar dene.');
        }
    }

    /* ------------------------------------------------------------------
     * Reveal
     * ------------------------------------------------------------------ */

    function renderReveal() {
        var result = state.result || {};
        var me = null;
        (result.players || []).forEach(function (player) {
            if (player.id === state.you.id) me = player;
        });

        setText(el.revealTrue, result.true_answer || '—');
        setText(el.revealFact, result.fun_fact || 'Doğru cevap açıklandı. Puanlar tabloya işlendi.');
        renderYourResult(me, result);
        renderRevealOptions(result);
        renderLeaderboard(el.revealLeaderboard, result.leaderboard || state.leaderboard || []);
        startRevealClock(state.auto_advance_at, result.match_over);
    }

    function renderYourResult(me, result) {
        if (!el.revealYourResult) return;
        el.revealYourResult.innerHTML = '';
        if (!me) return;

        addChip(el.revealYourResult, '+' + (me.round_points || 0) + ' puan', 'gold');
        if (me.correct_pick) {
            addChip(el.revealYourResult, 'Doğruyu buldun +1', 'positive');
        } else if (me.picked) {
            addChip(el.revealYourResult, 'Yanlış cevap', 'negative');
        } else {
            addChip(el.revealYourResult, 'Cevap vermedin', 'negative');
        }
        if (me.fooled_count > 0) {
            addChip(
                el.revealYourResult,
                'Blöfün ' + me.fooled_count + ' kişiyi kandırdı +' + (me.fooled_count * 2),
                'positive'
            );
        } else if (me.fake_answer) {
            addChip(el.revealYourResult, 'Blöfünü kimse yemedi', '');
        } else {
            addChip(el.revealYourResult, 'Blöf yazmadın', '');
        }
        addChip(el.revealYourResult, 'Toplam ' + (me.score || 0) + ' puan', '');
    }

    function addChip(parent, text, tone) {
        var chip = document.createElement('span');
        chip.className = 'turta-result-chip' + (tone ? ' ' + tone : '');
        chip.textContent = text;
        parent.appendChild(chip);
    }

    function renderRevealOptions(result) {
        if (!el.revealOptions) return;
        el.revealOptions.innerHTML = '';
        (result.options || []).forEach(function (option) {
            var card = document.createElement('div');
            card.className = 'turta-reveal-option';
            if (option.is_true) card.classList.add('is-true');
            if (option.author_id && option.author_id === state.you.id) card.classList.add('is-yours');

            var head = document.createElement('div');
            head.className = 'turta-reveal-option-head';

            var text = document.createElement('span');
            text.className = 'turta-reveal-option-text';
            text.textContent = option.text;
            head.appendChild(text);

            var score = document.createElement('span');
            score.className = 'turta-reveal-option-score';
            if (option.is_true) {
                score.textContent = option.picked_count + ' kişi bildi';
            } else {
                score.textContent = '+' + option.points + ' puan · ' + option.picked_count + ' av';
            }
            head.appendChild(score);
            card.appendChild(head);

            var meta = document.createElement('p');
            meta.className = 'turta-reveal-option-meta';
            if (option.is_true) {
                meta.textContent = 'Gerçek cevap';
            } else {
                meta.textContent = (option.author_name || 'Bir oyuncu') + ' adlı oyuncunun blöfü';
            }
            if (option.picked_by && option.picked_by.length) {
                meta.textContent += ' · Seçenler: ' + option.picked_by.join(', ');
            } else {
                meta.textContent += ' · Kimse seçmedi';
            }
            card.appendChild(meta);
            el.revealOptions.appendChild(card);
        });
    }

    function renderLeaderboard(container, rows) {
        if (!container) return;
        container.innerHTML = '';
        (rows || []).forEach(function (row) {
            var item = document.createElement('li');
            if (row.id === state.you.id) item.classList.add('is-you');

            var name = document.createElement('span');
            name.className = 'turta-lb-name';
            name.textContent = row.name;
            item.appendChild(name);

            var score = document.createElement('span');
            score.className = 'turta-lb-score';
            score.textContent = row.score + ' puan';
            item.appendChild(score);
            container.appendChild(item);
        });
    }

    /* ------------------------------------------------------------------
     * Finished
     * ------------------------------------------------------------------ */

    function renderFinished() {
        var result = state.result || {};
        var leaders = result.leaders || [];
        var winnerLine = '';

        if (leaders.length === 1) {
            winnerLine = leaders[0].name + ' kazandı · ' + leaders[0].score + ' puan';
        } else if (leaders.length > 1) {
            winnerLine = leaders.map(function (player) { return player.name; }).join(', ') +
                ' berabere · ' + leaders[0].score + ' puan';
        } else {
            winnerLine = 'Oyun tamamlandı.';
        }
        setText(el.finishedWinner, winnerLine);
        renderLeaderboard(el.finalLeaderboard, result.leaderboard || state.leaderboard || []);

        var question = state.question || {};
        setText(el.finalQuestion, question.text || 'Son soru bilgisi yok.');
        setText(el.finalAnswer, result.true_answer ? 'Doğru cevap: ' + result.true_answer : '');

        if (el.rematchBtn) {
            el.rematchBtn.classList.toggle('hidden', !state.can_rematch);
        }
        setText(el.rematchNote, state.can_rematch
            ? 'Yeni oyunda puanlar sıfırlanır, aynı masada devam edersiniz.'
            : 'Yeni oyunu oda sahibi başlatabilir.');
    }

    /* ------------------------------------------------------------------
     * Clocks
     * ------------------------------------------------------------------ */

    function startPhaseClock(deadlineIso, element) {
        stopPhaseClock();
        if (!deadlineIso || !element) return;
        var deadline = new Date(deadlineIso).getTime();
        if (!isFinite(deadline)) return;

        function tick() {
            var remaining = (deadline - (Date.now() + serverOffset)) / 1000;
            element.textContent = formatClock(remaining);
            element.classList.toggle('is-low', remaining <= 10);
            if (remaining <= 0 && timeUpRequested !== deadlineIso) {
                timeUpRequested = deadlineIso;
                window.setTimeout(requestState, 1200);
            }
        }

        tick();
        phaseClockTimer = window.setInterval(tick, 250);
    }

    function stopPhaseClock() {
        if (phaseClockTimer) {
            window.clearInterval(phaseClockTimer);
            phaseClockTimer = null;
        }
    }

    function startRevealClock(deadlineIso, matchOver) {
        stopRevealClock();
        if (!deadlineIso || !el.revealCountdown) return;
        var deadline = new Date(deadlineIso).getTime();
        if (!isFinite(deadline)) return;

        function tick() {
            var remaining = Math.max(0, Math.ceil((deadline - (Date.now() + serverOffset)) / 1000));
            if (remaining <= 0) {
                setText(el.revealCountdown, 'Hazırlanıyor…');
                if (revealAdvanceRequested !== deadlineIso) {
                    revealAdvanceRequested = deadlineIso;
                    window.setTimeout(requestState, 1200);
                }
                return;
            }
            setText(el.revealCountdown, (matchOver ? 'Final tablosu ' : 'Yeni soru ') + remaining + ' sn içinde');
        }

        tick();
        revealTimer = window.setInterval(tick, 500);
    }

    function stopRevealClock() {
        if (revealTimer) {
            window.clearInterval(revealTimer);
            revealTimer = null;
        }
    }

    /* ------------------------------------------------------------------
     * Gate / shared actions
     * ------------------------------------------------------------------ */

    function showGate(message) {
        authed = false;
        if (el.gateName) el.gateName.value = storedName();
        showSection('turta-gate');
        showError(el.gateError, message || '');
        if (el.gateName) {
            window.setTimeout(function () { el.gateName.focus(); }, 40);
        }
    }

    function authenticateOrConnect() {
        if (!getToken()) return;
        if (socket && socket.readyState === WebSocket.OPEN) {
            authed = false;
            send({ type: 'authenticate', session_token: getToken() });
            return;
        }
        connect();
    }

    async function joinRoom() {
        var name = (el.gateName.value || '').trim().slice(0, 30);
        if (!name) {
            showError(el.gateError, 'Görünen adını gir.');
            el.gateName.focus();
            return;
        }
        rememberName(name);
        showError(el.gateError, '');
        setBusy(el.gateJoin, true, 'KATILINIYOR...');

        try {
            var response = await fetch('/turta/api/rooms/join/', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    name: name,
                    room_code: roomCode,
                    session_token: getToken(),
                }),
            });
            var data = await response.json().catch(function () { return {}; });
            if (!response.ok || !data.success) {
                throw new Error(data.error || 'Odaya katılınamadı.');
            }
            rememberToken(data.session_token);
            setBusy(el.gateJoin, false);
            showSection('turta-loading');
            setText(el.loadingTitle, 'Masaya oturuluyor');
            setText(el.loadingText, 'Bağlantı kuruluyor…');
            authenticateOrConnect();
        } catch (error) {
            setBusy(el.gateJoin, false);
            showError(el.gateError, error.message);
        }
    }

    function copyText(text) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            return navigator.clipboard.writeText(text);
        }
        return Promise.reject(new Error('clipboard unavailable'));
    }

    function inviteUrl() {
        return window.location.origin + '/turta/?oda=' + encodeURIComponent(roomCode);
    }

    if (el.gateJoin) {
        el.gateJoin.addEventListener('click', joinRoom);
    }
    if (el.gateName) {
        el.gateName.addEventListener('keydown', function (event) {
            if (event.key === 'Enter') {
                event.preventDefault();
                joinRoom();
            }
        });
    }

    if (el.copyCode) {
        el.copyCode.addEventListener('click', function () {
            copyText(roomCode).then(function () {
                toast('Oda kodu kopyalandı.');
            }).catch(function () {
                toast('Oda kodu: ' + roomCode);
            });
        });
    }

    if (el.shareBtn) {
        el.shareBtn.addEventListener('click', async function () {
            var url = inviteUrl();
            if (navigator.share) {
                try {
                    await navigator.share({
                        title: 'Turta',
                        text: 'Turta masama katıl! Oda kodu: ' + roomCode,
                        url: url,
                    });
                    return;
                } catch (error) {
                    return;
                }
            }
            copyText(url).then(function () {
                toast('Davet bağlantısı kopyalandı.');
            }).catch(function () {
                toast('Oda kodu: ' + roomCode);
            });
        });
    }

    if (el.startBtn) {
        el.startBtn.addEventListener('click', function () {
            showError(el.lobbyError, '');
            if (!send({ type: 'start_game' })) {
                toast('Bağlantı yok; birazdan tekrar dene.');
            }
        });
    }

    if (el.rematchBtn) {
        el.rematchBtn.addEventListener('click', function () {
            setBusy(el.rematchBtn, true, 'YENİ OYUN HAZIRLANIYOR...');
            if (!send({ type: 'rematch' })) {
                setBusy(el.rematchBtn, false);
                toast('Bağlantı yok; birazdan tekrar dene.');
            }
        });
    }

    if (el.bluffInput) {
        el.bluffInput.addEventListener('input', function () {
            writingDirty = true;
            updateCounter();
            updateBluffButton();
            if (el.bluffError && el.bluffError.textContent) showError(el.bluffError, '');
        });
    }

    if (el.submitBluffBtn) {
        el.submitBluffBtn.addEventListener('click', submitBluff);
    }

    if (el.jokerBtn) {
        el.jokerBtn.addEventListener('click', useJoker);
    }

    if (el.submitPickBtn) {
        el.submitPickBtn.addEventListener('click', submitPick);
    }

    [el.category, el.rounds, el.duration, el.pick].forEach(function (select) {
        if (select) select.addEventListener('change', sendSettings);
    });

    // Nudge the server so a refresh or a tab regaining focus gets fresh state.
    document.addEventListener('visibilitychange', function () {
        if (!document.hidden && getToken()) requestState();
    });

    /* ------------------------------------------------------------------
     * Boot
     * ------------------------------------------------------------------ */

    (function boot() {
        if (!roomCode || !roomExists) {
            showSection('turta-missing');
            return;
        }
        if (getToken()) {
            showSection('turta-loading');
            setText(el.loadingTitle, 'Masaya oturuluyor');
            setText(el.loadingText, 'Bağlantı kuruluyor…');
            connect();
            startPolling();
        } else {
            showGate('');
        }
    })();
})();
