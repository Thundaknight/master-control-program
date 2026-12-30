// The light cycle page. The bot moves the bikes and decides every crash: this page draws what it says, plays the
// sounds and the announcer, and sends the rider's steering and throttle.
import * as THREE from 'three';
import {EffectComposer} from 'three/addons/postprocessing/EffectComposer.js';
import {RenderPass} from 'three/addons/postprocessing/RenderPass.js';
import {UnrealBloomPass} from 'three/addons/postprocessing/UnrealBloomPass.js';
import {OutputPass} from 'three/addons/postprocessing/OutputPass.js';
import {mergeGeometries} from 'three/addons/utils/BufferGeometryUtils.js';

const COLORS = [0x4DE3FF, 0xFF8A1F, 0x5BFF9C, 0xFF5FD2, 0xFFE14D, 0xFF5548, 0xA78BFF, 0xF2F6FF];
const COLOR_NAMES = ['blue', 'orange', 'green', 'pink', 'yellow', 'red', 'purple', 'white'];
const CRUISE = 18, TOP = 40, DELAY = 0.1, MAXDELAY = 0.4, AHEAD = 0.15, MAXPTS = 6000;
const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
// Touch play: full throttle, steer with the pads. On from the start on phones, or from the first touch on a
// touchscreen laptop, whose main pointer is still the mouse.
let touch = matchMedia('(pointer: coarse)').matches;
function useTouch() {
  document.body.classList.toggle('touch', touch);
  $('full').hidden = !touch || !document.fullscreenEnabled;
}
addEventListener('pointerdown', e => {
  if (e.pointerType === 'touch' && !touch) { touch = true; useTouch(); resize(); lesson.show(); }
}, {capture: true});
const buzz = ms => { if (touch && navigator.vibrate) try { navigator.vibrate(ms); } catch (e) { /* no haptics */ } };
const $ = id => document.getElementById(id);
const hex = c => '#' + c.toString(16).padStart(6, '0');

let socket = null, fails = 0, lobby = null, test = false, layout = null, home = null, lines = {}, clips = new Set();
let purse = null, wantChallenge = false, paid = '';
let round = null;       // {riders: {id: bike}, snaps: [], events: [], offset, bay, counted}
let ended = '';

// ---- scene ----
const canvas = $('view');
const renderer = new THREE.WebGLRenderer({canvas, antialias: true, powerPreference: 'high-performance'});
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x02040A);
scene.fog = new THREE.FogExp2(0x02040A, 0.0035);
const camera = new THREE.PerspectiveCamera(72, 1, 0.1, 2400);
const composer = new EffectComposer(renderer);
composer.addPass(new RenderPass(scene, camera));
composer.addPass(new UnrealBloomPass(new THREE.Vector2(1, 1), 0.55, 0.35, 0.3));
composer.addPass(new OutputPass());
scene.add(new THREE.HemisphereLight(0x6FB8FF, 0x020408, 0.8));

const tile = (() => {
  const c = document.createElement('canvas'); c.width = c.height = 256;
  const g = c.getContext('2d');
  g.fillStyle = '#03070D'; g.fillRect(0, 0, 256, 256);
  g.strokeStyle = '#0E3A52'; g.lineWidth = 3; g.strokeRect(0, 0, 256, 256);
  g.strokeStyle = '#08202E'; g.lineWidth = 1;
  for (let i = 64; i < 256; i += 64) { g.beginPath(); g.moveTo(i, 0); g.lineTo(i, 256); g.moveTo(0, i); g.lineTo(256, i); g.stroke(); }
  return c;
})();
function gridMat(rx, ry) {
  const t = new THREE.CanvasTexture(tile);
  t.wrapS = t.wrapT = THREE.RepeatWrapping; t.repeat.set(rx, ry);
  t.anisotropy = renderer.capabilities.getMaxAnisotropy(); t.colorSpace = THREE.SRGBColorSpace;
  // Pushed back a little in depth, so the outlines drawn on the floor don't flicker through it.
  return new THREE.MeshBasicMaterial({map: t, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 4});
}
const side = new THREE.MeshStandardMaterial({color: 0x08111C, metalness: 0.6, roughness: 0.5});
const none = new THREE.MeshBasicMaterial({visible: false});
const edgeMat = new THREE.LineBasicMaterial({color: 0x4DE3FF});
const warmEdge = new THREE.LineBasicMaterial({color: 0xFF8A1F});

// The same surface heights as the bot's Terrain.top.
let bayLevel = 1;
function topAt(z, x, zz) {
  let h = z.top;
  if (z.ramp) {
    const [axis, a, ha, b, hb] = z.ramp, v = axis === 'x' ? x : zz;
    h = ha + (hb - ha) * Math.min(1, Math.max(0, (v - a) / (b - a)));
  }
  return z.k === 'bay' || z.k === 'bayramp' ? h * bayLevel : h;
}

let reshapeBay = [], bayWalls = null, world = null, built = '';
// The arena's size depends on how many ride, so each round can bring a new one.
// ---- the city: tower outlines along the course, and a far skyline that stays on the horizon ----
const cityMats = {
  near: {line: new THREE.LineBasicMaterial({color: 0x2A86AD}), lit: new THREE.LineBasicMaterial({color: 0x7FEBFF}),
         solid: new THREE.MeshBasicMaterial({color: 0x02050B})},
  far: {line: new THREE.LineBasicMaterial({color: 0x1A5A78, fog: false}), lit: new THREE.LineBasicMaterial({color: 0x3FB6DA, fog: false}),
        solid: new THREE.MeshBasicMaterial({color: 0x02040A, fog: false})},
};
// Adds one tower (sometimes with a narrower top tier) to the line and solid lists.
function tower(out, x, z, w, d, h, base) {
  const tiers = Math.random() < 0.45 ? [[w, d, h], [w * 0.6, d * 0.6, h * (0.2 + Math.random() * 0.25)]] : [[w, d, h]];
  let y = base;
  for (const [tw, td, th] of tiers) {
    const box = new THREE.BoxGeometry(tw, th, td); box.translate(x, y + th / 2, z);
    out.solid.push(box); out.line.push(new THREE.EdgesGeometry(box));
    const bands = [], step = 12 + Math.floor(Math.random() * 3) * 6;
    for (let by = y + step; by < y + th - 4; by += step) {      // glowing floor bands
      const c = [[-tw / 2, -td / 2], [tw / 2, -td / 2], [tw / 2, td / 2], [-tw / 2, td / 2]];
      for (let i = 0; i < 4; i++) { const a = c[i], b = c[(i + 1) % 4]; bands.push(x + a[0], by, z + a[1], x + b[0], by, z + b[1]); }
    }
    if (bands.length && Math.random() < 0.7) {
      const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(bands, 3));
      out.lit.push(g);
    }
    y += th;
  }
}
function cityMesh(out, mats) {
  const g = new THREE.Group();
  g.add(new THREE.Mesh(mergeGeometries(out.solid), mats.solid));
  g.add(new THREE.LineSegments(mergeGeometries(out.line), mats.line));
  if (out.lit.length) g.add(new THREE.LineSegments(mergeGeometries(out.lit), mats.lit));
  for (const list of Object.values(out)) for (const geo of list) geo.dispose();
  return g;
}

function buildArena(next) {
  const key = JSON.stringify([next.w, next.h]);
  if (key === built) return;
  built = key;
  if (world) {
    world.traverse(o => {
      if (o.geometry) o.geometry.dispose();
      for (const m of [].concat(o.material || [])) if (m.map) { m.map.dispose(); m.dispose(); }
    });
    scene.remove(world);
  }
  world = new THREE.Group(); scene.add(world);
  reshapeBay = [];
  layout = next;
  const W = layout.w, H = layout.h, HW = W / 2, HH = H / 2, pit = layout.pit;
  const zones = layout.zones.map(z => ({...z, x0: z.r[0], x1: z.r[1], z0: z.r[2], z1: z.r[3]}));
  layout.list = zones;
  const holes = zones.filter(z => ['mesa', 'ramp', 'trench', 'bay', 'bayramp'].includes(z.k));
  const shape = new THREE.Shape();
  shape.moveTo(-HW, -HH); shape.lineTo(HW, -HH); shape.lineTo(HW, HH); shape.lineTo(-HW, HH); shape.lineTo(-HW, -HH);
  for (const z of holes) {
    const h = new THREE.Path();
    h.moveTo(z.x0, -z.z0); h.lineTo(z.x0, -z.z1); h.lineTo(z.x1, -z.z1); h.lineTo(z.x1, -z.z0); h.lineTo(z.x0, -z.z0);
    shape.holes.push(h);
  }
  const floor = new THREE.Mesh(new THREE.ShapeGeometry(shape), gridMat(1 / 16, 1 / 16));
  floor.rotation.x = -Math.PI / 2; world.add(floor);
  const edge = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(W, 8, H)), edgeMat);
  edge.position.y = 4; world.add(edge);
  const glass = new THREE.Mesh(new THREE.BoxGeometry(W, 8, H),
    new THREE.MeshBasicMaterial({color: 0x0A3448, transparent: true, opacity: 0.16, side: THREE.BackSide, depthWrite: false}));
  glass.position.y = 4; world.add(glass);
  for (const z of zones) {
    if (z.k === 'mesa' || z.k === 'ramp') block(z, 0);
    else if (z.k === 'tfloor' || z.k === 'tramp') block(z, pit - 0.5);
    else if (z.k === 'bridge') block(z, z.bottom);
    else if (z.k === 'bay' || z.k === 'bayramp') reshapeBay.push(block(z, pit - 0.5));
    else if (z.k === 'trench') pitWalls(z, -pit + 0.5);
  }
  const [bx0, bx1, bz0, bz1] = layout.bay;
  bayWalls = pitWalls({x0: bx0, x1: bx1, z0: bz0, z1: bz1}, -pit + 0.5);
  // Orange marks the floor's edge wherever it drops away, so a drop reads from a distance.
  const bridges = zones.filter(z => z.k === 'bridge');
  for (const t of zones.filter(z => z.k === 'trench')) {
    const spans = bridges.filter(b => b.x0 < t.x1 && b.x1 > t.x0).sort((a, b) => a.z0 - b.z0);
    const pts = [];
    for (const x of [t.x0, t.x1]) {
      let from = t.z0;
      for (const b of spans) { pts.push([x, from, x, b.z0]); from = b.z1; }
      pts.push([x, from, x, t.z1]);
    }
    rim(pts);
  }
  bayWalls.add(rim([[bx0, bz0, bx0, bz1], [bx1, bz0, bx1, bz1], [bx0, bz1, bx1, bz1]], bayWalls.position));
  // A city of tower outlines around the arena, with a gap so it never crowds the walls, and a far skyline.
  const near = {solid: [], line: [], lit: []}, spread = Math.max(W, H) + 900;
  for (let placed = 0, tries = 0; placed < 260 && tries < 3000; tries++) {
    const x = (Math.random() - 0.5) * spread, z = (Math.random() - 0.5) * spread;
    if (Math.abs(x) < HW + 45 && Math.abs(z) < HH + 45) continue;
    const away = Math.max(Math.abs(x) - HW, Math.abs(z) - HH);
    tower(near, x, z, 12 + Math.random() * 26, 12 + Math.random() * 26, 20 + Math.random() ** 2 * (60 + away * 0.6), -20);
    placed += 1;
  }
  world.add(cityMesh(near, cityMats.near));
  const far = {solid: [], line: [], lit: []};
  for (let i = 0; i < 170; i++) {
    const a = Math.random() * Math.PI * 2, r = (spread / 2 + 150 + Math.random() * 420);
    tower(far, Math.cos(a) * r, Math.sin(a) * r, 24 + Math.random() * 50, 24 + Math.random() * 50, 60 + Math.random() ** 2 * 300, -60);
  }
  world.add(cityMesh(far, cityMats.far));
  bayLevel = -1;
  setBay(1);
}

// A box from `bottom` up to a zone's top, with a sloped top for ramps. Returns a function that reshapes it.
function block(z, bottom, lines = edgeMat) {
  const w = z.x1 - z.x0, d = z.z1 - z.z0, cx = (z.x0 + z.x1) / 2, cz = (z.z0 + z.z1) / 2;
  const geo = new THREE.BoxGeometry(w, 1, d);
  const mesh = new THREE.Mesh(geo, [side, side, gridMat(w / 16, d / 16), side, side, side]);
  const line = new THREE.LineSegments(new THREE.BufferGeometry(), lines);
  const raised = [];
  for (let i = 0; i < geo.attributes.position.count; i++) raised.push(geo.attributes.position.getY(i) > 0);
  const reshape = () => {
    const p = geo.attributes.position;
    for (let i = 0; i < p.count; i++) p.setY(i, raised[i] ? topAt(z, cx + p.getX(i), cz + p.getZ(i)) - 0.001 : bottom);
    p.needsUpdate = true; geo.computeBoundingSphere();
    line.geometry.dispose(); line.geometry = new THREE.EdgesGeometry(geo, 1);
  };
  mesh.position.set(cx, 0, cz); line.position.copy(mesh.position);
  world.add(mesh, line);
  reshape();
  return reshape;
}

function pitWalls(z, depth) {
  const m = new THREE.MeshStandardMaterial({color: 0x061019, metalness: 0.5, roughness: 0.6, side: THREE.BackSide});
  const box = new THREE.Mesh(new THREE.BoxGeometry(z.x1 - z.x0, depth, z.z1 - z.z0), [m, m, none, m, m, m]);
  box.position.set((z.x0 + z.x1) / 2, -depth / 2, (z.z0 + z.z1) / 2);
  world.add(box);
  return box;
}

// Lines at floor height, [x0, z0, x1, z1] each. `offset` places them inside a parent mesh instead.
function rim(segments, offset = null) {
  const pos = [];
  for (const [x0, z0, x1, z1] of segments) pos.push(x0, 0.15, z0, x1, 0.15, z1);
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  const line = new THREE.LineSegments(geo, warmEdge);
  if (offset) line.position.set(-offset.x, -offset.y, -offset.z);
  else world.add(line);
  return line;
}

function setBay(level) {
  if (Math.abs(level - bayLevel) < 1e-4 && reshapeBay.length && bayWalls.visible === level > 0.02) return;
  bayLevel = level;
  reshapeBay.forEach(f => f());
  bayWalls.visible = level > 0.02;
}

// Points on the ground or off it: (x, z) -> the height the bot's terrain would give, for the camera under bridges.
function ceilingAt(x, zz, y) {
  let c = Infinity;
  for (const z of layout.list) if (z.k === 'bridge' && x >= z.x0 && x < z.x1 && zz >= z.z0 && zz < z.z1 && z.bottom > y + 1) c = Math.min(c, z.bottom);
  return c;
}

// ---- bikes and walls ----
function bikeModel(color) {
  const g = new THREE.Group();
  const shell = new THREE.MeshStandardMaterial({color: 0x0B0F16, metalness: 0.8, roughness: 0.35});
  const neon = new THREE.MeshBasicMaterial({color});
  const body = new THREE.Mesh(new THREE.CapsuleGeometry(0.42, 2.0, 6, 14), shell);
  body.rotation.z = Math.PI / 2; body.position.y = 0.7; g.add(body);
  const stripe = new THREE.Mesh(new THREE.BoxGeometry(2.6, 0.08, 0.9), neon);
  stripe.position.y = 0.72; g.add(stripe);
  for (const x of [-1.05, 1.05]) {
    const wheel = new THREE.Mesh(new THREE.TorusGeometry(0.55, 0.13, 10, 28), neon);
    wheel.position.set(x, 0.62, 0); g.add(wheel);
    const hub = new THREE.Mesh(new THREE.CylinderGeometry(0.42, 0.42, 0.5, 20), shell);
    hub.rotation.x = Math.PI / 2; hub.position.set(x, 0.62, 0); g.add(hub);
  }
  const light = new THREE.PointLight(color, 6, 14, 1.6);
  light.position.y = 1; g.add(light);
  scene.add(g);
  return g;
}

function wallMesh(color) {
  const pos = new Float32Array(MAXPTS * 6), idx = [];
  for (let i = 0; i < MAXPTS - 1; i++) { const a = i * 2; idx.push(a, a + 1, a + 2, a + 1, a + 3, a + 2); }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(pos, 3).setUsage(THREE.DynamicDrawUsage));
  geo.setIndex(idx);
  const mesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({color, transparent: true, opacity: 0.34, side: THREE.DoubleSide, depthWrite: false}));
  const top = new Float32Array(MAXPTS * 3), tg = new THREE.BufferGeometry();
  tg.setAttribute('position', new THREE.BufferAttribute(top, 3).setUsage(THREE.DynamicDrawUsage));
  const line = new THREE.Line(tg, new THREE.LineBasicMaterial({color: 0xffffff}));
  mesh.frustumCulled = line.frustumCulled = false;
  scene.add(mesh, line);
  return {mesh, line, pos, top};
}

function setPoint(b, i, x, y, z) {
  const h = layout.wall;
  b.wall.pos.set([x, y, z, x, y + h, z], i * 6); b.wall.top.set([x, y + h, z], i * 3);
}

function addPoint(b, p) {
  if (b.n >= MAXPTS - 1) return;
  setPoint(b, b.n, p[0], p[1], p[2]);
  b.pts.push(p); b.n += 1;
}

function syncWall(b) {
  setPoint(b, b.n, b.x, b.y, b.z);      // the live end, at the bike
  b.wall.mesh.geometry.setDrawRange(0, b.n * 6);
  b.wall.line.geometry.setDrawRange(0, b.n + 1);
  b.wall.mesh.geometry.attributes.position.needsUpdate = true;
  b.wall.line.geometry.attributes.position.needsUpdate = true;
}

function clearRound() {
  if (round) for (const b of Object.values(round.riders)) { scene.remove(b.model, b.wall.mesh, b.wall.line); stopEngine(b); }
  round = null;
}

// ---- connection ----
function connect() {
  const scheme = location.protocol === 'https:' ? 'wss://' : 'ws://';
  const voice = new URLSearchParams(location.search).has('voice');
  socket = new WebSocket(scheme + location.host + '/lightcycle/ws' + (voice ? '?voice=1' : ''));
  socket.onmessage = event => receive(JSON.parse(event.data));
  socket.onclose = () => {
    fails += 1; lobby = null; clearRound(); ended = ''; show();
    setTimeout(connect, Math.min(10000, 500 * 2 ** fails));
  };
}

// ---- the connection readout (N, or ?net in the address): for finding out where lag comes from ----
const net = {on: new URLSearchParams(location.search).has('net'), frames: 0, fps: 0, since: 0, ping: null, queue: 0, sent: 0};
function showNet(nowMs) {
  net.frames += 1;
  if (nowMs - net.since < 1000) return;
  net.fps = Math.round(net.frames * 1000 / (nowMs - net.since)); net.frames = 0; net.since = nowMs;
  if (!net.on) return;
  send({t: 'ping', n: nowMs});
  text($('net'), `${net.fps} fps · ping ${net.ping === null ? '?' : net.ping + ' ms'} · bot queue ${net.queue}` +
    (round ? `\nupdates late ${Math.round(round.late * 1000)} ms · waiting ${Math.round(round.delay * 1000)} ms` : ''));
}
function setNet(on) { net.on = on; $('net').hidden = !on; }

function send(message) {
  if (socket && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
}

function receive(m) {
  const now = performance.now() / 1000;
  if (m.t === 'hello') {
    fails = 0; test = m.test; lines = m.lines; clips = new Set(m.voice); home = m.arena;
    if (!layout) buildArena(home);
    findVoice();
  } else if (m.t === 'lobby') {
    const was = lobby;
    lobby = m;
    if (!was || was.arena !== m.arena) entered();
    show();
  } else if (m.t === 'purse') {
    purse = m; show();
  } else if (m.t === 'paid') {
    paid = m.text; purse = null; delete $('challenge').dataset.asked; show();
  } else if (m.t === 'round') {
    startRound(m, now);
  } else if (m.t === 'clear') {
    clearRound(); ended = ''; buildArena(home); show();
  } else if (m.t === 'pong') {
    net.ping = Math.round(performance.now() - m.n); net.queue = m.q;
  } else if (m.t === 's' && round) {
    round.offset = Math.max(round.offset - 0.002, m.c - now);     // follows the bot's clock, never ahead of it
    // How late updates arrive compared with the quickest one: Wi-Fi and phones bunch them up, so the page waits a
    // little longer behind the bot there and stays smooth, while a wired or local connection keeps the short wait.
    round.late = Math.max(round.offset - (m.c - now), round.late * 0.99);
    round.snaps.push({c: m.c, bay: m.bay, r: new Map(m.r.map(s => [s[0], s]))});
    if (round.snaps.length > 40) round.snaps.shift();
    for (const [id, pts] of Object.entries(m.p)) if (round.riders[id]) round.riders[id].pending.push({c: m.c, pts});
  } else if ((m.t === 'out' || m.t === 'end') && round) {
    round.events.push(m);
  } else if (m.t === 'end') {
    ended = m.text; show();
  }
}

function startRound(m, now) {
  clearRound();
  ended = ''; paid = '';
  buildArena(m.arena);
  lesson.start();
  round = {riders: {}, snaps: [], events: [], offset: m.c - now, late: 0, delay: DELAY, counted: Math.ceil(-m.c) + 1, started: m.c >= 0};
  for (const r of m.riders) {
    const b = {id: r.id, name: r.name, color: COLORS[r.color], ci: r.color, bot: r.bot, alive: r.alive,
               model: bikeModel(COLORS[r.color]), wall: wallMesh(COLORS[r.color]), pts: [], n: 0, pending: [],
               x: r.s[1], y: r.s[2], z: r.s[3], h: r.s[4], speed: r.s[5], safe: !!r.s[6], air: !!r.s[7], lean: 0, pitch: 0};
    r.pts.forEach(p => addPoint(b, p));
    if (!b.alive) { b.model.visible = false; b.wall.mesh.visible = b.wall.line.visible = false; }
    round.riders[r.id] = b;
    engine(b);
  }
  round.snaps.push({c: m.c, bay: m.bay, r: new Map(m.riders.filter(r => r.alive).map(r => [r.id, r.s]))});
  setBay(m.bay);
  view.pos = null;
  if (document.activeElement) document.activeElement.blur();      // so the keys steer, and don't change a list
  show();
}

// ---- moving the round on to what the bot said, a moment behind it so movement is smooth ----
function advance(now) {
  if (!round) return null;
  const want = Math.min(MAXDELAY, DELAY + round.late * 1.2);
  round.delay += (want - round.delay) * (want > round.delay ? 0.05 : 0.005);      // slow to shrink, so it doesn't stutter
  const at = now + round.offset - round.delay;
  while (round.events.length && round.events[0].c <= at) apply(round.events.shift());
  const snaps = round.snaps;
  let i = snaps.length - 1;
  while (i > 0 && snaps[i].c > at) i--;
  // Past the newest update (one came late): carry on along the last two for a moment rather than stop dead.
  if (i === snaps.length - 1 && i > 0) i -= 1;
  const a = snaps[i], b = snaps[i + 1] || a;
  const k = b.c > a.c ? Math.min(1 + AHEAD / (b.c - a.c), Math.max(0, (at - a.c) / (b.c - a.c))) : 0;
  setBay(a.bay + (b.bay - a.bay) * Math.min(1, k));
  for (const bike of Object.values(round.riders)) {
    if (!bike.alive) continue;
    const s0 = a.r.get(bike.id), s1 = b.r.get(bike.id) || s0;
    if (!s0) continue;
    let dh = s1[4] - s0[4]; dh = Math.atan2(Math.sin(dh), Math.cos(dh));
    const ny = s0[2] + (s1[2] - s0[2]) * k;
    const wasAir = bike.air;
    bike.x = s0[1] + (s1[1] - s0[1]) * k; bike.z = s0[3] + (s1[3] - s0[3]) * k;
    bike.lean += ((dh / Math.max(0.001, b.c - a.c)) / 2 - bike.lean) * 0.15;
    bike.pitch += (Math.atan2((s1[2] - s0[2]) / Math.max(0.001, b.c - a.c), Math.max(1, s0[5])) - bike.pitch) * 0.2;
    bike.y = ny; bike.h = s0[4] + dh * k; bike.speed = s0[5]; bike.safe = !!s0[6]; bike.air = !!s0[7];
    if (wasAir && !bike.air) sounds.push({kind: 'land', x: bike.x, z: bike.z});
    while (bike.pending.length && bike.pending[0].c <= at) bike.pending.shift().pts.forEach(p => addPoint(bike, p));
  }
  countdown(at);
  return at;
}

function apply(ev) {
  if (ev.t === 'out') {
    const b = round.riders[ev.id];
    if (!b || !b.alive) return;
    b.pending.forEach(p => p.pts.forEach(q => addPoint(b, q))); b.pending = [];
    [b.x, b.y, b.z] = ev.at;
    b.alive = false;
    stopEngine(b);
    scene.remove(b.model, b.wall.mesh, b.wall.line);
    burst(b);
    sounds.push({kind: 'crash', x: b.x, z: b.z});
    if (b === myBike()) buzz([60, 40, 160]);
    announce(`${ev.cause === 'voice' ? 'voice' : ev.cause}.${COLOR_NAMES[b.ci]}`);
  } else if (ev.t === 'end') {
    ended = ev.text;
    if (ev.color !== null && ev.color !== undefined) announce(`win.${COLOR_NAMES[ev.color]}`, 1.2);
    else if (!Object.values(round.riders).some(b => b.alive)) announce('draw', 1.2);
    setTimeout(() => Object.values(round ? round.riders : {}).forEach(stopEngine), 600);
    show();
  }
}

function countdown(at) {
  if (round.started) return;
  const n = Math.ceil(-at);
  if (n < round.counted && n >= 0) {
    round.counted = n;
    sounds.push({kind: 'beep', go: n === 0});
    if (n > 0 && n <= 3) announce(`count.${3 - n}`, 0, true);
    if (n === 0) { announce('start'); round.started = true; }
  }
}

// ---- sparks ----
let sparks = [];
function burst(b) {
  if (calm) return;
  const n = 220, pos = new Float32Array(n * 3), vel = [];
  for (let k = 0; k < n; k++) {
    pos.set([b.x, b.y + 1, b.z], k * 3);
    vel.push(new THREE.Vector3(Math.random() - 0.5, Math.random() * 0.9, Math.random() - 0.5).multiplyScalar(26));
  }
  const geo = new THREE.BufferGeometry(); geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  const pts = new THREE.Points(geo, new THREE.PointsMaterial({color: b.color, size: 0.18, transparent: true}));
  scene.add(pts); sparks.push({pts, vel, born: performance.now(), floor: b.y});
}

// ---- sound, made in the browser with Web Audio ----
let audio = null, muted = false;
// ---- volume: music, game sounds and the announcer, each with its own slider, kept between visits ----
const vol = {music: 35, sfx: 100, voice: 100};
try { Object.assign(vol, JSON.parse(localStorage.getItem('lc-volume') || '{}')); } catch (e) { /* the defaults */ }
function setVolume(kind, value) {
  vol[kind] = Math.max(0, Math.min(100, value));
  try { localStorage.setItem('lc-volume', JSON.stringify(vol)); } catch (e) { /* not kept */ }
  if (audio && audio[kind]) audio[kind].gain.setTargetAtTime(vol[kind] / 100, audio.ctx.currentTime, 0.05);
}
function volumePanel() {
  for (const input of document.querySelectorAll('#volume input')) {
    input.value = String(vol[input.name]);
    input.oninput = () => setVolume(input.name, Number(input.value));
  }
  $('volbtn').onclick = () => {
    const open = $('volume').hidden;
    $('volume').hidden = !open; $('volbtn').setAttribute('aria-expanded', String(open));
    if (!open) $('volbtn').blur();
  };
}

try { muted = localStorage.getItem('lc-muted') === '1'; } catch (e) { /* sound stays on */ }
const sounds = [];

function initAudio() {
  if (audio) { if (audio.ctx.state === 'suspended') audio.ctx.resume(); return; }
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) return;
  const ctx = new Ctx(), master = ctx.createGain(), comp = ctx.createDynamicsCompressor();
  master.gain.value = muted ? 0 : 0.6;
  master.connect(comp); comp.connect(ctx.destination);
  const sfx = ctx.createGain(), voice = ctx.createGain();     // game sounds and recorded announcer lines
  sfx.gain.value = vol.sfx / 100; voice.gain.value = vol.voice / 100;
  sfx.connect(master); voice.connect(master);
  const noise = ctx.createBuffer(1, ctx.sampleRate * 1.5, ctx.sampleRate), data = noise.getChannelData(0);
  for (let i = 0; i < data.length; i++) data[i] = Math.random() * 2 - 1;
  audio = {ctx, master, sfx, voice, noise, clips: new Map()};
  if (round) Object.values(round.riders).forEach(b => b.alive && engine(b));
}
// Browsers only start sound after a click or key press on the page.
for (const ev of ['pointerdown', 'keydown']) addEventListener(ev, initAudio);

function setMuted(m) {
  muted = m;
  try { localStorage.setItem('lc-muted', m ? '1' : '0'); } catch (e) { /* not kept */ }
  $('mute').textContent = m ? 'Sound off' : 'Sound on';
  $('mute').setAttribute('aria-pressed', String(m));
  if (audio) audio.master.gain.setTargetAtTime(m ? 0 : 0.6, audio.ctx.currentTime, 0.05);
  if (m && window.speechSynthesis) speechSynthesis.cancel();
}

function engine(b) {
  if (!audio || b.sound || !b.alive) return;
  const {ctx, master} = audio, t = ctx.currentTime;
  const a = ctx.createOscillator(), o2 = ctx.createOscillator(), wob = ctx.createOscillator(), wobGain = ctx.createGain();
  const filter = ctx.createBiquadFilter(), gain = ctx.createGain(), pan = ctx.createStereoPanner();
  a.type = 'sawtooth'; o2.type = 'square'; o2.detune.value = 9;
  wob.frequency.value = 7 + b.ci * 1.3; wobGain.gain.value = 4;
  wob.connect(wobGain); wobGain.connect(a.frequency); wobGain.connect(o2.frequency);
  filter.type = 'lowpass'; filter.Q.value = 6;
  gain.gain.value = 0;
  a.connect(filter); o2.connect(filter); filter.connect(gain); gain.connect(pan); pan.connect(audio.sfx);
  for (const o of [a, o2, wob]) o.start(t);
  b.sound = {a, o2, wob, filter, gain, pan};
}

function stopEngine(b) {
  if (!audio || !b.sound) return;
  const t = audio.ctx.currentTime, s = b.sound;
  s.gain.gain.cancelScheduledValues(t); s.gain.gain.setTargetAtTime(0, t, 0.03);
  for (const o of [s.a, s.o2, s.wob]) o.stop(t + 0.3);
  b.sound = null;
}

function placeSound(x, z) {
  const me = followed();
  if (!me) return [0.6, 0];
  const dx = x - me.x, dz = z - me.z, d = Math.hypot(dx, dz);
  if (d < 0.5) return [1, 0];
  return [Math.max(0, 1 - d / 160) ** 1.5, (dx * -Math.sin(view.yaw) + dz * Math.cos(view.yaw)) / d];
}

function updateAudio() {
  if (!audio) return;
  const t = audio.ctx.currentTime, me = followed();
  for (const b of Object.values(round ? round.riders : {})) {
    if (!b.sound) continue;
    const pitch = 42 + b.speed * 2.1 + (b === me ? 0 : 4 * b.ci);
    const [vol, pan] = placeSound(b.x, b.z);
    b.sound.a.frequency.setTargetAtTime(pitch, t, 0.08);
    b.sound.o2.frequency.setTargetAtTime(pitch * 0.5, t, 0.08);
    b.sound.filter.frequency.setTargetAtTime(300 + b.speed * 45 + (b.air ? 600 : 0), t, 0.1);
    b.sound.gain.gain.setTargetAtTime(b === me ? 0.11 : 0.09 * vol, t, 0.1);
    b.sound.pan.pan.setTargetAtTime(b === me ? 0 : Math.max(-1, Math.min(1, pan)) * 0.8, t, 0.1);
  }
  while (sounds.length) play(sounds.shift(), t);
}

function tone(type, f0, f1, t, len, vol, pan = 0) {
  const {ctx, master} = audio, o = ctx.createOscillator(), g = ctx.createGain(), p = ctx.createStereoPanner();
  o.type = type; o.frequency.setValueAtTime(f0, t); o.frequency.exponentialRampToValueAtTime(f1, t + len);
  g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(vol, t + 0.01);
  g.gain.exponentialRampToValueAtTime(0.0001, t + len);
  p.pan.value = pan;
  o.connect(g); g.connect(p); p.connect(audio.sfx);
  o.start(t); o.stop(t + len + 0.05);
}

function play(ev, t) {
  const {ctx, master, noise} = audio;
  if (ev.kind === 'beep') { tone('sine', ev.go ? 880 : 440, ev.go ? 880 : 440, t, ev.go ? 0.6 : 0.18, 0.25); return; }
  const [vol, pan] = placeSound(ev.x, ev.z), p = Math.max(-1, Math.min(1, pan)) * 0.8;
  if (vol < 0.02) return;
  if (ev.kind === 'land') { tone('sine', 110, 38, t, 0.22, 0.4 * vol, p); return; }
  // A crash: a burst of noise closing down like an explosion, a low boom, and the bright falling "derez" shimmer.
  const src = ctx.createBufferSource(), f = ctx.createBiquadFilter(), g = ctx.createGain(), pn = ctx.createStereoPanner();
  src.buffer = noise; f.type = 'lowpass'; f.Q.value = 1;
  f.frequency.setValueAtTime(5000, t); f.frequency.exponentialRampToValueAtTime(150, t + 1.2);
  g.gain.setValueAtTime(0.9 * vol, t); g.gain.exponentialRampToValueAtTime(0.0001, t + 1.3);
  pn.pan.value = p;
  src.connect(f); f.connect(g); g.connect(pn); pn.connect(audio.sfx);
  src.start(t); src.stop(t + 1.4);
  tone('sine', 140, 32, t, 0.9, 0.9 * vol, p);
  tone('triangle', 1800, 90, t + 0.05, 0.9, 0.22 * vol, p);
  tone('square', 2400, 600, t + 0.05, 0.35, 0.05 * vol, p);
}

// ---- the announcer: the bot's recorded clips, or the browser's own voice for a line without one ----
let voice = null, voices = [], voiceBusyUntil = 0;
function rank(v) {
  const n = v.name;
  return (/Natural/.test(n) ? 8 : 0) + (/Online|Neural|Enhanced|Premium/.test(n) ? 3 : 0) + (/Google/.test(n) ? 1 : 0)
    + (/Guy|Andrew|Christopher|Eric|Roger|Steffan|Brian|Davis|Ryan|Thomas|Daniel|Male|Arthur|Oliver/.test(n) ? 2 : 0)
    + (/en-(US|GB)/.test(v.lang) ? 1 : 0);
}
function findVoice() {
  if (!window.speechSynthesis) return;
  voices = speechSynthesis.getVoices().filter(v => v.lang.startsWith('en')).sort((a, b) => rank(b) - rank(a));
  let saved = '';
  try { saved = localStorage.getItem('lc-voice') || ''; } catch (e) { /* not kept */ }
  voice = voices.find(v => v.name === saved) || voices[0] || null;
  $('voice').replaceChildren(...voices.map(v => new Option(v.name.replace(/^Microsoft /, '').replace(/ - .*/, ''), v.name, false, v === voice)));
  // The picker only matters while some lines have no recorded clip yet.
  $('voicebox').hidden = !voices.length || Object.keys(lines).every(k => clips.has(k));
}
if (window.speechSynthesis) speechSynthesis.onvoiceschanged = findVoice;

function announce(prefix, delay = 0, cut = false) {
  if (muted) return;
  const keys = Object.keys(lines).filter(k => k === prefix || k.startsWith(prefix + '.') && /\.\d+$/.test(k) && k.split('.').length === prefix.split('.').length + 1);
  if (!keys.length) return;
  const key = keys[Math.floor(Math.random() * keys.length)];
  if (clips.has(key) && audio) return playClip(key, delay, cut);
  if (!window.speechSynthesis) return;
  const u = new SpeechSynthesisUtterance(lines[key]);
  if (voice) u.voice = voice;
  u.rate = 1.05; u.volume = vol.voice / 100;
  try {
    if (cut) speechSynthesis.cancel();
    setTimeout(() => speechSynthesis.speak(u), delay * 1000);
  } catch (e) { /* no voice here: the game goes on without it */ }
}

async function playClip(key, delay, cut) {
  let buffer;
  try { buffer = await fetchClip(key); } catch (e) { return; }
  const {ctx, master} = audio, src = ctx.createBufferSource(), g = ctx.createGain();
  // Lines queue up rather than talk over each other, except the countdown, which keeps time.
  const t = Math.max(ctx.currentTime + delay, cut ? 0 : voiceBusyUntil);
  src.buffer = buffer; g.gain.value = 1.4;
  src.connect(g); g.connect(audio.voice); src.start(t);
  voiceBusyUntil = t + buffer.duration + 0.1;
}

// The countdown and start clips are fetched ahead of time so they keep time.
async function fetchClip(key) {
  if (audio.clips.has(key)) return audio.clips.get(key);
  const resp = await fetch(`/lightcycle/voice/${encodeURIComponent(key)}.wav`);
  if (!resp.ok) throw new Error('no clip');
  const buffer = await audio.ctx.decodeAudioData(await resp.arrayBuffer());
  audio.clips.set(key, buffer);
  return buffer;
}
function preload() {
  if (audio) for (const key of clips) if (/^(count|start)\./.test(key)) fetchClip(key).catch(() => {});
}
addEventListener('pointerdown', preload, {once: true});
addEventListener('keydown', preload, {once: true});

// ---- the panel ----
function text(node, value) { if (node.textContent !== value) node.textContent = value; }
const isMine = id => !!lobby && (id === lobby.me || (test && id === lobby.me + 'b'));
function myBike() { return round && lobby ? round.riders[lobby.me] : null; }
function followed() {
  const mine = myBike();
  if (mine && mine.alive) return mine;
  const alive = round ? Object.values(round.riders).filter(b => b.alive) : [];
  return alive.find(b => test && isMine(b.id)) || alive.find(b => !b.bot) || alive[0] || mine || null;
}

function show() {
  const ready = $('ready'), on = !!lobby && !!lobby.arena, riding = on && lobby.riding;
  const grace = on && lobby.grace !== null && lobby.grace !== undefined;
  const mine = myBike(), menu = !!lobby && !on && lobby.mode === 'menu';
  document.body.classList.toggle('riding', !!(riding && mine && mine.alive));
  stayAwake(!!riding);
  $('menu').hidden = !menu;
  $('map').hidden = menu;
  $('panel').hidden = !lobby || menu;
  ready.disabled = !on || riding || !!lobby.blocked || !!lobby.duel;
  ready.classList.toggle('on', on && lobby.ready && !riding);
  text(ready, riding ? 'Round running' : lobby && lobby.duel ? 'Challenge starting' : on && lobby.ready ? 'Cancel'
    : ended ? 'Ride again' : 'Ready');
  $('back').disabled = !!(riding && mine && mine.alive);
  text($('where'), on ? (lobby.server ? lobby.server + ', ' : '') + lobby.name : '');
  text($('note'), note(on, riding));
  text($('banner'), !lobby ? (fails > 4 ? 'Can\'t reach the bot.\nReload the page to log in again.' : fails ? 'Reconnecting…' : 'Connecting…')
    : grace && riding ? 'Rejoin the voice channel: ' + lobby.grace
    : riding ? banner() : on && lobby.starts !== null ? (lobby.duel ? 'Challenge starts in ' : 'Starting in ') + lobby.starts
    : paid ? ended + '\n' + paid : ended);
  const bots = on && lobby.practice && !lobby.solo && lobby.arena !== 'practice';
  $('practice').hidden = !(bots || (on && test && lobby.practice && !lobby.solo));
  $('bots').closest('label').hidden = !bots;
  $('secondrow').hidden = !test || touch;
  $('bots').disabled = $('second').disabled = !on || riding;
  if (on) { $('bots').value = String(lobby.bots); $('second').checked = lobby.second; }
  showMenu();
  showChallenge(on, riding);
  people(on);
  arenas();
  lesson.show();
}

function showMenu() {
  if (!lobby) return;
  const voice = lobby.voice;
  $('ridevoice').disabled = !voice;
  text($('voicetext'), test ? 'Race other tabs on this computer.' : voice ? `Race everyone in ${voice}.`
    : 'Join a voice channel in Discord to race other members.');
  $('ridechallenge').disabled = !voice || test;
  text($('challengetext'), test ? 'Needs Discord login: use the link below.' : voice
    ? `Ride one on one for Cipher Shards with someone in ${voice}.` : 'Join a voice channel in Discord to challenge someone.');
  $('testnote').hidden = !test;
}

function showChallenge(on, riding) {
  const box = $('challenge');
  box.hidden = !on || test || lobby.practice || !lobby.seat;
  if (box.hidden) return;
  if (!purse && !box.dataset.asked) { box.dataset.asked = '1'; send({t: 'purse'}); }
  const names = Object.fromEntries(lobby.people.map(p => [p.id, p.name]));
  const key = JSON.stringify([lobby.offers, lobby.duel]);
  if ($('offers').dataset.key !== key) {        // rebuilding would take the focus off a button
    $('offers').dataset.key = key;
    $('offers').replaceChildren(...lobby.offers.map(o => {
      const card = document.createElement('div'), line = document.createElement('p'), pair = document.createElement('div');
      card.className = 'offer'; pair.className = 'pair';
      line.textContent = `${names[o.from] || 'Someone'} challenges you for ${o.amount} Cipher Shards.`;
      for (const [label, yes] of [['Accept', true], ['Decline', false]]) {
        const b = document.createElement('button');
        b.type = 'button'; b.className = yes ? 'act' : 'act plain'; b.textContent = label;
        b.onclick = () => { send({t: 'answer', from: o.from, yes}); purse = null; delete box.dataset.asked; };
        pair.append(b);
      }
      card.append(line, pair);
      return card;
    }));
  }
  const rivals = lobby.people.filter(p => p.id !== lobby.me);
  const rkey = JSON.stringify(rivals.map(p => [p.id, p.name]));
  if ($('rival').dataset.key !== rkey) {
    $('rival').dataset.key = rkey;
    const was = $('rival').value;
    $('rival').replaceChildren(...rivals.map(p => new Option(p.name, p.id, false, p.id === was)));
  }
  const out = lobby.offer, busy = riding || !!lobby.duel;
  $('dare').hidden = !!out || busy;
  $('dare').querySelector('button').disabled = !rivals.length || (purse && !purse.on);
  $('sentdare').hidden = !out;
  if (out) text($('sentdare'), `Waiting for ${names[out.to] || 'them'} to answer your ${out.amount} Cipher Shard challenge…`);
  text($('purse'), !purse ? '' : !purse.on ? 'Challenges are off on this server.'
    : !rivals.length ? 'Nobody else here has the game open yet.'
    : `You have ${purse.have} Cipher Shards and can ride for ${purse.room} more today.`);
  if (wantChallenge && rivals.length) { wantChallenge = false; $('stake').focus(); }
}

let bannerText = '';
function banner() { return bannerText; }

function note(on, riding) {
  if (!lobby) return '';
  if (!on) return lobby.mode === 'watch' ? 'No rounds to watch right now.' : '';
  if (lobby.notice) return lobby.notice;
  if (riding) {
    const own = myBike();
    if (own && !own.alive) return lobby.solo ? '' : 'You\'re out. The round goes on until one bike is left.';
    return own ? '' : 'You\'re watching this round.';
  }
  if (lobby.blocked && lobby.seat) return lobby.blocked;
  if (!lobby.seat) return 'You\'re watching.';
  if (lobby.solo) return ended ? '' : 'Press Ready to start the tutorial.';
  if (!lobby.ready) return '';
  const riders = lobby.people.filter(p => p.color !== null).length + lobby.bots;
  if (riders >= lobby.min) return '';
  return test ? 'Add a second player or open another tab.' : 'Waiting for another rider to get ready.';
}

function people(on) {
  $('people').closest('section').hidden = !on || lobby.solo;
  $('people').replaceChildren(...(on ? lobby.people : []).map(p => {
    const row = document.createElement('li'), mark = document.createElement('i');
    const name = document.createElement('span'), state = document.createElement('span');
    if (p.color !== null) mark.style.background = hex(COLORS[p.color]);
    name.className = 'name';
    name.textContent = p.name + (isMine(p.id) ? ' (you)' : '');
    state.className = 'state';
    state.textContent = p.grace !== null ? 'left voice, ' + p.grace + ' s' : p.riding ? 'riding'
      : lobby.riding ? (p.color !== null ? 'out' : 'watching') : p.color !== null ? 'ready'
      : p.wins ? p.wins + (p.wins === 1 ? ' win' : ' wins') : '';
    row.append(mark, name, state);
    return row;
  }));
}

function arenas() {
  const list = lobby && lobby.arenas ? lobby.arenas.filter(a => a.riding || lobby.mode === 'watch') : [];
  $('watching').hidden = !list.length;
  const key = JSON.stringify([list, lobby && lobby.arena]);
  if ($('arenas').dataset.key === key) return;        // rebuilding would take the focus off a button
  $('arenas').dataset.key = key;
  $('arenas').replaceChildren(...list.map(a => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = a.name + (a.riding ? ', riding now' : '');
    button.setAttribute('aria-pressed', String(a.id === lobby.arena));
    button.onclick = () => send({t: 'watch', id: a.id});
    return button;
  }));
}

// A new arena: the tutorial starts by itself, and a challenge opens its form.
function entered() {
  purse = null; paid = ''; ended = '';
  delete $('challenge').dataset.asked;
  lesson.reset();
  if (lobby.solo && lobby.seat && !lobby.ready && !lobby.riding) send({t: 'ready', on: true});
}

// ---- the tutorial: steps that move on as the rider does each thing ----
const lesson = {
  step: 0, held: 0, left: 0, right: 0, timer: 0, steps: [
    ['The countdown runs, then your bike rolls out on its own.', () => false],
    [() => touch ? 'On a touchscreen your bike always rides at full speed. Hold the left and right buttons at the bottom to steer.'
                 : 'Hold W (or the up arrow) to speed up. Let go and the bike eases back to cruising speed.', l => l.held > 1],
    [() => touch ? 'Steer left and right with the buttons.' : 'Steer with A and D (or the left and right arrows).',
     l => l.left > 0.3 && l.right > 0.3],
    ['Ride up the ramp out of the launch bay. While you\'re in it your bike flashes and nothing can hurt it.',
     () => { const b = myBike(); return b && !b.safe; }],
    ['Your bike leaves a light wall. Hit a wall, the arena\'s edge or the side of a raised block and you\'re derezzed.',
     l => l.timer > 6],
    ['Ramps lead up onto the mesas. Drop into the trenches and ride under the bridges, or over them.', l => l.timer > 14],
    ['That\'s everything. Ride as long as you like: the tutorial ends when you crash.', () => false],
  ],
  reset() { this.step = 0; this.held = this.left = this.right = this.timer = 0; },
  start() { this.reset(); },
  tick(dt, at) {
    if (!lobby || !lobby.solo || !round || !lobby.riding) return;
    if (this.step === 0 && at !== null && at >= 0) this.step = 1;
    if (this.step === 0) return;
    if (keys.KeyW || keys.ArrowUp || touch) this.held += dt;
    if (keys.KeyA || keys.ArrowLeft || keys.padL) this.left += dt;
    if (keys.KeyD || keys.ArrowRight || keys.padR) this.right += dt;
    if (this.step >= 4) this.timer += dt;
    if (this.step < this.steps.length - 1 && this.steps[this.step][1](this)) { this.step += 1; this.show(); }
  },
  show() {
    const on = !!lobby && lobby.solo && !!lobby.arena;
    $('lesson').hidden = !on || (!lobby.riding && !ended);
    if ($('lesson').hidden) return;
    const done = !lobby.riding && ended;
    text($('stepcount'), done ? 'Tutorial done' : `Step ${Math.max(1, this.step)} of ${this.steps.length - 1}`);
    const say = this.steps[this.step][0];
    text($('steptext'), done ? 'Next, try a bot game from the menu, or press Ride again.' : typeof say === 'function' ? say() : say);
  },
};

// ---- input ----
const keys = {};
let sent = ['', ''];
function sendControls() {
  const second = test && lobby && lobby.second;
  const left = second ? keys.KeyA : keys.KeyA || keys.ArrowLeft, right = second ? keys.KeyD : keys.KeyD || keys.ArrowRight;
  const players = [[(right || keys.padR ? 1 : 0) - (left || keys.padL ? 1 : 0), second ? keys.KeyW : keys.KeyW || keys.ArrowUp || touch]];
  if (second) players.push([(keys.ArrowRight ? 1 : 0) - (keys.ArrowLeft ? 1 : 0), !!keys.ArrowUp]);
  players.forEach(([s, g], p) => {
    const msg = JSON.stringify({t: 'in', s, g: g ? 1 : 0, p});
    if (msg !== sent[p]) { sent[p] = msg; if (socket && socket.readyState === WebSocket.OPEN) socket.send(msg); }
  });
}
function toggleReady() { if (!$('ready').disabled) send({t: 'ready', on: !lobby.ready}); }

for (let i = 0; i < 8; i++) $('bots').add(new Option(String(i), String(i)));
$('ready').onclick = toggleReady;
$('bots').onchange = function () { send({t: 'bots', n: Number(this.value)}); };
$('second').onchange = function () { send({t: 'second', on: this.checked}); };
$('mute').onclick = () => { initAudio(); setMuted(!muted); $('mute').blur(); };
for (const b of document.querySelectorAll('#modes button')) {
  b.onclick = () => {
    if (b.dataset.href) { location.href = b.dataset.href + location.search; return; }   // race mode has its own page
    initAudio(); wantChallenge = !!b.dataset.challenge; send({t: 'mode', m: b.dataset.mode});
  };
}
$('back').onclick = () => send({t: 'mode', m: 'menu'});
$('dare').onsubmit = e => {
  e.preventDefault();
  const n = Math.floor(Number($('stake').value));
  if ($('rival').value && n > 0) { send({t: 'challenge', to: $('rival').value, n}); purse = null; delete $('challenge').dataset.asked; }
};
$('voice').onchange = () => {
  voice = voices.find(v => v.name === $('voice').value) || voice;
  try { localStorage.setItem('lc-voice', voice.name); } catch (e) { /* not kept */ }
  $('voice').blur();
};
setMuted(muted);
volumePanel();

const STEER_KEYS = ['KeyW', 'KeyA', 'KeyD', 'ArrowUp', 'ArrowLeft', 'ArrowRight'];
addEventListener('keydown', e => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const control = e.target.closest && e.target.closest('button,select,input,a');
  const riding = lobby && lobby.riding;
  if (e.code === 'Space' && !control && lobby && lobby.arena) { e.preventDefault(); if (!e.repeat) toggleReady(); return; }
  if (e.code === 'KeyM' && !e.repeat && !control) { setMuted(!muted); return; }
  if (e.code === 'KeyN' && !e.repeat && !control) { setNet(!net.on); return; }
  if (e.code === 'Escape' && lobby && lobby.arena && !$('back').disabled) { send({t: 'mode', m: 'menu'}); return; }
  if (!STEER_KEYS.includes(e.code) || (control && !riding)) return;
  e.preventDefault();
  keys[e.code] = true; sendControls();
});
addEventListener('keyup', e => { if (keys[e.code]) { keys[e.code] = false; sendControls(); } });
addEventListener('blur', () => { for (const k in keys) keys[k] = false; sendControls(); });
for (const [sel, k] of [['#pads .l', 'padL'], ['#pads .r', 'padR']]) {
  const b = document.querySelector(sel);
  b.addEventListener('contextmenu', e => e.preventDefault());      // a long press would open the copy menu
  b.addEventListener('pointerdown', e => { keys[k] = true; b.setPointerCapture(e.pointerId); sendControls(); });
  for (const ev of ['pointerup', 'pointercancel']) b.addEventListener(ev, () => { keys[k] = false; sendControls(); });
}

// ---- drawing ----
const view = {yaw: -Math.PI / 2, pos: null};
const map = $('map'), mg = map.getContext('2d');
function resize() {
  renderer.setPixelRatio(Math.min(touch ? 1.5 : 2, devicePixelRatio));     // phones keep their frame rate
  renderer.setSize(innerWidth, innerHeight, false);
  composer.setSize(innerWidth, innerHeight);
  camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix();
  map.width = map.clientWidth * 2; map.height = map.clientHeight * 2;
}
addEventListener('resize', resize); resize(); useTouch(); setNet(net.on);
// A portrait phone gets a taller view, so the arena ahead is as wide as it is on a landscape screen.
const fit = fov => {
  const a = camera.aspect, wide = 1.25;
  if (a >= wide) return fov;
  const half = Math.atan(Math.tan(fov * Math.PI / 360) * wide);
  return Math.min(110, Math.atan(Math.tan(half) / a) * 360 / Math.PI);
};
$('full').onclick = () => {
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  else document.documentElement.requestFullscreen({navigationUI: 'hide'}).catch(() => {});
  $('full').blur();
};
document.addEventListener('fullscreenchange', () => { text($('full'), document.fullscreenElement ? 'Exit full screen' : 'Full screen'); });
// Keep a phone's screen awake while a round runs: steering by the pads alone doesn't count as activity.
let wake = null;
async function stayAwake(on) {
  if (on && !wake && navigator.wakeLock) {
    try { wake = await navigator.wakeLock.request('screen'); wake.addEventListener('release', () => { wake = null; }); } catch (e) { /* not allowed now */ }
  } else if (!on && wake) { wake.release().catch(() => {}); wake = null; }
}
const angleTo = (a, b, k) => { let d = b - a; d = Math.atan2(Math.sin(d), Math.cos(d)); return a + d * k; };

let last = performance.now();
function frame(nowMs) {
  requestAnimationFrame(frame);
  const dt = Math.min(0.25, (nowMs - last) / 1000); last = nowMs;      // a slow frame still catches the camera up
  const at = advance(nowMs / 1000);
  showNet(nowMs);
  for (const b of Object.values(round ? round.riders : {})) {
    if (!b.alive) continue;
    b.model.position.set(b.x, b.y, b.z);
    b.model.rotation.set(0, -b.h, 0);
    b.model.rotateZ(b.pitch);
    if (!calm) b.model.rotateX(Math.max(-1, Math.min(1, b.lean)) * 0.35);
    b.model.visible = !(b.safe && !calm && Math.floor(nowMs / 110) % 2 === 0);      // shielded bikes flash
    b.wall.mesh.material.opacity = b.safe ? 0.12 + 0.1 * Math.sin(nowMs / 90) : 0.34;
    syncWall(b);
  }
  for (const s of sparks) {
    const age = (nowMs - s.born) / 1000, p = s.pts.geometry.attributes.position;
    for (let k = 0; k < s.vel.length; k++) { s.vel[k].y -= 30 * dt; p.setXYZ(k, p.getX(k) + s.vel[k].x * dt, Math.max(s.floor, p.getY(k) + s.vel[k].y * dt), p.getZ(k) + s.vel[k].z * dt); }
    p.needsUpdate = true; s.pts.material.opacity = Math.max(0, 1 - age / 1.4);
    if (age > 1.4) scene.remove(s.pts);
  }
  sparks = sparks.filter(s => nowMs - s.born < 1400);
  const next = at === null ? '' : at < 0 ? String(Math.ceil(-at)) : at < 0.7 ? 'Go!' : '';
  if (next !== bannerText) { bannerText = next; show(); }
  lesson.tick(dt, at);
  placeCamera(dt, nowMs);
  updateAudio();
  composer.render();
  drawMap();
  hudStats();
}

function placeCamera(dt, nowMs) {
  const me = layout && followed();
  if (!me) {        // no round: a slow pass over the arena
    const a = nowMs / 12000, still = fit(72);
    if (Math.abs(camera.fov - still) > 0.05) { camera.fov = still; camera.updateProjectionMatrix(); }
    camera.position.set(Math.cos(a) * 190, 60, Math.sin(a) * 130); camera.lookAt(0, 0, 0); return;
  }
  view.yaw = angleTo(view.yaw, me.h, 1 - Math.exp(-dt * 7));
  const fx = Math.cos(view.yaw), fz = Math.sin(view.yaw);
  const want = new THREE.Vector3(me.x - fx * 10, me.y + 4.4, me.z - fz * 10);
  want.y = Math.min(want.y, ceilingAt(want.x, want.z, me.y) - 0.6, ceilingAt(me.x, me.z, me.y) - 0.6);   // under bridges
  if (!view.pos) view.pos = want.clone();
  view.pos.lerp(want, 1 - Math.exp(-dt * 10));
  camera.position.copy(view.pos);
  camera.lookAt(me.x + fx * 8, me.y + 1, me.z + fz * 8);
  const fov = fit(70 + (me.speed - CRUISE) / (TOP - CRUISE) * (calm ? 0 : 12));
  if (Math.abs(camera.fov - fov) > 0.05) { camera.fov = fov; camera.updateProjectionMatrix(); }
}

function drawMap() {
  const w = map.width, h = map.height;
  mg.clearRect(0, 0, w, h);
  if (!layout) return;
  const sx = w / layout.w, sz = h / layout.h, X = x => (x + layout.w / 2) * sx, Z = z => (z + layout.h / 2) * sz;
  const fills = {mesa: '#1D4B6B', ramp: '#123248', trench: '#000000', bridge: '#4A3416',
                 bay: bayLevel > 0 ? '#000000' : '', bayramp: bayLevel > 0 ? '#08141E' : ''};
  for (const z of layout.list) {
    if (!fills[z.k]) continue;
    mg.fillStyle = fills[z.k]; mg.fillRect(X(z.x0), Z(z.z0), (z.x1 - z.x0) * sx, (z.z1 - z.z0) * sz);
  }
  if (!round) return;
  mg.lineWidth = 3; mg.lineJoin = 'round';
  const me = followed();
  for (const b of Object.values(round.riders)) if (b.alive) {
    mg.strokeStyle = hex(b.color);
    mg.beginPath();
    for (const p of b.pts) mg.lineTo(X(p[0]), Z(p[2]));
    mg.lineTo(X(b.x), Z(b.z));
    mg.stroke();
    mg.fillStyle = '#fff'; mg.beginPath(); mg.arc(X(b.x), Z(b.z), b === me ? 6 : 4, 0, 7); mg.fill();
  }
}

function hudStats() {
  const bikes = round ? Object.values(round.riders) : [];
  text($('left'), round && !(lobby && lobby.solo) ? bikes.filter(b => b.alive).length + ' riders left' : '');
  const me = followed();
  $('speed').hidden = !me;
  if (me) document.querySelector('#speed i').style.width = (me.speed / TOP * 100).toFixed(1) + '%';
}

show();
connect();
requestAnimationFrame(frame);
