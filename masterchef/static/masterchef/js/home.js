(function () {
    'use strict';

    var nameInput = document.getElementById('player-name');
    var roomInput = document.getElementById('room-code-input');
    var durationSelect = document.getElementById('duration-select');
    var totalRoundsSelect = document.getElementById('total-rounds-select');
    var cuisineSelect = document.getElementById('cuisine-select');
    var createBtn = document.getElementById('create-btn');
    var joinBtn = document.getElementById('join-btn');
    var errorBox = document.getElementById('home-error');

    var NAME_KEY = 'masterchef:name';
    var TOKEN_PREFIX = 'masterchef:session:';
    var SEAT_NAME_PREFIX = 'masterchef:seatname:';

    if (nameInput) nameInput.value = localStorage.getItem(NAME_KEY) || '';
    if (roomInput) {
        roomInput.value = (roomInput.value || '').toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 6);
    }

    function showError(message) {
        if (!errorBox) return;
        errorBox.textContent = message || '';
        errorBox.hidden = !message;
    }

    function displayName() {
        var value = (nameInput.value || '').trim().slice(0, 30);
        if (!value) {
            showError('Odaya katılmak için bir görünen ad gir.');
            nameInput.focus();
            return '';
        }
        localStorage.setItem(NAME_KEY, value);
        return value;
    }

    function setBusy(button, busy, text) {
        button.disabled = busy;
        if (!button.dataset.label) button.dataset.label = button.textContent;
        button.textContent = busy ? text : button.dataset.label;
    }

    function storedSeat(roomCode) {
        return {
            token: sessionStorage.getItem(TOKEN_PREFIX + roomCode) ||
                localStorage.getItem(TOKEN_PREFIX + roomCode) || '',
            name: sessionStorage.getItem(SEAT_NAME_PREFIX + roomCode) ||
                localStorage.getItem(SEAT_NAME_PREFIX + roomCode) || '',
        };
    }

    function remember(roomCode, token, name) {
        if (token) {
            sessionStorage.setItem(TOKEN_PREFIX + roomCode, token);
            localStorage.setItem(TOKEN_PREFIX + roomCode, token);
        }
        if (name) {
            sessionStorage.setItem(SEAT_NAME_PREFIX + roomCode, name);
            localStorage.setItem(SEAT_NAME_PREFIX + roomCode, name);
        }
    }


    async function post(url, payload) {
        var response = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload || {}),
        });
        var data = await response.json().catch(function () { return {}; });
        if (!response.ok || !data.success) {
            var error = new Error(data.error || 'İstek tamamlanamadı.');
            error.code = data.code || '';
            error.status = response.status;
            throw error;
        }
        return data;
    }

    function goToRoom(roomCode) {
        window.location.href = '/masterchef/room/' + encodeURIComponent(roomCode) + '/';
    }

    createBtn.addEventListener('click', async function () {
        showError('');
        var name = displayName();
        if (!name) return;
        var duration = durationSelect ? parseInt(durationSelect.value, 10) : 90;
        var totalRounds = totalRoundsSelect ? parseInt(totalRoundsSelect.value, 10) : 3;
        var cuisine = cuisineSelect ? cuisineSelect.value : 'world';
        setBusy(createBtn, true, 'MUTFAK AÇILIYOR...');
        try {
            var room = await post('/masterchef/api/rooms/', {
                name: name,
                duration: duration,
                total_rounds: totalRounds,
                cuisine: cuisine,
            });
            remember(room.room_code, room.session_token, name);
            goToRoom(room.room_code);
        } catch (error) {
            showError(error.message);
            setBusy(createBtn, false);
        }
    });

    joinBtn.addEventListener('click', async function () {
        showError('');
        var name = displayName();
        if (!name) return;
        var roomCode = (roomInput.value || '').toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 6);
        if (roomCode.length !== 6) {
            showError('Oda kodu 6 karakter olmalı.');
            roomInput.focus();
            return;
        }

        var seat = storedSeat(roomCode);
        var resumeToken = seat.token && seat.name === name ? seat.token : '';
        setBusy(joinBtn, true, 'KATILINIYOR...');

        try {
            var joined = await post('/masterchef/api/rooms/join/', {
                room_code: roomCode,
                name: name,
                session_token: resumeToken,
            });
            remember(roomCode, joined.session_token, name);
            goToRoom(roomCode);
        } catch (error) {
            showError(error.message);
            setBusy(joinBtn, false);
        }
    });

    roomInput.addEventListener('input', function () {
        roomInput.value = roomInput.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 6);
    });

    roomInput.addEventListener('keydown', function (event) {
        if (event.key === 'Enter') joinBtn.click();
    });
})();
