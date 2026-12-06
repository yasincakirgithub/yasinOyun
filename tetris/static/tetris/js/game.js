/* Tetris — tek dosyalık oyun motoru (vanilla JS, harici bağımlılık yok). */
(function () {
  'use strict';

  // ---------------------------------------------------------------------------
  // Sabitler
  // ---------------------------------------------------------------------------
  var COLS = 10;
  var ROWS = 20;
  var BLOCK = 30;
  var BOARD_W = COLS * BLOCK;   // 300
  var BOARD_H = ROWS * BLOCK;   // 600
  var PREVIEW_W = 120;
  var PREVIEW_H = 120;
  var NEXT_H = 360;
  var PREVIEW_BLOCK = 24;

  var LOCK_DELAY = 500;
  var MAX_LOCK_RESETS = 15;
  var DAS = 150;                // ilk tekrar gecikmesi
  var ARR = 40;                 // sonraki tekrarlar
  var SOFT_DROP_MS = 45;
  var CLEAR_MS = 150;
  var TOUCH_DELAY = 140;
  var TOUCH_REPEAT = 45;

  var MAX_LEVEL = 20;
  var START_LEVEL_MAX = 10;
  var BEST_KEY = 'tetris.best';
  var SETTINGS_KEY = 'tetris.settings';

  var TYPES = ['I', 'O', 'T', 'S', 'Z', 'J', 'L'];
  var COLORS = {
    I: '#22d3ee',
    O: '#facc15',
    T: '#a855f7',
    S: '#22c55e',
    Z: '#ef4444',
    J: '#3b82f6',
    L: '#f97316'
  };

  // Klasik düşme süreleri (ms), seviye 1..20
  var FALL_MS = [
    800, 717, 633, 550, 467, 383, 300, 217, 133, 100,
    83, 83, 83, 67, 67, 50, 50, 50, 33, 33
  ];
  var LINE_SCORE = [0, 100, 300, 500, 800];
  var SPAWN_X = { I: 3, O: 4, T: 3, S: 3, Z: 3, J: 3, L: 3 };

  // SRS duvar tepme tabloları. Değerler (x, y); y yukarı pozitiftir.
  var KICKS_JLSTZ = {
    '0>1': [[0, 0], [-1, 0], [-1, 1], [0, -2], [-1, -2]],
    '1>0': [[0, 0], [1, 0], [1, -1], [0, 2], [1, 2]],
    '1>2': [[0, 0], [1, 0], [1, -1], [0, 2], [1, 2]],
    '2>1': [[0, 0], [-1, 0], [-1, 1], [0, -2], [-1, -2]],
    '2>3': [[0, 0], [1, 0], [1, 1], [0, -2], [1, -2]],
    '3>2': [[0, 0], [-1, 0], [-1, -1], [0, 2], [-1, 2]],
    '3>0': [[0, 0], [-1, 0], [-1, -1], [0, 2], [-1, 2]],
    '0>3': [[0, 0], [1, 0], [1, 1], [0, -2], [1, -2]]
  };
  var KICKS_I = {
    '0>1': [[0, 0], [-2, 0], [1, 0], [-2, -1], [1, 2]],
    '1>0': [[0, 0], [2, 0], [-1, 0], [2, 1], [-1, -2]],
    '1>2': [[0, 0], [-1, 0], [2, 0], [-1, 2], [2, -1]],
    '2>1': [[0, 0], [1, 0], [-2, 0], [1, -2], [-2, 1]],
    '2>3': [[0, 0], [2, 0], [-1, 0], [2, 1], [-1, -2]],
    '3>2': [[0, 0], [-2, 0], [1, 0], [-2, -1], [1, 2]],
    '3>0': [[0, 0], [1, 0], [-2, 0], [1, -2], [-2, 1]],
    '0>3': [[0, 0], [-1, 0], [2, 0], [-1, 2], [2, -1]]
  };

  // ---------------------------------------------------------------------------
  // Şekiller: 4 rotasyon, SRS hücre koordinatlarıyla üretilir.
  // ---------------------------------------------------------------------------
  function rotateCW(cells, size) {
    return cells.map(function (c) { return [size - 1 - c[1], c[0]]; });
  }

  function buildShapes() {
    var base = {
      I: { size: 4, cells: [[0, 1], [1, 1], [2, 1], [3, 1]] },
      O: { size: 2, cells: [[0, 0], [1, 0], [0, 1], [1, 1]] },
      T: { size: 3, cells: [[1, 0], [0, 1], [1, 1], [2, 1]] },
      S: { size: 3, cells: [[1, 0], [2, 0], [0, 1], [1, 1]] },
      Z: { size: 3, cells: [[0, 0], [1, 0], [1, 1], [2, 1]] },
      J: { size: 3, cells: [[0, 0], [0, 1], [1, 1], [2, 1]] },
      L: { size: 3, cells: [[2, 0], [0, 1], [1, 1], [2, 1]] }
    };
    var out = {};
    TYPES.forEach(function (type) {
      var def = base[type];
      var states = [def.cells];
      for (var i = 1; i < 4; i++) states.push(rotateCW(states[i - 1], def.size));
      out[type] = { size: def.size, states: states };
    });
    return out;
  }

  var SHAPES = buildShapes();

  // ---------------------------------------------------------------------------
  // DOM referansları
  // ---------------------------------------------------------------------------
  function $(id) { return document.getElementById(id); }

  var boardCanvas = $('board-canvas');
  var holdCanvas = $('hold-canvas');
  var nextCanvas = $('next-canvas');

  var scoreEl = $('score-value');
  var bestEl = $('best-value');
  var topBestEl = $('top-best');
  var levelEl = $('level-value');
  var linesEl = $('lines-value');
  var comboEl = $('combo-value');
  var timeEl = $('time-value');
  var levelFillEl = $('level-fill');
  var levelHintEl = $('level-hint');

  var overlayEl = $('board-overlay');
  var overlayKickerEl = $('overlay-kicker');
  var overlayTitleEl = $('overlay-title');
  var overlayTextEl = $('overlay-text');
  var overlayBtnEl = $('overlay-btn');
  var overlaySecondaryEl = $('overlay-secondary');

  var statusEl = $('board-status');
  var pauseBtn = $('pause-btn');
  var restartBtn = $('restart-btn');
  var helpBtn = $('help-btn');
  var keysPanel = $('keys-panel');
  var touchControls = $('touch-controls');

  var boardCtx = null;
  var holdCtx = null;
  var nextCtx = null;

  // ---------------------------------------------------------------------------
  // Yardımcılar
  // ---------------------------------------------------------------------------
  function clamp(value, min, max) {
    return Math.min(max, Math.max(min, value));
  }

  function toLevel(value, fallback) {
    var n = parseInt(value, 10);
    return isFinite(n) ? clamp(n, 1, START_LEVEL_MAX) : fallback;
  }

  function parseFlag(value, fallback) {
    if (value === null || value === undefined || value === '') return fallback;
    var s = String(value).toLowerCase();
    if (s === '1' || s === 'true' || s === 'on' || s === 'yes') return true;
    if (s === '0' || s === 'false' || s === 'off' || s === 'no') return false;
    return fallback;
  }

  function formatNumber(n) {
    try { return Number(n).toLocaleString('tr-TR'); } catch (e) { return String(n); }
  }

  function formatTime(ms) {
    var total = Math.max(0, Math.floor(ms / 1000));
    var s = total % 60;
    var m = Math.floor(total / 60) % 60;
    var h = Math.floor(total / 3600);
    function pad(n) { return n < 10 ? '0' + n : String(n); }
    return h > 0 ? pad(h) + ':' + pad(m) + ':' + pad(s) : pad(m) + ':' + pad(s);
  }

  function storageGet(key) {
    try { return window.localStorage.getItem(key); } catch (e) { return null; }
  }

  function storageSet(key, value) {
    try { window.localStorage.setItem(key, value); } catch (e) { /* yoksay */ }
  }

  function loadBest() {
    var raw = storageGet(BEST_KEY);
    if (raw) {
      try {
        var parsed = JSON.parse(raw);
        if (parsed && isFinite(parsed.score)) {
          return {
            score: Math.max(0, parseInt(parsed.score, 10) || 0),
            lines: Math.max(0, parseInt(parsed.lines, 10) || 0),
            level: clamp(parseInt(parsed.level, 10) || 1, 1, MAX_LEVEL),
            date: typeof parsed.date === 'string' ? parsed.date : null
          };
        }
      } catch (e) { /* bozuk kayıt */ }
    }
    return { score: 0, lines: 0, level: 1, date: null };
  }

  // ---------------------------------------------------------------------------
  // Ayarlar: URL > localStorage > body data-* > varsayılan
  // ---------------------------------------------------------------------------
  var params = new URLSearchParams(window.location.search);
  var savedSettings = {};
  try {
    savedSettings = JSON.parse(storageGet(SETTINGS_KEY) || '{}') || {};
  } catch (e) { savedSettings = {}; }

  var body = document.body;
  var startLevel = params.has('level')
    ? toLevel(params.get('level'), 1)
    : toLevel(savedSettings.level, toLevel(body.getAttribute('data-start-level'), 1));

  var ghostOn = params.has('ghost')
    ? parseFlag(params.get('ghost'), true)
    : parseFlag(savedSettings.ghost, parseFlag(body.getAttribute('data-ghost'), true));

  var soundOn = params.has('sound')
    ? parseFlag(params.get('sound'), true)
    : parseFlag(savedSettings.sound, parseFlag(body.getAttribute('data-sound'), true));

  var settings = { level: startLevel, ghost: ghostOn, sound: soundOn };

  function saveSettings() {
    settings.level = startLevel;
    settings.ghost = ghostOn;
    settings.sound = soundOn;
    storageSet(SETTINGS_KEY, JSON.stringify(settings));
  }
  saveSettings();

  // ---------------------------------------------------------------------------
  // Oyun durumu
  // ---------------------------------------------------------------------------
  function emptyRow() {
    var row = new Array(COLS);
    for (var i = 0; i < COLS; i++) row[i] = null;
    return row;
  }

  function createBoard() {
    var b = [];
    for (var r = 0; r < ROWS; r++) b.push(emptyRow());
    return b;
  }

  var state = {
    phase: 'ready',            // ready | playing | paused | over
    board: createBoard(),
    active: null,
    queue: [],
    bag: [],
    holdType: null,
    canHold: true,
    score: 0,
    lines: 0,
    level: startLevel,
    startLevel: startLevel,
    combo: 0,
    backToBack: false,
    elapsed: 0,
    gravityTimer: 0,
    softTimer: 0,
    lockTimer: 0,
    lockResets: 0,
    clearing: null,            // { rows, timer }
    recordBroken: false,
    best: loadBest(),
    heldDir: 0,
    dasTimer: 0,
    arrReached: false,
    softDropHeld: false
  };

  var touchRepeatMap = new Map();
  var rafId = null;
  var lastFrame = 0;
  var lastTimeText = '';
  var lastMoveSoundAt = 0;
  var audioCtx = null;

  // ---------------------------------------------------------------------------
  // Ses: WebAudio ile sentez (dosya yok)
  // ---------------------------------------------------------------------------
  function ensureAudio() {
    if (!audioCtx) {
      var AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      try { audioCtx = new AC(); } catch (e) { audioCtx = null; }
    }
    if (audioCtx && audioCtx.state === 'suspended') {
      try { audioCtx.resume(); } catch (e) { /* yoksay */ }
    }
    return audioCtx;
  }

  function tone(freq, duration, type, volume, delay, slideTo) {
    if (!soundOn) return;
    var ctx = ensureAudio();
    if (!ctx) return;
    var t0 = ctx.currentTime + (delay || 0);
    var dur = duration || 0.05;
    var osc = ctx.createOscillator();
    var gain = ctx.createGain();
    osc.type = type || 'square';
    osc.frequency.setValueAtTime(freq, t0);
    if (slideTo) osc.frequency.exponentialRampToValueAtTime(slideTo, t0 + dur);
    gain.gain.setValueAtTime(0.0001, t0);
    gain.gain.exponentialRampToValueAtTime(volume || 0.035, t0 + 0.008);
    gain.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(t0);
    osc.stop(t0 + dur + 0.02);
  }

  function soundMove() {
    var now = performance.now();
    if (now - lastMoveSoundAt < 35) return;
    lastMoveSoundAt = now;
    tone(180, 0.025, 'square', 0.022);
  }
  function soundRotate() { tone(420, 0.045, 'triangle', 0.028, 0, 540); }
  function soundLock() { tone(120, 0.06, 'sawtooth', 0.028, 0, 90); }
  function soundHold() { tone(600, 0.055, 'sine', 0.026, 0, 760); }
  function soundClear(count) {
    var notes = count >= 4 ? [523, 659, 784, 1047] : [494, 622, 784];
    for (var i = 0; i < notes.length; i++) {
      tone(notes[i], 0.09, 'triangle', 0.032, i * 0.055);
    }
  }
  function soundLevel() {
    tone(523, 0.1, 'triangle', 0.033, 0);
    tone(784, 0.14, 'triangle', 0.033, 0.1);
    tone(1047, 0.18, 'triangle', 0.033, 0.2);
  }
  function soundGameOver() {
    var notes = [440, 349, 262, 196];
    for (var i = 0; i < notes.length; i++) {
      tone(notes[i], 0.2, 'sine', 0.034, i * 0.13);
    }
  }
  function soundStart() {
    tone(392, 0.08, 'triangle', 0.03, 0);
    tone(587, 0.12, 'triangle', 0.03, 0.08);
  }

  function announce(text) {
    if (statusEl) statusEl.textContent = text;
  }

  // ---------------------------------------------------------------------------
  // Canvas kurulumu: mantıksal koordinatlar sabit, arka tampon DPR ile keskin.
  // ---------------------------------------------------------------------------
  function configureCanvas(el, logicalW, logicalH) {
    if (!el) return null;
    var rect = el.getBoundingClientRect();
    var cssW = rect.width > 0 ? rect.width : logicalW;
    var cssH = rect.height > 0 ? rect.height : logicalH;
    var dpr = Math.max(1, Math.min(window.devicePixelRatio || 1, 3));
    var bw = Math.max(1, Math.round(cssW * dpr));
    var bh = Math.max(1, Math.round(cssH * dpr));
    if (el.width !== bw || el.height !== bh) {
      el.width = bw;
      el.height = bh;
    }
    var ctx = el.getContext('2d');
    if (!ctx) return null;
    ctx.setTransform(bw / logicalW, 0, 0, bh / logicalH, 0, 0);
    return ctx;
  }

  function configureAll() {
    boardCtx = configureCanvas(boardCanvas, BOARD_W, BOARD_H);
    holdCtx = configureCanvas(holdCanvas, PREVIEW_W, PREVIEW_H);
    nextCtx = configureCanvas(nextCanvas, PREVIEW_W, NEXT_H);
    render();
  }

  // ---------------------------------------------------------------------------
  // Torba / kuyruk
  // ---------------------------------------------------------------------------
  function shuffle(list) {
    for (var i = list.length - 1; i > 0; i--) {
      var j = Math.floor(Math.random() * (i + 1));
      var tmp = list[i];
      list[i] = list[j];
      list[j] = tmp;
    }
    return list;
  }

  function refillQueue() {
    while (state.queue.length < 6) {
      if (!state.bag || state.bag.length === 0) {
        state.bag = shuffle(TYPES.slice());
      }
      state.queue.push(state.bag.pop());
    }
  }

  // ---------------------------------------------------------------------------
  // Parça yerleşimi / çarpışma
  // ---------------------------------------------------------------------------
  function cellsOf(piece) {
    return SHAPES[piece.type].states[piece.rot];
  }

  function collidesCells(cells, x, y) {
    for (var i = 0; i < cells.length; i++) {
      var cx = x + cells[i][0];
      var cy = y + cells[i][1];
      if (cx < 0 || cx >= COLS || cy >= ROWS) return true;
      if (cy >= 0 && state.board[cy][cx]) return true;
    }
    return false;
  }

  function collidesActive(x, y) {
    return collidesCells(cellsOf(state.active), x, y);
  }

  function canMove(dx, dy) {
    if (!state.active) return false;
    return !collidesActive(state.active.x + dx, state.active.y + dy);
  }

  function canAct() {
    return state.phase === 'playing' && !!state.active && !state.clearing;
  }

  function isGrounded() {
    return !!state.active && !canMove(0, 1);
  }

  function resetLockDelay() {
    if (state.lockResets < MAX_LOCK_RESETS) {
      state.lockTimer = 0;
      state.lockResets++;
    }
  }

  // ---------------------------------------------------------------------------
  // Skor / seviye / HUD
  // ---------------------------------------------------------------------------
  function commitRecord() {
    if (state.score > state.best.score) {
      state.best = {
        score: state.score,
        lines: state.lines,
        level: state.level,
        date: new Date().toISOString()
      };
      storageSet(BEST_KEY, JSON.stringify(state.best));
      return true;
    }
    return false;
  }

  function addScore(points) {
    if (!points) return;
    state.score += points;
    if (!state.recordBroken && state.score > state.best.score) {
      state.recordBroken = true;
      announce('Yeni rekor! ' + formatNumber(state.score) + ' puan');
    }
    refreshHud();
  }

  function refreshHud() {
    var bestShown = Math.max(state.best.score, state.score);
    if (scoreEl) scoreEl.textContent = formatNumber(state.score);
    if (bestEl) bestEl.textContent = formatNumber(bestShown);
    if (topBestEl) topBestEl.textContent = formatNumber(bestShown);
    if (levelEl) levelEl.textContent = String(state.level);
    if (linesEl) linesEl.textContent = String(state.lines);
    if (comboEl) comboEl.textContent = String(state.combo);

    var inLevel = state.lines % 10;
    if (levelHintEl) levelHintEl.textContent = inLevel + ' / 10 satır';
    if (levelFillEl) {
      var pct = state.level >= MAX_LEVEL ? 100 : inLevel * 10;
      levelFillEl.style.width = pct + '%';
    }
  }

  function updateTimeDisplay(force) {
    var text = formatTime(state.elapsed);
    if (force || text !== lastTimeText) {
      lastTimeText = text;
      if (timeEl) timeEl.textContent = text;
    }
  }

  // ---------------------------------------------------------------------------
  // Spawn
  // ---------------------------------------------------------------------------
  function spawnPiece(type, safe) {
    var piece = { type: type, rot: 0, x: SPAWN_X[type], y: 0 };
    var offsets = safe ? [0, -1, -2] : [0];
    var placed = false;

    for (var i = 0; i < offsets.length; i++) {
      piece.y = offsets[i];
      if (!collidesCells(cellsOf(piece), piece.x, piece.y)) {
        placed = true;
        break;
      }
    }

    if (!placed) {
      state.active = null;
      endGame();
      return false;
    }

    state.active = piece;
    state.gravityTimer = 0;
    state.softTimer = 0;
    state.lockTimer = 0;
    state.lockResets = 0;
    return true;
  }

  function spawnNext(safe) {
    refillQueue();
    var type = state.queue.shift();
    refillQueue();
    return spawnPiece(type, !!safe);
  }

  // ---------------------------------------------------------------------------
  // Hareket / düşüş
  // ---------------------------------------------------------------------------
  function tryMove(dx, dy, silent) {
    if (!canAct()) return false;
    if (!canMove(dx, dy)) return false;

    state.active.x += dx;
    state.active.y += dy;

    if (dy > 0) {
      state.lockTimer = 0;
      state.lockResets = 0;
    } else if (dx !== 0) {
      if (!silent) soundMove();
      if (isGrounded()) resetLockDelay();
    }
    return true;
  }

  function softStep(scorePoint) {
    if (!canAct() || !canMove(0, 1)) return false;
    state.active.y++;
    state.lockTimer = 0;
    state.lockResets = 0;
    if (scorePoint) addScore(1);
    return true;
  }

  function hardDrop() {
    if (!canAct()) return;
    var distance = 0;
    while (canMove(0, 1)) {
      state.active.y++;
      distance++;
    }
    if (distance > 0) addScore(distance * 2);
    state.gravityTimer = 0;
    lockPiece();
  }

  // ---------------------------------------------------------------------------
  // Rotasyon (SRS kick)
  // ---------------------------------------------------------------------------
  function rotatePiece(dir) {
    if (!canAct()) return false;
    var piece = state.active;

    if (piece.type === 'O') {
      soundRotate();
      return true;
    }

    var from = piece.rot;
    var to = (from + (dir > 0 ? 1 : 3)) % 4;
    var table = piece.type === 'I' ? KICKS_I : KICKS_JLSTZ;
    var kicks = table[from + '>' + to] || [[0, 0]];

    for (var i = 0; i < kicks.length; i++) {
      var nx = piece.x + kicks[i][0];
      var ny = piece.y - kicks[i][1]; // SRS'te y yukarı pozitif
      if (!collidesCells(SHAPES[piece.type].states[to], nx, ny)) {
        piece.rot = to;
        piece.x = nx;
        piece.y = ny;
        soundRotate();
        if (isGrounded()) resetLockDelay();
        return true;
      }
    }
    return false;
  }

  // ---------------------------------------------------------------------------
  // Kilitleme / satır temizleme
  // ---------------------------------------------------------------------------
  function findFullRows() {
    var rows = [];
    for (var r = 0; r < ROWS; r++) {
      var full = true;
      for (var c = 0; c < COLS; c++) {
        if (!state.board[r][c]) { full = false; break; }
      }
      if (full) rows.push(r);
    }
    return rows;
  }

  function lockPiece() {
    if (!state.active || state.clearing) return;
    var piece = state.active;
    var cells = cellsOf(piece);

    for (var i = 0; i < cells.length; i++) {
      var x = piece.x + cells[i][0];
      var y = piece.y + cells[i][1];
      if (y >= 0 && y < ROWS && x >= 0 && x < COLS) {
        state.board[y][x] = piece.type;
      }
    }

    state.active = null;
    state.canHold = true;
    state.lockTimer = 0;
    state.lockResets = 0;
    soundLock();

    var rows = findFullRows();
    if (rows.length > 0) {
      var lvl = state.level;
      var wasB2B = state.backToBack;
      var points = LINE_SCORE[rows.length] * lvl;
      if (rows.length === 4 && wasB2B) points = Math.floor(points * 1.5);

      addScore(points);
      state.combo++;
      if (state.combo > 1) addScore(50 * state.combo * lvl);
      state.lines += rows.length;
      state.backToBack = rows.length === 4;

      var nextLevel = Math.min(MAX_LEVEL, state.startLevel + Math.floor(state.lines / 10));
      var leveledUp = nextLevel > state.level;
      if (leveledUp) {
        state.level = nextLevel;
        soundLevel();
        announce('Seviye ' + state.level);
      } else {
        var msg = rows.length === 4 ? 'Tetris! 4 satır temizlendi' : rows.length + ' satır temizlendi';
        if (state.combo > 1) msg += ' · ' + state.combo + 'x combo';
        announce(msg);
      }

      soundClear(rows.length);
      state.clearing = { rows: rows, timer: CLEAR_MS };
      refreshHud();
    } else {
      state.combo = 0;
      state.backToBack = false;
      refreshHud();
      spawnNext(false);
    }
  }

  function finishClear() {
    if (!state.clearing) return;
    var rows = state.clearing.rows;
    var remove = {};
    rows.forEach(function (r) { remove[r] = true; });

    var nextBoard = [];
    for (var r = 0; r < ROWS; r++) {
      if (!remove[r]) nextBoard.push(state.board[r]);
    }
    while (nextBoard.length < ROWS) nextBoard.unshift(emptyRow());
    state.board = nextBoard;
    state.clearing = null;

    if (state.phase === 'playing') spawnNext(false);
  }

  // ---------------------------------------------------------------------------
  // Hold
  // ---------------------------------------------------------------------------
  function holdPiece() {
    if (!canAct() || !state.canHold) return;
    var currentType = state.active.type;
    state.canHold = false;

    if (state.holdType) {
      var heldType = state.holdType;
      state.holdType = currentType;
      spawnPiece(heldType, true);
    } else {
      state.holdType = currentType;
      spawnNext(true);
    }
    soundHold();
  }

  // ---------------------------------------------------------------------------
  // Faz geçişleri
  // ---------------------------------------------------------------------------
  function prepareNewGame() {
    state.board = createBoard();
    state.active = null;
    state.queue = [];
    state.bag = [];
    state.holdType = null;
    state.canHold = true;
    state.score = 0;
    state.lines = 0;
    state.level = startLevel;
    state.combo = 0;
    state.backToBack = false;
    state.elapsed = 0;
    state.gravityTimer = 0;
    state.softTimer = 0;
    state.lockTimer = 0;
    state.lockResets = 0;
    state.clearing = null;
    state.recordBroken = false;
    state.heldDir = 0;
    state.dasTimer = 0;
    state.arrReached = false;
    state.softDropHeld = false;
    refillQueue();
  }

  function startGame() {
    clearHeldInputs();
    ensureAudio();
    if (state.phase === 'playing' || state.phase === 'paused' || state.phase === 'over') {
      commitRecord();
    }
    prepareNewGame();
    state.phase = 'playing';
    spawnNext(false);
    if (state.phase === 'playing') {
      hideOverlay();
      soundStart();
      announce('Oyun başladı. Seviye ' + state.level);
    }
    updatePauseButton();
    refreshHud();
    updateTimeDisplay(true);
    render();
  }

  function pauseGame() {
    if (state.phase !== 'playing') return;
    state.phase = 'paused';
    clearHeldInputs();
    showOverlay({
      kicker: 'Mola',
      title: 'Duraklatıldı',
      text: 'Oyun duraklatıldı. Hazır olduğunda devam et.',
      button: 'DEVAM ET',
      secondary: 'Yeniden Başlat'
    });
    updatePauseButton();
    announce('Oyun duraklatıldı');
  }

  function resumeGame() {
    if (state.phase !== 'paused') return;
    state.phase = 'playing';
    hideOverlay();
    updatePauseButton();
    announce('Devam ediyor');
  }

  function resetToReady() {
    clearHeldInputs();
    if (state.phase !== 'ready') commitRecord();
    prepareNewGame();
    state.phase = 'ready';
    state.active = null;
    showOverlay({
      kicker: 'Hazır mısın?',
      title: 'Tetris',
      text: 'Blokları yerleştir, satırları temizle. Hazır olduğunda başla.',
      button: 'OYUNA BAŞLA',
      secondary: null
    });
    updatePauseButton();
    refreshHud();
    updateTimeDisplay(true);
    announce('Oyun hazır');
    render();
  }

  function endGame() {
    state.phase = 'over';
    state.active = null;
    state.clearing = null;
    clearHeldInputs();

    var newRecord = commitRecord();

    soundGameOver();
    var summary = 'Skor ' + formatNumber(state.score) + ' · ' +
      state.lines + ' satır · Seviye ' + state.level;
    showOverlay({
      kicker: 'Son oyun',
      title: 'Oyun Bitti',
      text: (newRecord ? 'Yeni rekor! ' : '') + summary,
      button: 'TEKRAR OYNA',
      secondary: 'ANA SAYFA'
    });
    updatePauseButton();
    refreshHud();
    announce('Oyun bitti. ' + summary);
  }

  // ---------------------------------------------------------------------------
  // Çizim yardımcıları
  // ---------------------------------------------------------------------------
  function shade(hex, amount) {
    var n = parseInt(hex.slice(1), 16);
    var r = (n >> 16) & 255;
    var g = (n >> 8) & 255;
    var b = n & 255;
    if (amount >= 0) {
      r = Math.round(r + (255 - r) * amount);
      g = Math.round(g + (255 - g) * amount);
      b = Math.round(b + (255 - b) * amount);
    } else {
      r = Math.round(r * (1 + amount));
      g = Math.round(g * (1 + amount));
      b = Math.round(b * (1 + amount));
    }
    return 'rgb(' + r + ',' + g + ',' + b + ')';
  }

  function rgba(hex, alpha) {
    var n = parseInt(hex.slice(1), 16);
    return 'rgba(' + ((n >> 16) & 255) + ',' + ((n >> 8) & 255) + ',' + (n & 255) + ',' + alpha + ')';
  }

  function pathRoundRect(ctx, x, y, w, h, r) {
    r = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function drawBlock(ctx, x, y, size, color) {
    var pad = Math.max(1, size * 0.035);
    var px = x + pad;
    var py = y + pad;
    var s = size - pad * 2;
    var radius = Math.max(3, size * 0.16);

    ctx.save();
    pathRoundRect(ctx, px, py, s, s, radius);
    ctx.save();
    ctx.clip();

    var grad = ctx.createLinearGradient(px, py, px, py + s);
    grad.addColorStop(0, shade(color, 0.34));
    grad.addColorStop(0.45, color);
    grad.addColorStop(1, shade(color, -0.32));
    ctx.fillStyle = grad;
    ctx.fillRect(px, py, s, s);

    ctx.fillStyle = 'rgba(255,255,255,0.22)';
    ctx.fillRect(px + 2, py + 2, s - 4, Math.max(2, s * 0.14));
    ctx.fillStyle = 'rgba(0,0,0,0.16)';
    ctx.fillRect(px + 2, py + s - Math.max(3, s * 0.2), s - 4, Math.max(2, s * 0.13));

    var glow = ctx.createRadialGradient(px + s * 0.5, py + s * 0.4, 1, px + s * 0.5, py + s * 0.5, s * 0.8);
    glow.addColorStop(0, 'rgba(255,255,255,0.16)');
    glow.addColorStop(1, 'rgba(255,255,255,0)');
    ctx.fillStyle = glow;
    ctx.fillRect(px, py, s, s);
    ctx.restore();

    ctx.strokeStyle = shade(color, -0.42);
    ctx.lineWidth = 1;
    pathRoundRect(ctx, px + 0.5, py + 0.5, s - 1, s - 1, radius);
    ctx.stroke();
    ctx.restore();
  }

  function drawGhost(ctx, x, y, size, color) {
    var inset = Math.max(2, size * 0.1);
    ctx.save();
    pathRoundRect(ctx, x + inset, y + inset, size - inset * 2, size - inset * 2, Math.max(3, size * 0.14));
    ctx.fillStyle = rgba(color, 0.07);
    ctx.fill();
    ctx.strokeStyle = rgba(color, 0.5);
    ctx.lineWidth = 1.5;
    ctx.stroke();
    ctx.restore();
  }

  function drawMini(ctx, type, cx, cy, block) {
    var cells = SHAPES[type].states[0];
    var minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (var i = 0; i < cells.length; i++) {
      if (cells[i][0] < minX) minX = cells[i][0];
      if (cells[i][0] > maxX) maxX = cells[i][0];
      if (cells[i][1] < minY) minY = cells[i][1];
      if (cells[i][1] > maxY) maxY = cells[i][1];
    }
    var w = (maxX - minX + 1) * block;
    var h = (maxY - minY + 1) * block;
    var ox = cx - w / 2 - minX * block;
    var oy = cy - h / 2 - minY * block;
    for (var j = 0; j < cells.length; j++) {
      drawBlock(ctx, ox + cells[j][0] * block, oy + cells[j][1] * block, block, COLORS[type]);
    }
  }

  // ---------------------------------------------------------------------------
  // Render
  // ---------------------------------------------------------------------------
  function renderBoard() {
    if (!boardCtx) return;
    var ctx = boardCtx;

    ctx.clearRect(0, 0, BOARD_W, BOARD_H);
    var bg = ctx.createLinearGradient(0, 0, 0, BOARD_H);
    bg.addColorStop(0, '#101829');
    bg.addColorStop(0.6, '#0b1120');
    bg.addColorStop(1, '#070b14');
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, BOARD_W, BOARD_H);

    // Hafif ızgara
    ctx.strokeStyle = 'rgba(148,163,184,0.065)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (var c = 1; c < COLS; c++) {
      ctx.moveTo(c * BLOCK + 0.5, 0);
      ctx.lineTo(c * BLOCK + 0.5, BOARD_H);
    }
    for (var r = 1; r < ROWS; r++) {
      ctx.moveTo(0, r * BLOCK + 0.5);
      ctx.lineTo(BOARD_W, r * BLOCK + 0.5);
    }
    ctx.stroke();

    // Hayalet taş
    if (ghostOn && state.active && state.phase === 'playing' && !state.clearing) {
      var ghostY = state.active.y;
      while (!collidesActive(state.active.x, ghostY + 1)) ghostY++;
      if (ghostY !== state.active.y) {
        var cells = cellsOf(state.active);
        for (var g = 0; g < cells.length; g++) {
          var gy = ghostY + cells[g][1];
          if (gy >= 0 && gy < ROWS) {
            drawGhost(ctx, (state.active.x + cells[g][0]) * BLOCK, gy * BLOCK, BLOCK, COLORS[state.active.type]);
          }
        }
      }
    }

    // Kilitlenmiş bloklar
    for (var y = 0; y < ROWS; y++) {
      for (var x = 0; x < COLS; x++) {
        var cell = state.board[y][x];
        if (cell) drawBlock(ctx, x * BLOCK, y * BLOCK, BLOCK, COLORS[cell]);
      }
    }

    // Satır temizleme parlaması
    if (state.clearing) {
      var progress = clamp(state.clearing.timer / CLEAR_MS, 0, 1);
      var alpha = 0.18 + 0.62 * progress;
      ctx.save();
      ctx.fillStyle = 'rgba(255,255,255,' + alpha.toFixed(3) + ')';
      for (var i = 0; i < state.clearing.rows.length; i++) {
        ctx.fillRect(0, state.clearing.rows[i] * BLOCK, BOARD_W, BLOCK);
      }
      ctx.strokeStyle = 'rgba(255,255,255,' + Math.min(1, alpha + 0.2).toFixed(3) + ')';
      ctx.lineWidth = 2;
      for (var k = 0; k < state.clearing.rows.length; k++) {
        ctx.strokeRect(1, state.clearing.rows[k] * BLOCK + 1, BOARD_W - 2, BLOCK - 2);
      }
      ctx.restore();
    }

    // Aktif parça
    if (state.active) {
      var activeCells = cellsOf(state.active);
      for (var a = 0; a < activeCells.length; a++) {
        var ay = state.active.y + activeCells[a][1];
        if (ay >= 0 && ay < ROWS) {
          drawBlock(ctx, (state.active.x + activeCells[a][0]) * BLOCK, ay * BLOCK, BLOCK, COLORS[state.active.type]);
        }
      }
    }

    // Dış çerçeve
    ctx.strokeStyle = 'rgba(148,163,184,0.28)';
    ctx.lineWidth = 2;
    ctx.strokeRect(1, 1, BOARD_W - 2, BOARD_H - 2);
    ctx.strokeStyle = 'rgba(255,255,255,0.05)';
    ctx.lineWidth = 1;
    ctx.strokeRect(3.5, 3.5, BOARD_W - 7, BOARD_H - 7);
  }

  function renderHold() {
    if (!holdCtx) return;
    var ctx = holdCtx;
    ctx.clearRect(0, 0, PREVIEW_W, PREVIEW_H);
    if (state.holdType) {
      drawMini(ctx, state.holdType, PREVIEW_W / 2, PREVIEW_H / 2, PREVIEW_BLOCK);
    } else {
      ctx.save();
      ctx.setLineDash([5, 5]);
      ctx.strokeStyle = 'rgba(148,163,184,0.24)';
      ctx.lineWidth = 1.5;
      pathRoundRect(ctx, 28, 28, 64, 64, 12);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = 'rgba(226,232,240,0.3)';
      ctx.font = '600 17px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText('C', PREVIEW_W / 2, PREVIEW_H / 2 + 1);
      ctx.restore();
    }
  }

  function renderNext() {
    if (!nextCtx) return;
    var ctx = nextCtx;
    ctx.clearRect(0, 0, PREVIEW_W, NEXT_H);

    ctx.strokeStyle = 'rgba(148,163,184,0.1)';
    ctx.lineWidth = 1;
    for (var i = 1; i < 3; i++) {
      ctx.beginPath();
      ctx.moveTo(10, i * PREVIEW_H + 0.5);
      ctx.lineTo(PREVIEW_W - 10, i * PREVIEW_H + 0.5);
      ctx.stroke();
    }

    for (var n = 0; n < 3; n++) {
      var type = state.queue[n];
      if (type) drawMini(ctx, type, PREVIEW_W / 2, n * PREVIEW_H + PREVIEW_H / 2, PREVIEW_BLOCK);
    }
  }

  function render() {
    renderBoard();
    renderHold();
    renderNext();
  }

  // ---------------------------------------------------------------------------
  // Overlay / buton durumları
  // ---------------------------------------------------------------------------
  function showOverlay(config) {
    if (!overlayEl) return;
    overlayKickerEl.textContent = config.kicker;
    overlayTitleEl.textContent = config.title;
    overlayTextEl.textContent = config.text;
    overlayBtnEl.textContent = config.button;
    if (config.secondary) {
      overlaySecondaryEl.textContent = config.secondary;
      overlaySecondaryEl.hidden = false;
      overlaySecondaryEl.style.display = '';
    } else {
      overlaySecondaryEl.hidden = true;
      overlaySecondaryEl.style.display = 'none';
    }
    overlayEl.hidden = false;
    overlayEl.style.display = '';
  }

  function hideOverlay() {
    if (!overlayEl) return;
    overlayEl.hidden = true;
    overlayEl.style.display = 'none';
  }

  function updatePauseButton() {
    if (!pauseBtn) return;
    if (state.phase === 'paused') pauseBtn.textContent = 'Devam';
    else pauseBtn.textContent = 'Duraklat';
  }

  // ---------------------------------------------------------------------------
  // Oyun döngüsü / güncelleme
  // ---------------------------------------------------------------------------
  function fallInterval() {
    return FALL_MS[clamp(state.level, 1, MAX_LEVEL) - 1];
  }

  function processDAS(dt) {
    if (state.phase !== 'playing' || !state.active || state.clearing || !state.heldDir) return;
    state.dasTimer += dt;
    var threshold = state.arrReached ? ARR : DAS;
    if (state.dasTimer >= threshold) {
      state.dasTimer = 0;
      state.arrReached = true;
      tryMove(state.heldDir, 0, false);
    }
  }

  function update(dt) {
    if (state.phase !== 'playing') return;
    state.elapsed += dt;

    if (state.clearing) {
      state.clearing.timer -= dt;
      if (state.clearing.timer <= 0) finishClear();
      updateTimeDisplay();
      return;
    }

    processDAS(dt);
    if (!state.active) { updateTimeDisplay(); return; }

    if (state.softDropHeld) {
      state.softTimer += dt;
      while (state.softTimer >= SOFT_DROP_MS) {
        state.softTimer -= SOFT_DROP_MS;
        if (!softStep(true)) break;
      }
    } else {
      state.softTimer = 0;
      state.gravityTimer += dt;
      var interval = fallInterval();
      while (state.gravityTimer >= interval) {
        state.gravityTimer -= interval;
        if (!tryMove(0, 1, true)) break;
      }
    }

    if (!state.active) { updateTimeDisplay(); return; }

    if (!canMove(0, 1)) {
      state.lockTimer += dt;
      if (state.lockTimer >= LOCK_DELAY) lockPiece();
    } else {
      state.lockTimer = 0;
    }
    updateTimeDisplay();
  }

  function frame(now) {
    rafId = requestAnimationFrame(frame);
    var dt = now - lastFrame;
    if (!isFinite(dt) || dt < 0) dt = 0;
    dt = Math.min(dt, 100);
    lastFrame = now;
    update(dt);
    render();
  }

  function startLoop() {
    if (rafId !== null) return;
    lastFrame = performance.now();
    rafId = requestAnimationFrame(frame);
  }

  function stopLoop() {
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
  }

  // ---------------------------------------------------------------------------
  // Girdi
  // ---------------------------------------------------------------------------
  var HANDLED_KEYS = {
    ArrowLeft: 1, ArrowRight: 1, ArrowDown: 1, ArrowUp: 1,
    Space: 1, KeyZ: 1, KeyX: 1, KeyC: 1, KeyP: 1, Escape: 1,
    KeyR: 1, KeyM: 1, ShiftLeft: 1, ShiftRight: 1,
    ControlLeft: 1, ControlRight: 1
  };

  function isEditableTarget(target) {
    if (!target || !target.tagName) return false;
    var tag = target.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable;
  }

  function toggleSound() {
    soundOn = !soundOn;
    saveSettings();
    if (soundOn) {
      ensureAudio();
      tone(660, 0.08, 'triangle', 0.03);
      announce('Ses açık');
    } else {
      announce('Ses kapalı');
    }
  }

  function togglePause() {
    if (state.phase === 'playing') pauseGame();
    else if (state.phase === 'paused') resumeGame();
  }

  function onKeyDown(e) {
    if (isEditableTarget(e.target)) return;
    var code = e.code;
    var playing = state.phase === 'playing';

    if (playing && HANDLED_KEYS[code]) {
      e.preventDefault();
    } else if (state.phase === 'paused' &&
      (code === 'KeyP' || code === 'Escape' || code === 'KeyR' || code === 'KeyM')) {
      e.preventDefault();
    }

    if (code === 'ArrowLeft') {
      if (playing && !e.repeat && canAct()) {
        state.heldDir = -1;
        state.dasTimer = 0;
        state.arrReached = false;
        tryMove(-1, 0, false);
      }
    } else if (code === 'ArrowRight') {
      if (playing && !e.repeat && canAct()) {
        state.heldDir = 1;
        state.dasTimer = 0;
        state.arrReached = false;
        tryMove(1, 0, false);
      }
    } else if (code === 'ArrowDown') {
      if (playing && !e.repeat && canAct()) {
        state.softDropHeld = true;
        state.softTimer = 0;
        state.gravityTimer = 0;
        softStep(true);
      }
    } else if (code === 'ArrowUp' || code === 'KeyX') {
      if (playing && !e.repeat) rotatePiece(1);
    } else if (code === 'KeyZ' || code === 'ControlLeft' || code === 'ControlRight') {
      if (playing && !e.repeat) rotatePiece(-1);
    } else if (code === 'Space') {
      if (playing && !e.repeat) hardDrop();
    } else if (code === 'KeyC' || code === 'ShiftLeft' || code === 'ShiftRight') {
      if (playing && !e.repeat) holdPiece();
    } else if (code === 'KeyP' || code === 'Escape') {
      if (!e.repeat) togglePause();
    } else if (code === 'KeyR') {
      if (!e.repeat) startGame();
    } else if (code === 'KeyM') {
      if (!e.repeat) toggleSound();
    }
  }

  function onKeyUp(e) {
    if (e.code === 'ArrowLeft' && state.heldDir === -1) {
      state.heldDir = 0;
      state.dasTimer = 0;
      state.arrReached = false;
    } else if (e.code === 'ArrowRight' && state.heldDir === 1) {
      state.heldDir = 0;
      state.dasTimer = 0;
      state.arrReached = false;
    } else if (e.code === 'ArrowDown') {
      state.softDropHeld = false;
      state.softTimer = 0;
    }
  }

  // ---------------------------------------------------------------------------
  // Dokunmatik
  // ---------------------------------------------------------------------------
  function stopTouchRepeat(pointerId) {
    var entry = touchRepeatMap.get(pointerId);
    if (!entry) return;
    if (entry.delay) clearTimeout(entry.delay);
    if (entry.interval) clearInterval(entry.interval);
    touchRepeatMap.delete(pointerId);
  }

  function clearHeldInputs() {
    state.heldDir = 0;
    state.dasTimer = 0;
    state.arrReached = false;
    state.softDropHeld = false;
    state.softTimer = 0;
    var ids = Array.from(touchRepeatMap.keys());
    ids.forEach(stopTouchRepeat);
  }

  function performTouchAction(action) {
    if (state.phase !== 'playing') return;
    if (action === 'move-left') tryMove(-1, 0, false);
    else if (action === 'move-right') tryMove(1, 0, false);
    else if (action === 'soft-drop') softStep(true);
    else if (action === 'rotate-ccw') rotatePiece(-1);
    else if (action === 'rotate-cw') rotatePiece(1);
    else if (action === 'hard-drop') hardDrop();
    else if (action === 'hold') holdPiece();
  }

  function onTouchPointerDown(e) {
    var btn = e.currentTarget;
    var action = btn.getAttribute('data-action');
    e.preventDefault();
    ensureAudio();
    if (state.phase !== 'playing') return;

    performTouchAction(action);

    if (action === 'move-left' || action === 'move-right' || action === 'soft-drop') {
      stopTouchRepeat(e.pointerId);
      var pointerId = e.pointerId;
      var entry = { delay: null, interval: null };
      entry.delay = setTimeout(function () {
        entry.interval = setInterval(function () {
          if (state.phase !== 'playing') {
            stopTouchRepeat(pointerId);
            return;
          }
          performTouchAction(action);
        }, TOUCH_REPEAT);
      }, TOUCH_DELAY);
      touchRepeatMap.set(pointerId, entry);
    }

    try { btn.setPointerCapture(e.pointerId); } catch (err) { /* yoksay */ }
  }

  function wireTouchControls() {
    if (!touchControls) return;
    touchControls.style.touchAction = 'none';
    touchControls.addEventListener('touchstart', function (e) {
      e.preventDefault();
    }, { passive: false });

    var buttons = touchControls.querySelectorAll('.touch-btn[data-action]');
    Array.prototype.forEach.call(buttons, function (btn) {
      btn.addEventListener('pointerdown', onTouchPointerDown);
      btn.addEventListener('pointerup', function (e) { stopTouchRepeat(e.pointerId); });
      btn.addEventListener('pointercancel', function (e) { stopTouchRepeat(e.pointerId); });
    });
    window.addEventListener('pointerup', function (e) { stopTouchRepeat(e.pointerId); });
    window.addEventListener('pointercancel', function (e) { stopTouchRepeat(e.pointerId); });
  }

  // ---------------------------------------------------------------------------
  // Olay bağlantıları
  // ---------------------------------------------------------------------------
  function wireUI() {
    if (overlayBtnEl) {
      overlayBtnEl.addEventListener('click', function () {
        ensureAudio();
        if (state.phase === 'ready' || state.phase === 'over') startGame();
        else if (state.phase === 'paused') resumeGame();
      });
    }

    if (overlaySecondaryEl) {
      overlaySecondaryEl.addEventListener('click', function () {
        if (state.phase === 'paused') startGame();
        else if (state.phase === 'over') window.location.href = '/tetris/';
      });
    }

    if (pauseBtn) {
      pauseBtn.addEventListener('click', function () {
        ensureAudio();
        togglePause();
      });
    }

    if (restartBtn) {
      restartBtn.addEventListener('click', function () {
        ensureAudio();
        startGame();
      });
    }

    if (helpBtn && keysPanel) {
      if (window.matchMedia && window.matchMedia('(min-width: 821px)').matches) {
        keysPanel.classList.add('is-open');
        helpBtn.setAttribute('aria-expanded', 'true');
      }
      helpBtn.addEventListener('click', function () {
        var open = keysPanel.classList.toggle('is-open');
        helpBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
      });
    }

    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', clearHeldInputs);

    window.addEventListener('pointerdown', function () { ensureAudio(); }, { passive: true });
    window.addEventListener('keydown', function () { ensureAudio(); }, { passive: true });

    document.addEventListener('visibilitychange', function () {
      if (document.hidden) {
        if (state.phase === 'playing') pauseGame();
        stopLoop();
      } else {
        startLoop();
      }
    });

    var resizeQueued = false;
    window.addEventListener('resize', function () {
      if (resizeQueued) return;
      resizeQueued = true;
      requestAnimationFrame(function () {
        resizeQueued = false;
        configureAll();
      });
    });
    window.addEventListener('load', configureAll);

    wireTouchControls();
  }

  // ---------------------------------------------------------------------------
  // Başlatma / debug
  // ---------------------------------------------------------------------------
  function init() {
    configureAll();
    wireUI();
    resetToReady();
    startLoop();

    window.__tetris = {
      state: state,
      start: startGame,
      pause: pauseGame,
      resume: resumeGame,
      reset: resetToReady,
      restart: startGame
    };
  }

  init();
})();
