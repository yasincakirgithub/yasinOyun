(function () {
    'use strict';

    var nameInput = document.getElementById('player-name');
    var roomInput = document.getElementById('room-code-input');
    var categorySelect = document.getElementById('category-select');
    var roundsSelect = document.getElementById('total-rounds-select');
    var durationSelect = document.getElementById('duration-select');
    var pickSelect = document.getElementById('pick-select');
    var createBtn = document.getElementById('create-btn');
    var joinBtn = document.getElementById('join-btn');
    var errorBox = document.getElementById('home-error');

    var NAME_KEY = 'turta:name';
    var TOKEN_PREFIX = 'turta:session:';
    var SEAT_NAME_PREFIX = 'turta:seatname:';

    if (nameInput) nameInput.value = localStorage.getItem(NAME_KEY) || '';
    if (roomInput) {
        roomInput.value = (roomInput.value || '').toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 6);
    }

    // Arriving from a shared invite link: highlight the join card and put the
    // cursor straight into the name field.
    if (roomInput && (roomInput.value || '').length === 6) {
        var joinCard = roomInput.closest('.turta-join-card');
        if (joinCard) joinCard.classList.add('is-invited');
        if (nameInput) nameInput.focus();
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
        if (!button) return;
        button.disabled = busy;
        if (!button.dataset.label) button.dataset.label = button.textContent;
        button.textContent = busy ? text : button.dataset.label;
    }

    function storedSeat(roomCode) {
        return {
            token: sessionStorage.getItem(TOKEN_PREFIX + roomCode) ||
                localStorage.getItem(TOKEN_PREFIX + roomCode) || '',
            name: sessionStorage.getItem(SEAT_NAME_PREFIX + roomCode) ||
                localStorage.getItem(SEAT_NAME_PREFIX + roomCode) || ''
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
        window.location.href = '/turta/room/' + encodeURIComponent(roomCode) + '/';
    }

    if (createBtn) {
        createBtn.addEventListener('click', async function () {
            showError('');
            var name = displayName();
            if (!name) return;
            setBusy(createBtn, true, 'ODA KURULUYOR...');
            try {
                var room = await post('/turta/api/rooms/', {
                    name: name,
                    category: categorySelect ? categorySelect.value : 'karisik',
                    total_rounds: roundsSelect ? parseInt(roundsSelect.value, 10) : 3,
                    duration: durationSelect ? parseInt(durationSelect.value, 10) : 90,
                    pick_seconds: pickSelect ? parseInt(pickSelect.value, 10) : 45,
                });
                remember(room.room_code, room.session_token, name);
                goToRoom(room.room_code);
            } catch (error) {
                showError(error.message);
                setBusy(createBtn, false);
            }
        });
    }

    if (joinBtn) {
        joinBtn.addEventListener('click', async function () {
            showError('');
            var roomCode = (roomInput.value || '').toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 6);
            if (roomCode.length !== 6) {
                showError('Oda kodu 6 karakter olmalı.');
                roomInput.focus();
                return;
            }
            var seat = storedSeat(roomCode);
            var name = seat.token && seat.name ? seat.name : displayName();
            if (!name) return;

            setBusy(joinBtn, true, 'KATILINIYOR...');
            try {
                var room = await post('/turta/api/rooms/join/', {
                    name: name,
                    room_code: roomCode,
                    session_token: seat.token || '',
                });
                remember(room.room_code, room.session_token, name);
                goToRoom(room.room_code);
            } catch (error) {
                showError(error.message);
                setBusy(joinBtn, false);
            }
        });
    }

    if (roomInput) {
        roomInput.addEventListener('input', function () {
            roomInput.value = (roomInput.value || '').toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 6);
        });
        roomInput.addEventListener('keydown', function (event) {
            if (event.key === 'Enter') {
                event.preventDefault();
                joinBtn.click();
            }
        });
    }

    if (nameInput) {
        nameInput.addEventListener('keydown', function (event) {
            if (event.key === 'Enter') {
                event.preventDefault();
                if ((roomInput.value || '').trim()) {
                    joinBtn.click();
                } else {
                    createBtn.click();
                }
            }
        });
    }
})();
