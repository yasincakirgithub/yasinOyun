/* Tetris ana sayfası — seviye, seçenekler ve kişisel rekor önizlemesi */
(function () {
    'use strict';

    var SETTINGS_KEY = 'tetris.settings';
    var BEST_KEY = 'tetris.best';
    var DEFAULTS = { level: 1, ghost: 1, sound: 1 };
    var MIN_LEVEL = 1;
    var MAX_LEVEL = 10;
    var warned = false;

    function warnOnce(error) {
        if (warned) return;
        warned = true;
        if (window.console && typeof window.console.warn === 'function') {
            window.console.warn('[tetris]', error);
        }
    }

    function each(list, fn) {
        Array.prototype.forEach.call(list || [], fn);
    }

    function readJSON(key) {
        try {
            var raw = window.localStorage.getItem(key);
            if (!raw) return null;
            var value = JSON.parse(raw);
            return value && typeof value === 'object' ? value : null;
        } catch (error) {
            warnOnce(error);
            return null;
        }
    }

    function writeJSON(key, value) {
        try {
            window.localStorage.setItem(key, JSON.stringify(value));
        } catch (error) {
            warnOnce(error);
        }
    }

    function toLevel(value) {
        var level = parseInt(value, 10);
        if (isNaN(level) || level < MIN_LEVEL || level > MAX_LEVEL) return DEFAULTS.level;
        return level;
    }

    function toFlag(value) {
        return (value === 0 || value === '0' || value === false || value === 'false') ? 0 : 1;
    }

    function normalizeSettings(raw) {
        var source = raw || {};
        return {
            level: toLevel(source.level),
            ghost: toFlag(source.ghost),
            sound: toFlag(source.sound)
        };
    }

    var startBtn = document.getElementById('start-btn');
    var bestEl = document.getElementById('home-best');
    var bestMetaEl = document.getElementById('home-best-meta');
    var levelValueEl = document.getElementById('home-level-value');
    var levelChips = document.querySelectorAll('[data-level]');
    var ghostChips = document.querySelectorAll('[data-ghost]');
    var soundChips = document.querySelectorAll('[data-sound]');

    var settings = normalizeSettings(readJSON(SETTINGS_KEY));

    function setPressed(chip, pressed) {
        if (!chip) return;
        chip.classList.toggle('selected', pressed);
        chip.setAttribute('aria-pressed', pressed ? 'true' : 'false');
    }

    function renderChips(chips, attribute, activeValue) {
        each(chips, function (chip) {
            var value = parseInt(chip.getAttribute(attribute), 10);
            setPressed(chip, value === activeValue);
        });
    }

    function updateStartHref() {
        if (!startBtn) return;
        var href = startBtn.getAttribute('href') || '';
        var base = href.split('?')[0].split('#')[0];
        startBtn.setAttribute(
            'href',
            base + '?level=' + settings.level + '&ghost=' + settings.ghost + '&sound=' + settings.sound
        );
    }

    function renderSettings() {
        renderChips(levelChips, 'data-level', settings.level);
        renderChips(ghostChips, 'data-ghost', settings.ghost);
        renderChips(soundChips, 'data-sound', settings.sound);
        if (levelValueEl) levelValueEl.textContent = 'Seviye ' + settings.level;
        updateStartHref();
    }

    function formatNumber(value) {
        try {
            return Number(value).toLocaleString('tr-TR');
        } catch (error) {
            return String(value);
        }
    }

    function formatDate(value) {
        if (!value) return '';
        try {
            var date = new Date(value);
            if (isNaN(date.getTime())) return '';
            return date.toLocaleDateString('tr-TR', { day: 'numeric', month: 'long', year: 'numeric' });
        } catch (error) {
            return '';
        }
    }

    function renderBest() {
        var best = readJSON(BEST_KEY);
        var score = 0;
        var hasScore = false;

        if (best) {
            var parsedScore = Number(best.score);
            if (isFinite(parsedScore) && parsedScore >= 0) {
                score = Math.floor(parsedScore);
                hasScore = true;
            }
        }

        if (bestEl) bestEl.textContent = formatNumber(score);

        var parts = [];
        if (best) {
            var level = Number(best.level);
            var lines = Number(best.lines);
            if (isFinite(level) && level >= MIN_LEVEL) parts.push('Seviye ' + Math.floor(level));
            if (isFinite(lines) && lines >= 0) parts.push(formatNumber(Math.floor(lines)) + ' satır');
            var dateText = formatDate(best.date);
            if (dateText) parts.push(dateText);
        }

        var meta = 'Henüz rekor yok';
        if (parts.length) meta = parts.join(' · ');
        else if (hasScore && score > 0) meta = 'Rekor kaydedildi';

        if (bestMetaEl) bestMetaEl.textContent = meta;
    }

    function bindChips(chips, attribute, key) {
        each(chips, function (chip) {
            chip.addEventListener('click', function () {
                var value = parseInt(chip.getAttribute(attribute), 10);
                if (isNaN(value)) return;
                settings[key] = key === 'level' ? toLevel(value) : toFlag(value);
                writeJSON(SETTINGS_KEY, settings);
                renderSettings();
            });
        });
    }

    bindChips(levelChips, 'data-level', 'level');
    bindChips(ghostChips, 'data-ghost', 'ghost');
    bindChips(soundChips, 'data-sound', 'sound');

    window.addEventListener('storage', function (event) {
        if (!event.key || event.key === SETTINGS_KEY) {
            settings = normalizeSettings(readJSON(SETTINGS_KEY));
            renderSettings();
        }
        if (!event.key || event.key === BEST_KEY) {
            renderBest();
        }
    });

    renderSettings();
    renderBest();
})();
