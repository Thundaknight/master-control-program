// The light cycle page. The bot decides everything: this draws what it says and sends turns and button presses.
(function () {
  'use strict';
  var COLORS = ['#4DE3FF', '#FF8A1F', '#5BFF9C', '#FF5FD2', '#FFE14D', '#FF5548', '#A78BFF', '#F2F6FF'];
  var STEPS = [[0, -1], [1, 0], [0, 1], [-1, 0]];
  var ARROWS = {ArrowUp: 0, ArrowRight: 1, ArrowDown: 2, ArrowLeft: 3};
  var WASD = {KeyW: 0, KeyD: 1, KeyS: 2, KeyA: 3};
  var calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function el(id) { return document.getElementById(id); }
  var canvas = el('grid'), ctx = canvas.getContext('2d');
  var backdrop = document.createElement('canvas');
  var socket = null, fails = 0, lobby = null, test = false;
  var round = null;       // {w, h, speed, goAt, tickAt, bikes: {id: bike}}
  var ended = '';         // the last result, shown until the next round
  var sparks = [];

  // ---- connection ----
  function connect() {
    var scheme = location.protocol === 'https:' ? 'wss://' : 'ws://';
    var voice = new URLSearchParams(location.search).has('voice');
    socket = new WebSocket(scheme + location.host + '/lightcycle/ws' + (voice ? '?voice=1' : ''));
    socket.onmessage = function (event) { receive(JSON.parse(event.data)); };
    socket.onclose = function () {
      fails += 1;
      lobby = null;
      round = null;
      ended = '';
      show();
      setTimeout(connect, Math.min(10000, 500 * Math.pow(2, fails)));
    };
  }

  function send(message) {
    if (socket && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
  }

  function receive(m) {
    if (m.t === 'hello') {
      fails = 0;
      test = m.test;
      el('practice').hidden = !test;
    } else if (m.t === 'lobby') {
      lobby = m;
      show();
    } else if (m.t === 'round') {
      startRound(m);
    } else if (m.t === 'clear') {
      round = null;
      ended = '';
    } else if (m.t === 'tick' && round) {
      tick(m);
    } else if (m.t === 'end') {
      ended = m.text;
      show();
    }
  }

  // ---- the round ----
  function startRound(m) {
    var now = performance.now();
    round = {w: m.w, h: m.h, speed: m.speed, goAt: now + m.hold * 1000, tickAt: now, bikes: {}};
    ended = '';
    sparks = [];
    m.riders.forEach(function (r) {
      round.bikes[r.id] = {name: r.name, color: COLORS[r.color], pts: r.path.slice(0, -1), from: [r.x, r.y],
                           at: [r.x, r.y], d: r.d, alive: r.alive, outAt: r.alive ? 0 : -1e9};
    });
    resize();
    if (document.activeElement) document.activeElement.blur();   // so arrow keys steer and don't change the Bots list
    show();
  }

  function tick(m) {
    var now = performance.now();
    if (m.m.length) round.tickAt = now;
    m.m.forEach(function (move) {
      var bike = round.bikes[move[0]];
      if (!bike) return;
      if (move[3] !== bike.d) bike.pts.push(bike.at);
      bike.from = bike.at;
      bike.at = [move[1], move[2]];
      bike.d = move[3];
    });
    m.out.forEach(function (id) {
      var bike = round.bikes[id];
      if (!bike) return;
      bike.alive = false;
      bike.from = bike.at;
      bike.outAt = now;
      if (!calm) burst(bike, now);
    });
  }

  function burst(bike, now) {
    for (var i = 0; i < 36; i++) {
      var angle = Math.random() * Math.PI * 2, speed = 4 + Math.random() * 18;
      sparks.push({x: bike.at[0] + 0.5, y: bike.at[1] + 0.5, vx: Math.cos(angle) * speed, vy: Math.sin(angle) * speed,
                   color: bike.color, born: now, life: 350 + Math.random() * 500});
    }
  }

  // ---- drawing ----
  function resize() {
    var box = canvas.getBoundingClientRect(), dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = backdrop.width = Math.max(1, Math.round(box.width * dpr));
    canvas.height = backdrop.height = Math.max(1, Math.round(box.height * dpr));
    var b = backdrop.getContext('2d'), w = round ? round.w : 100, h = round ? round.h : 64;
    var cx = canvas.width / w, cy = canvas.height / h;
    b.fillStyle = '#060A10';
    b.fillRect(0, 0, canvas.width, canvas.height);
    [[4, '#0D1822'], [20, '#173042']].forEach(function (rule) {
      b.strokeStyle = rule[1];
      b.lineWidth = Math.max(1, dpr);
      b.beginPath();
      for (var x = rule[0]; x < w; x += rule[0]) { b.moveTo(x * cx, 0); b.lineTo(x * cx, canvas.height); }
      for (var y = rule[0]; y < h; y += rule[0]) { b.moveTo(0, y * cy); b.lineTo(canvas.width, y * cy); }
      b.stroke();
    });
  }

  function draw() {
    requestAnimationFrame(draw);
    ctx.drawImage(backdrop, 0, 0);
    if (!round) return;
    var now = performance.now(), cell = canvas.width / round.w;
    var part = Math.min(1, (now - round.tickAt) * round.speed / 1000);
    ctx.lineJoin = 'miter';
    ctx.lineCap = 'butt';
    Object.keys(round.bikes).forEach(function (id) {
      var bike = round.bikes[id];
      var fade = bike.alive ? 1 : 1 - (now - bike.outAt) / 600;
      if (fade <= 0) return;
      var hx = bike.from[0] + (bike.at[0] - bike.from[0]) * part, hy = bike.from[1] + (bike.at[1] - bike.from[1]) * part;
      ctx.beginPath();
      bike.pts.concat([bike.from, [hx, hy]]).forEach(function (p, i) {
        ctx[i ? 'lineTo' : 'moveTo']((p[0] + 0.5) * cell, (p[1] + 0.5) * cell);
      });
      // A wide faint line under a narrow bright one glows like a blur but costs far less.
      [[2.2, 0.12], [1.3, 0.25], [0.6, 1]].forEach(function (pass) {
        ctx.globalAlpha = pass[1] * fade;
        ctx.lineWidth = pass[0] * cell;
        ctx.strokeStyle = bike.color;
        ctx.stroke();
      });
      if (bike.alive) drawBike(bike, hx, hy, cell, mine(id), now);
    });
    sparks = sparks.filter(function (s) { return now - s.born < s.life; });
    sparks.forEach(function (s) {
      var age = (now - s.born) / 1000;
      ctx.globalAlpha = 1 - (now - s.born) / s.life;
      ctx.fillStyle = s.color;
      ctx.fillRect((s.x + s.vx * age) * cell, (s.y + s.vy * age) * cell, cell * 0.5, cell * 0.5);
    });
    ctx.globalAlpha = 1;
  }

  function drawBike(bike, x, y, cell, own, now) {
    var step = STEPS[bike.d], px = (x + 0.5) * cell, py = (y + 0.5) * cell;
    ctx.globalAlpha = 1;
    ctx.save();
    ctx.translate(px, py);
    ctx.rotate(Math.atan2(step[1], step[0]));
    ctx.fillStyle = '#fff';
    ctx.beginPath();
    ctx.roundRect(-0.9 * cell, -0.5 * cell, 2 * cell, cell, 0.5 * cell);
    ctx.fill();
    ctx.fillStyle = bike.color;
    ctx.fillRect(-0.3 * cell, -0.5 * cell, 0.7 * cell, cell);
    ctx.restore();
    if (now < round.goAt + 1200) {
      if (own) {
        ctx.strokeStyle = bike.color;
        ctx.lineWidth = Math.max(2, cell * 0.25);
        ctx.beginPath();
        ctx.arc(px, py, cell * (3 + (calm ? 0 : Math.sin(now / 130) * 0.4)), 0, Math.PI * 2);
        ctx.stroke();
      }
      ctx.fillStyle = bike.color;
      ctx.font = '600 ' + Math.max(13 * canvas.width / canvas.clientWidth, cell * 1.6) + 'px Sora, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(own ? bike.name + ' (you)' : bike.name, px, py + (y < 8 ? 5.6 : -4) * cell);
    }
  }

  function mine(id) { return !!lobby && (id === lobby.me || (test && id === lobby.me + 'b')); }

  // ---- the panel ----
  function text(node, value) { if (node.textContent !== value) node.textContent = value; }

  function show() {
    var ready = el('ready'), on = !!lobby && !!lobby.arena, riding = on && lobby.riding;
    var grace = on && lobby.grace !== null && lobby.grace !== undefined;
    ready.disabled = !on || riding || !!lobby.blocked;
    ready.classList.toggle('on', on && lobby.ready && !riding);
    text(ready, riding ? 'Round running' : on && lobby.ready ? 'Cancel' : ended ? 'Ride again' : 'Ready');
    text(el('where'), on ? (lobby.server ? lobby.server + ', ' : '') + lobby.name : '');
    text(el('note'), note(on, riding));
    text(el('banner'), !lobby ? (fails > 4 ? 'Can\'t reach the bot.\nReload the page to log in again.' : fails ? 'Reconnecting…' : 'Connecting…')
      : grace && riding ? 'Rejoin the voice channel: ' + lobby.grace
      : riding ? '' : on && lobby.starts !== null ? 'Starting in ' + lobby.starts : ended);
    el('bots').disabled = el('second').disabled = !on || riding;
    if (on && test) {
      el('bots').value = String(lobby.bots);
      el('second').checked = lobby.second;
    }
    text(el('keys'), test && lobby && lobby.second ? 'You: W A S D. Player 2: arrow keys. Space: ready.'
      : 'Arrow keys or W A S D to turn. Space: ready. On a phone, swipe on the grid.');
    people(on);
    arenas();
  }

  function note(on, riding) {
    if (!lobby) return '';
    if (!on) return 'Join a voice channel to ride. Rounds you can watch show up here.';
    if (lobby.notice) return lobby.notice;
    if (riding) {
      var own = round && round.bikes[lobby.me];
      return own && !own.alive ? 'You\'re out. The round goes on until one bike is left.' : '';
    }
    if (lobby.blocked) return lobby.blocked;
    if (!lobby.ready) return '';
    var riders = lobby.people.filter(function (p) { return p.color !== null; }).length + lobby.bots;
    if (riders >= lobby.min) return '';
    return test ? 'Add a bot, a second player or another tab.' : 'Waiting for another rider to get ready.';
  }

  function people(on) {
    el('people').replaceChildren.apply(el('people'), (on ? lobby.people : []).map(function (p) {
      var row = document.createElement('li'), mark = document.createElement('i');
      var name = document.createElement('span'), state = document.createElement('span');
      if (p.color !== null) mark.style.background = COLORS[p.color];
      name.className = 'name';
      name.textContent = p.name + (mine(p.id) ? ' (you)' : '');
      state.className = 'state';
      state.textContent = p.grace !== null ? 'left voice, ' + p.grace + ' s' : p.riding ? 'riding'
        : lobby.riding ? (p.color !== null ? 'out' : 'watching') : p.color !== null ? 'ready'
        : p.wins ? p.wins + (p.wins === 1 ? ' win' : ' wins') : '';
      row.append(mark, name, state);
      return row;
    }));
  }

  function arenas() {
    var list = lobby && !lobby.seat && lobby.arenas ? lobby.arenas : [];
    el('watching').hidden = !list.length;
    var key = JSON.stringify([list, lobby && lobby.arena]);
    if (el('arenas').dataset.key === key) return;       // rebuilding would take the focus off a button
    el('arenas').dataset.key = key;
    el('arenas').replaceChildren.apply(el('arenas'), list.map(function (a) {
      var button = document.createElement('button');
      button.type = 'button';
      button.textContent = a.name + (a.riding ? ', riding now' : '');
      button.setAttribute('aria-pressed', String(a.id === lobby.arena));
      button.onclick = function () { send({t: 'watch', id: a.id}); };
      return button;
    }));
  }

  // ---- input ----
  function toggleReady() {
    if (!el('ready').disabled) send({t: 'ready', on: !lobby.ready});
  }

  for (var i = 0; i < 8; i++) el('bots').add(new Option(String(i), String(i)));
  el('ready').onclick = toggleReady;
  el('bots').onchange = function () { send({t: 'bots', n: Number(this.value)}); };
  el('second').onchange = function () { send({t: 'second', on: this.checked}); };

  document.addEventListener('keydown', function (event) {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    var riding = lobby && lobby.riding, control = event.target.closest('button,select,input,a');
    if (event.code === 'Space' && !control) {
      event.preventDefault();
      if (!event.repeat) toggleReady();
      return;
    }
    if (control && !riding) return;
    var arrow = ARROWS[event.code], letter = WASD[event.code];
    if (arrow === undefined && letter === undefined) return;
    event.preventDefault();
    if (event.repeat || !riding) return;
    send({t: 'turn', d: arrow === undefined ? letter : arrow, p: lobby.second && arrow !== undefined ? 1 : 0});
  });

  var touch = null;
  canvas.addEventListener('pointerdown', function (event) {
    touch = [event.clientX, event.clientY];
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener('pointermove', function (event) {
    if (!touch) return;
    var dx = event.clientX - touch[0], dy = event.clientY - touch[1];
    if (Math.max(Math.abs(dx), Math.abs(dy)) < 24) return;
    touch = [event.clientX, event.clientY];         // a long swipe can hold several turns
    send({t: 'turn', d: Math.abs(dx) > Math.abs(dy) ? (dx > 0 ? 1 : 3) : (dy > 0 ? 2 : 0), p: 0});
  });
  canvas.addEventListener('pointerup', function () { touch = null; });
  canvas.addEventListener('pointercancel', function () { touch = null; });

  window.addEventListener('resize', resize);
  resize();
  show();
  connect();
  requestAnimationFrame(draw);
})();
