// Light cycles race mode. The bot runs the race: the course, the hunters, light walls, bumps and captures. This page
// draws what the bot sends a moment behind it, plays the sounds and sends the keys.
import * as THREE from 'three';
import {EffectComposer} from 'three/addons/postprocessing/EffectComposer.js';
import {RenderPass} from 'three/addons/postprocessing/RenderPass.js';
import {UnrealBloomPass} from 'three/addons/postprocessing/UnrealBloomPass.js';
import {OutputPass} from 'three/addons/postprocessing/OutputPass.js';
import {mergeGeometries} from 'three/addons/utils/BufferGeometryUtils.js';

const COLORS = [0x4DE3FF, 0xFF8A1F, 0x5BFF9C, 0xFF5FD2, 0xFFE14D, 0xFF5548, 0xA78BFF, 0xF2F6FF];
const HUNT = 0xFF3B4E;
const W = 34, HALF = W / 2;                 // course width; u is the distance across it from the middle line
const CRUISE = 24, TOP = 46, DECK = 6, PIT = -5;
const GRAB_R = 3.6, WALL = 1.7, WALL_LIFE = 6, MAX_PIECES = 400;
const DELAY = 0.1, MAXDELAY = 0.4, AHEAD = 0.15;
const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
// Touch play: full speed, steer with the pads. On from the start on phones, or from the first touch on a
// touchscreen laptop, whose main pointer is still the mouse.
let touch = matchMedia('(pointer: coarse)').matches;
const buzz = ms => { if (touch && navigator.vibrate) try { navigator.vibrate(ms); } catch (e) { /* no haptics */ } };
const $ = id => document.getElementById(id);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const pick = list => list[Math.floor(Math.random() * list.length)];

// ---- the course: a gently winding road along +z, built from pieces as you ride ----
const centre = z => 34 * Math.sin(z / 210) + 14 * Math.sin(z / 97 + 1);
const slope = z => 34 / 210 * Math.cos(z / 210) + 14 / 97 * Math.cos(z / 97 + 1);
const ramp = (z, a, ha, b, hb) => ha + (hb - ha) * clamp((z - a) / (b - a), 0, 1);
// Each piece has `surfaces(z, u)`: what is solid there, as [top, bottom] pairs.
const KINDS = {
  flat: {len: () => 50 + Math.random() * 50, surfaces: () => [[0, -1]]},
  climb: {len: () => 120, surfaces(p, z) {      // up a ramp onto a raised deck, along it, and down again
    const s = z - p.z0;
    return [[s < 30 ? ramp(s, 0, 0, 30, DECK) : s < 90 ? DECK : ramp(s, 90, DECK, 120, 0), -1]];
  }},
  jump: {len: () => 70, surfaces(p, z) {        // a kicker that throws you into the air
    const s = z - p.z0;
    return [[s >= 20 && s < 40 ? ramp(s, 20, 0, 40, 3.5) : 0, -1]];
  }},
  overpass: {len: () => 130, surfaces(p, z, u) {    // one side climbs to a deck that ends in a drop; the other stays low
    const s = z - p.z0, high = p.side * u > 0;
    if (!high || s < 10 || s >= 120) return [[0, -1]];
    if (s < 45) return [[ramp(s, 10, 0, 45, DECK), -1]];
    return [[DECK, DECK - 0.8], [0, -1]];          // a deck you can ride on, or under
  }},
  dip: {len: () => 110, surfaces(p, z) {        // down into a covered tunnel and back up
    const s = z - p.z0;
    const floor = [s < 25 ? ramp(s, 0, 0, 25, PIT) : s < 85 ? PIT : ramp(s, 85, PIT, 110, 0), -1];
    return s >= 25 && s < 85 ? [[0, -0.6], floor] : [floor];      // the roof is solid: ride over it or dive under
  }},
  tunnel: {len: () => 90, surfaces: () => [[0, -1]]},
};
let pieces = [];
function pieceAt(z) {
  for (const p of pieces) if (z >= p.z0 && z < p.z1) return p;
  return null;
}
function surfaces(z, u) {
  const p = pieceAt(z);
  return p ? KINDS[p.kind].surfaces(p, z, u) : [[0, -1]];
}
// The surface to ride on at height y, and whether something solid is in the way.
function ground(z, u, y) {
  let support = -Infinity, blocked = false;
  for (const [top, bottom] of surfaces(z, u)) {
    if (top <= y + STEP_UP) support = Math.max(support, top);
    else if (bottom < y + BIKE_H) blocked = true;
  }
  return {support, blocked};
}
// The lowest thing overhead, for keeping the camera under decks and tunnel roofs.
function ceiling(z, u, y) {
  let c = Infinity;
  for (const [top, bottom] of surfaces(z, u)) if (bottom > y + 1) c = Math.min(c, bottom);
  const p = pieceAt(z);
  if (p && p.kind === 'tunnel' && z > p.z0 + 10 && z < p.z1 - 10) c = Math.min(c, 7);
  if (p && p.kind === 'dip' && z > p.z0 + 25 && z < p.z0 + 85) c = Math.min(c, 0);
  return c;
}

// ---- scene ----
const canvas = $('view');
const renderer = new THREE.WebGLRenderer({canvas, antialias: true, powerPreference: 'high-performance'});
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x02040A);
scene.fog = new THREE.FogExp2(0x02040A, 0.0045);
const camera = new THREE.PerspectiveCamera(72, 1, 0.1, 1400);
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
const gridTex = new THREE.CanvasTexture(tile);
gridTex.wrapS = gridTex.wrapT = THREE.RepeatWrapping;
gridTex.anisotropy = renderer.capabilities.getMaxAnisotropy(); gridTex.colorSpace = THREE.SRGBColorSpace;
const floorMat = new THREE.MeshBasicMaterial({map: gridTex, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 4,
                                              side: THREE.DoubleSide});
const sideMat = new THREE.MeshStandardMaterial({color: 0x08111C, metalness: 0.6, roughness: 0.5, side: THREE.DoubleSide});
const roofMat = new THREE.MeshStandardMaterial({color: 0x050B13, metalness: 0.5, roughness: 0.6, side: THREE.DoubleSide});
const edgeMat = new THREE.LineBasicMaterial({color: 0x4DE3FF});
const wallLook = {
  bounce: {glass: new THREE.MeshBasicMaterial({color: 0x5A0A16, transparent: true, opacity: 0.28, side: THREE.DoubleSide, depthWrite: false}),
           edge: new THREE.LineBasicMaterial({color: 0xFF3B4E})},
  crash: {glass: new THREE.MeshBasicMaterial({color: 0x1C9FD8, transparent: true, opacity: 0.34, side: THREE.DoubleSide, depthWrite: false}),
          edge: new THREE.LineBasicMaterial({color: 0xB8FBFF})},
};
const warmEdge = new THREE.LineBasicMaterial({color: 0xFF8A1F});
const P = (z, u, y) => new THREE.Vector3(centre(z) + u, y, z);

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
const CHUNK = 200, chunks = new Map();
function cityChunk(k) {
  const out = {solid: [], line: [], lit: []};
  for (const s of [-1, 1]) for (let i = 0; i < 12; i++) {
    const z = k * CHUNK + Math.random() * CHUNK, u = s * (HALF + 34 + Math.random() ** 1.5 * 170);
    tower(out, centre(z) + u, z, 10 + Math.random() * 22, 10 + Math.random() * 22, 18 + Math.random() ** 2 * 140, -30);
  }
  const g = cityMesh(out, cityMats.near);
  scene.add(g);
  return g;
}
function keepCity(z) {
  const lo = Math.floor((z - 250) / CHUNK), hi = Math.floor((z + 1000) / CHUNK);
  for (let k = lo; k <= hi; k++) if (!chunks.has(k)) chunks.set(k, cityChunk(k));
  for (const [k, g] of chunks) {
    if (k >= lo - 1 && k <= hi) continue;
    g.traverse(o => { if (o.geometry) o.geometry.dispose(); });
    scene.remove(g); chunks.delete(k);
  }
}
const skyline = (() => {
  const out = {solid: [], line: [], lit: []};
  for (let i = 0; i < 170; i++) {
    const a = Math.random() * Math.PI * 2, r = 520 + Math.random() * 420;
    tower(out, Math.cos(a) * r, Math.sin(a) * r, 24 + Math.random() * 50, 24 + Math.random() * 50, 60 + Math.random() ** 2 * 300, -60);
  }
  const g = cityMesh(out, cityMats.far);
  scene.add(g);
  return g;
})();

// A strip of quads along z: `at(z)` gives the two edge points at each step.
function strip(z0, z1, at, mat, uv = true) {
  const pos = [], uvs = [], idx = [];
  const n = Math.max(1, Math.ceil((z1 - z0) / 2));
  for (let i = 0; i <= n; i++) {
    const z = z0 + (z1 - z0) * i / n, [a, b] = at(z);
    pos.push(a.x, a.y, a.z, b.x, b.y, b.z);
    uvs.push(0, z / 16, a.distanceTo(b) / 16, z / 16);
    if (i) { const k = (i - 1) * 2; idx.push(k, k + 1, k + 2, k + 1, k + 3, k + 2); }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  if (uv) geo.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2));
  geo.setIndex(idx);
  if (!uv) geo.computeVertexNormals();
  return new THREE.Mesh(geo, mat);
}
function quad(a, b, c, d, mat = sideMat) {
  const geo = new THREE.BufferGeometry().setFromPoints([a, b, c, d]);
  geo.setIndex([0, 1, 2, 0, 2, 3]); geo.computeVertexNormals();
  return new THREE.Mesh(geo, mat);
}
function line(z0, z1, at, mat) {
  const pts = [], n = Math.max(1, Math.ceil((z1 - z0) / 2));
  for (let i = 0; i <= n; i++) pts.push(at(z0 + (z1 - z0) * i / n));
  return new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), mat);
}

// The meshes for one piece: its floor, the sides of anything raised, the course walls, roofs and edge lines.
function buildPiece(p) {
  // The road surface: on a dip it is the tunnel floor under the roof, elsewhere the highest thing there.
  const g = new THREE.Group(), {z0, z1} = p, top = (z, u) => { const sp = surfaces(z, u); return sp[p.kind === 'dip' ? sp.length - 1 : 0][0]; };
  const lanes = p.kind === 'overpass' ? [[-HALF, 0], [0, HALF]] : [[-HALF, HALF]];
  for (const [a, b] of lanes) {
    const mid = (a + b) / 2;
    // The deck ends in a sheer drop, so its lane is drawn in parts: one strip would slope down to the road
    // and look like a wall you could ride through.
    const parts = p.kind === 'overpass' && p.side * mid > 0 ? [[z0, z0 + 10], [z0 + 10, z0 + 119.99], [z0 + 120, z1]] : [[z0, z1]];
    for (const [c, d] of parts) {
      g.add(strip(c, d, z => [P(z, a, top(z, mid)), P(z, b, top(z, mid))], floorMat));
      for (const u of [a, b]) if (Math.abs(u) < HALF) g.add(line(c, d, z => P(z, u, top(z, mid) + 0.04), edgeMat));
    }
  }
  if (p.kind === 'overpass') {          // the low road under the deck, and the deck's inner side
    const u = p.side * HALF / 2, d0 = z0 + 45, d1 = z0 + 120;
    g.add(strip(d0, d1, z => [P(z, 0, 0), P(z, p.side * HALF, 0)], floorMat));
    g.add(strip(z0 + 10, d1, z => [P(z, 0, z < d0 ? -1 : DECK - 0.8), P(z, 0, top(z, u))], sideMat, false));
    g.add(line(z0 + 10, d1, z => P(z, 0, top(z, u) + 0.05), warmEdge));
    const end = new THREE.BufferGeometry().setFromPoints([P(d1, 0, DECK + 0.05), P(d1, p.side * HALF, DECK + 0.05)]);
    g.add(new THREE.Line(end, warmEdge));
    g.add(quad(P(d1, 0, DECK - 0.8), P(d1, p.side * HALF, DECK - 0.8), P(d1, p.side * HALF, DECK), P(d1, 0, DECK)));
    g.add(quad(P(d0, 0, 0), P(d0, p.side * HALF, 0), P(d0, p.side * HALF, DECK - 0.8), P(d0, 0, DECK - 0.8)));   // back of the ramp
  }
  if (p.kind === 'jump') {
    const lip = new THREE.BufferGeometry().setFromPoints([P(z0 + 40, -HALF, 3.55), P(z0 + 40, HALF, 3.55)]);
    g.add(new THREE.Line(lip, warmEdge));
  }
  if (p.kind === 'dip') {               // the tunnel roof is the ground level, so the hole reads as one
    g.add(strip(z0 + 25, z0 + 85, z => [P(z, -HALF, 0), P(z, HALF, 0)], roofMat, false));
    g.add(strip(z0 + 25, z0 + 85, z => [P(z, -HALF, -0.6), P(z, HALF, -0.6)], roofMat, false));
    for (let z = z0 + 30; z <= z0 + 80; z += 10) {          // lit ribs inside the tunnel
      g.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints([P(z, -HALF, PIT), P(z, -HALF, -0.6), P(z, HALF, -0.6), P(z, HALF, PIT)]), edgeMat));
    }
    for (const z of [z0 + 25, z0 + 85]) {
      g.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints([P(z, -HALF, 0.05), P(z, HALF, 0.05)]), warmEdge));
    }
  }
  if (p.kind === 'tunnel') {
    g.add(strip(z0 + 10, z1 - 10, z => [P(z, -HALF, 7), P(z, HALF, 7)], roofMat, false));
    for (let z = z0 + 10; z <= z1 - 10; z += 10) {
      g.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints([P(z, -HALF, 0), P(z, -HALF, 7), P(z, HALF, 7), P(z, HALF, 0)]), edgeMat));
    }
  }
  for (const s of [-1, 1]) {            // the course walls
    const low = z => Math.min(top(z, s * (HALF - 1)), 0) - 1;
    const rail = z => Math.max(top(z, s * (HALF - 1)), p.kind === 'overpass' ? top(z, s * HALF / 2) : 0) + 3.2;
    const look = wallLook[p.walls[s]];
    g.add(strip(z0, z1, z => [P(z, s * HALF, low(z)), P(z, s * HALF, rail(z))], look.glass, false));
    g.add(line(z0, z1, z => P(z, s * HALF, rail(z)), look.edge));
    g.add(line(z0, z1, z => P(z, s * HALF, top(z, s * (HALF - 1)) + 0.04), look.edge));
  }
  scene.add(g);
  p.group = g;
}
function dropPiece(p) {
  p.group.traverse(o => { if (o.geometry) o.geometry.dispose(); });
  scene.remove(p.group);
}

// ---- bikes and hunters ----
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
// A short glowing trail behind every bike, for looks only. Your light wall is separate.
function trail(color) {
  const n = 70, geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(n * 3), 3));
  const l = new THREE.Line(geo, new THREE.LineBasicMaterial({color, transparent: true, opacity: 0.8}));
  l.frustumCulled = false; scene.add(l);
  return {line: l, n, pts: []};
}

// ---- sound, made in the browser ----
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
  audio = {ctx, master, sfx, voice, noise};
}
function setMuted(m) {
  muted = m;
  try { localStorage.setItem('lc-muted', m ? '1' : '0'); } catch (e) { /* not kept */ }
  $('mute').textContent = m ? 'Sound off' : 'Sound on';
  $('mute').setAttribute('aria-pressed', String(m));
  if (audio) audio.master.gain.setTargetAtTime(m ? 0 : 0.6, audio.ctx.currentTime, 0.05);
  if (m && window.speechSynthesis) speechSynthesis.cancel();
}
function engine(r, hunter) {
  if (!audio || r.sound) return;
  const {ctx, master} = audio, t = ctx.currentTime;
  const a = ctx.createOscillator(), b = ctx.createOscillator(), wob = ctx.createOscillator(), wobGain = ctx.createGain();
  const filter = ctx.createBiquadFilter(), gain = ctx.createGain(), pan = ctx.createStereoPanner();
  a.type = hunter ? 'square' : 'sawtooth'; b.type = hunter ? 'sawtooth' : 'square'; b.detune.value = hunter ? 30 : 9;
  wob.frequency.value = hunter ? 3 + Math.random() * 2 : 7; wobGain.gain.value = hunter ? 9 : 4;
  wob.connect(wobGain); wobGain.connect(a.frequency); wobGain.connect(b.frequency);
  filter.type = 'lowpass'; filter.Q.value = hunter ? 9 : 6;
  gain.gain.value = 0;
  a.connect(filter); b.connect(filter); filter.connect(gain); gain.connect(pan); pan.connect(audio.sfx);
  for (const o of [a, b, wob]) o.start(t);
  r.sound = {a, b, wob, filter, gain, pan};
}
function stopEngine(r) {
  if (!audio || !r.sound) return;
  const t = audio.ctx.currentTime, s = r.sound;
  s.gain.gain.cancelScheduledValues(t); s.gain.gain.setTargetAtTime(0, t, 0.03);
  for (const o of [s.a, s.b, s.wob]) o.stop(t + 0.3);
  r.sound = null;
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
function boom(t, vol, p) {
  const {ctx, master, noise} = audio;
  const src = ctx.createBufferSource(), f = ctx.createBiquadFilter(), g = ctx.createGain(), pn = ctx.createStereoPanner();
  src.buffer = noise; f.type = 'lowpass'; f.Q.value = 1;
  f.frequency.setValueAtTime(5000, t); f.frequency.exponentialRampToValueAtTime(150, t + 1.2);
  g.gain.setValueAtTime(0.9 * vol, t); g.gain.exponentialRampToValueAtTime(0.0001, t + 1.3);
  pn.pan.value = p;
  src.connect(f); f.connect(g); g.connect(pn); pn.connect(audio.sfx);
  src.start(t); src.stop(t + 1.4);
  tone('sine', 140, 32, t, 0.9, 0.9 * vol, p);
  tone('triangle', 1800, 90, t + 0.05, 0.9, 0.22 * vol, p);
}
function play(ev, t) {
  if (ev.kind === 'beep') { tone('sine', ev.go ? 880 : 440, ev.go ? 880 : 440, t, ev.go ? 0.6 : 0.18, 0.25); return; }
  if (ev.kind === 'lock') { tone('square', 1300, 1300, t, 0.06, 0.06); return; }
  if (ev.kind === 'wallon') { tone('sawtooth', 200, 900, t, 0.25, 0.12); return; }
  if (ev.kind === 'walloff') { tone('sawtooth', 700, 150, t, 0.25, 0.1); return; }
  const [vol, pan] = placeSound(ev.x, ev.z), p = clamp(pan, -1, 1) * 0.8;
  if (vol < 0.02) return;
  if (ev.kind === 'land') tone('sine', 110, 38, t, 0.22, 0.5 * vol * Math.min(1, ev.v / 20), p);
  else if (ev.kind === 'bump') { tone('square', 220, 90, t, 0.12, 0.12 * vol, p); tone('sine', 90, 50, t, 0.15, 0.3 * vol, p); }
  else if (ev.kind === 'ko') boom(t, vol, p);
  else if (ev.kind === 'caught') { boom(t, 1, 0); tone('sawtooth', 300, 60, t, 1.4, 0.2); }
  else if (ev.kind === 'drop') tone('sawtooth', 900, 200, t, 0.6, 0.08 * vol, p);
}

// ---- the announcer: the browser's own voice ----
const LINES = {
  start: ['Race mode. Stay free, rider!', 'The hunt is on. Ride!', 'Go! Don\'t let them catch you!'],
  incoming: ['Hunters inbound!', 'Hunter jumping in!', 'Incoming over the wall!', 'They\'re coming for you!'],
  ko: ['Hunter derezzed!', 'Knocked it out!', 'Hunter down!', 'Ha! Right off the course!'],
  close: ['It\'s locking on!', 'Shake it off!', 'Break away, now!'],
  crash: ['Derezzed on the wall! End of line.', 'Wall impact! Rider derezzed.', 'That wall was live. Derezzed!'],
  caught: ['Captured! End of line.', 'They got you. Captured!', 'Captured! The hunt is over.'],
};
let voice = null;
function findVoice() {
  if (!window.speechSynthesis) return;
  const rank = v => (/Natural/.test(v.name) ? 8 : 0) + (/Online|Neural|Enhanced|Premium/.test(v.name) ? 3 : 0) + (/en-(US|GB)/.test(v.lang) ? 1 : 0);
  voice = speechSynthesis.getVoices().filter(v => v.lang.startsWith('en')).sort((a, b) => rank(b) - rank(a))[0] || null;
}
if (window.speechSynthesis) { findVoice(); speechSynthesis.onvoiceschanged = findVoice; }
let lastSaid = 0;
function say(kind, now = false) {
  const t = performance.now();
  if (muted || !window.speechSynthesis || (!now && t - lastSaid < 2500)) return;
  lastSaid = t;
  const u = new SpeechSynthesisUtterance(typeof kind === 'string' && LINES[kind] ? pick(LINES[kind]) : String(kind));
  if (voice) u.voice = voice;
  u.rate = 1.05; u.volume = vol.voice / 100;
  try { if (now) speechSynthesis.cancel(); speechSynthesis.speak(u); } catch (e) { /* the game goes on without it */ }
}

let flashUntil = 0;
function flash(text) { $('flash').textContent = text; flashUntil = performance.now() + 1400; }
function burst(r, color) {
  if (calm) return;
  const n = 200, pos = new Float32Array(n * 3), vel = [];
  for (let k = 0; k < n; k++) {
    pos.set([r.x, r.y + 1, r.z], k * 3);
    vel.push(new THREE.Vector3(Math.random() - 0.5, Math.random() * 0.9, Math.random() - 0.5).multiplyScalar(26)
      .add(new THREE.Vector3(Math.cos(r.h) * r.speed * 0.6, 0, Math.sin(r.h) * r.speed * 0.6)));
  }
  const geo = new THREE.BufferGeometry(); geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  const pts = new THREE.Points(geo, new THREE.PointsMaterial({color, size: 0.18, transparent: true}));
  scene.add(pts); sparks.push({pts, vel, born: performance.now(), floor: r.y});
}

// ---- drawing ----
const view = {yaw: Math.PI / 2, pos: null};
function resize() {
  renderer.setPixelRatio(Math.min(touch ? 1.5 : 2, devicePixelRatio));     // phones keep their frame rate
  renderer.setSize(innerWidth, innerHeight, false);
  composer.setSize(innerWidth, innerHeight);
  camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix();
}
// A portrait phone gets a taller view, so the course ahead is as wide as it is on a landscape screen.
const fit = fov => {
  const a = camera.aspect, wide = 1.25;
  if (a >= wide) return fov;
  const half = Math.atan(Math.tan(fov * Math.PI / 360) * wide);
  return Math.min(110, Math.atan(Math.tan(half) / a) * 360 / Math.PI);
};
const angleTo = (a, b, k) => { let d = b - a; d = Math.atan2(Math.sin(d), Math.cos(d)); return a + d * k; };
const tether = new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), new THREE.Vector3()]),
                              new THREE.LineBasicMaterial({color: 0xFF3B4E}));
tether.frustumCulled = false; scene.add(tether);
function place(r, now) {
  r.model.position.set(r.x, r.y, r.z);
  r.model.rotation.set(0, -r.h, 0);
  r.model.rotateZ(r.pitch);
  if (!calm) r.model.rotateX(r.lean * 0.35);
  const t = r.trail;
  t.pts.unshift([r.x, r.y + 0.7, r.z]);
  if (t.pts.length > t.n) t.pts.pop();
  const a = t.line.geometry.attributes.position;
  for (let i = 0; i < t.n; i++) { const p = t.pts[Math.min(i, t.pts.length - 1)]; a.setXYZ(i, p[0], p[1], p[2]); }
  a.needsUpdate = true;
}


// ---- the race as the bot sends it ----
let socket = null, fails = 0, test = false, lobby = null, race = null, ended = null, sparks = [];
const keys = {};

function clearRace() {
  if (!race) return;
  for (const p of pieces) dropPiece(p);
  pieces = [];
  for (const b of [...race.riders.values(), ...race.hunters.values()]) dropBike(b);
  for (const r of race.ramps) { r.g.traverse(o => { if (o.geometry) o.geometry.dispose(); }); scene.remove(r.g); }
  race = null;
}
function addPieces(list) {
  for (const [kind, z0, z1, side, wl, wr] of list) {
    if (pieces.length && z0 < pieces[pieces.length - 1].z1 - 0.01) continue;     // already have it
    const p = {kind, z0, z1, side, walls: {[-1]: wl, [1]: wr}};
    pieces.push(p); buildPiece(p);
  }
}
function newBike(color, hunter) {
  const b = {model: bikeModel(color), trail: trail(color), x: 0, y: 0, z: 0, h: Math.PI / 2, speed: 0, pitch: 0, lean: 0, air: false};
  engine(b, hunter);
  return b;
}
function dropBike(b) {
  scene.remove(b.model, b.trail.line); stopEngine(b);
  if (b.wall) scene.remove(b.wall.mesh, b.wall.top);
}
function setPose(b, s) { b.x = s[1]; b.y = s[2]; b.z = s[3]; b.h = s[4]; b.speed = s[5]; }

function startRace(m, now) {
  clearRace();
  for (const p of pieces) dropPiece(p);          // the road the camera drifted along before a race
  pieces = [];
  ended = null;
  race = {riders: new Map(), hunters: new Map(), ramps: [], snaps: [], events: [], offset: m.c - now, late: 0,
          delay: DELAY, counted: Math.ceil(-m.c) + 1, started: m.c >= 0, clock: m.c};
  addPieces(m.course);
  for (const r of m.riders) {
    const b = newBike(COLORS[r.color], false);
    Object.assign(b, {id: r.id, name: r.name, ci: r.color, alive: r.alive, grab: 0, wallOn: false, power: 1, kos: r.kos,
                      dist: r.dist, pieces: r.w.slice(), live: null, wall: wallMeshes(COLORS[r.color])});
    setPose(b, r.s);
    if (!r.alive) b.model.visible = false;
    race.riders.set(r.id, b);
  }
  for (const h of m.hunters) addHunter(h, h.s);
  race.snaps.push(snap(m.c, m.riders.filter(r => r.alive).map(r => r.s), m.hunters.map(h => h.s)));
  // Back on the page partway through your own race (after a reload or the menu): ask before carrying on.
  const own = lobby && race.riders.get(lobby.me);
  race.ask = !!(own && own.alive && m.c > 1);
  view.pos = null;
  stayAwake(true);
  if (document.activeElement) document.activeElement.blur();
  show();
}
const snap = (c, r, h) => ({c, r: new Map(r.map(s => [s[0], s])), h: new Map(h.map(s => [s[0], s]))});
function addHunter(h, s) {
  if (race.hunters.has(h.id)) return;
  const b = newBike(HUNT, true);
  b.id = h.id; b.target = h.target;
  if (s) setPose(b, s); else b.model.visible = false;
  race.hunters.set(h.id, b);
  if (h.enter) addRamp(h.enter.from - 30, h.enter.kick, h.enter.out);
}
const mine = () => race && lobby ? race.riders.get(lobby.me) : null;

// Hunters ride in along a lane outside the course and hit a kicker: the lane is drawn until it's behind everyone.
function addRamp(z0, z1, u) {
  const g = new THREE.Group();
  g.add(strip(z0, z1 - 10, z => [P(z, u - 2.5, 0), P(z, u + 2.5, 0)], floorMat));
  g.add(strip(z1 - 10, z1, z => [P(z, u - 2.5, ramp(z, z1 - 10, 0, z1, 3)), P(z, u + 2.5, ramp(z, z1 - 10, 0, z1, 3))], floorMat));
  for (const e of [-2.5, 2.5]) g.add(line(z0, z1, z => P(z, u + e, ramp(z, z1 - 10, 0, z1, 3) + 0.05), wallLook.bounce.edge));
  g.add(quad(P(z1, u - 2.5, 0), P(z1, u + 2.5, 0), P(z1, u + 2.5, 3), P(z1, u - 2.5, 3)));
  scene.add(g);
  race.ramps.push({g, z: z1});
}
function tidy(z) {
  while (pieces.length > 1 && pieces[0].z1 < z - 200) dropPiece(pieces.shift());
  for (let i = race.ramps.length - 1; i >= 0; i--) {
    if (race.ramps[i].z > z - 80) continue;
    race.ramps[i].g.traverse(o => { if (o.geometry) o.geometry.dispose(); });
    scene.remove(race.ramps[i].g); race.ramps.splice(i, 1);
  }
}

// ---- background music: the server's own file, looping while a race runs ----
const music = {el: null};
function playMusic(on) {
  const el = music.el;
  if (!el) return;
  el.volume = muted ? 0 : vol.music / 100;
  if (on && el.paused) el.play().catch(() => { /* the browser wants a click first: Ready gives it one */ });
  else if (!on && !el.paused) el.pause();
}

// ---- connection ----
function connect() {
  const scheme = location.protocol === 'https:' ? 'wss://' : 'ws://';
  socket = new WebSocket(scheme + location.host + '/lightcycle/ws' + location.search);
  socket.onmessage = event => receive(JSON.parse(event.data));
  socket.onclose = () => {
    fails += 1; lobby = null; clearRace(); show();
    setTimeout(connect, Math.min(10000, 500 * 2 ** fails));
  };
}
function send(message) {
  if (socket && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
}
function receive(m) {
  const now = performance.now() / 1000;
  if (m.t === 'hello') {
    fails = 0; test = m.test;
    if (m.music && !music.el) { music.el = new Audio('/lightcycle/music/race.mp3'); music.el.loop = true; music.el.preload = 'auto'; }
    send({t: 'mode', m: 'race'});
  } else if (m.t === 'lobby') {
    lobby = m;
    if (m.mode !== 'race' && m.mode !== 'menu') send({t: 'mode', m: 'race'});
    show();
  } else if (m.t === 'round' && m.race) {
    startRace(m, now);
  } else if (m.t === 'clear') {
    clearRace(); show();
  } else if (m.t === 's' && race) {
    race.offset = Math.max(race.offset - 0.002, m.c - now);     // follows the bot's clock, never ahead of it
    race.late = Math.max(race.offset - (m.c - now), race.late * 0.99);
    race.snaps.push(snap(m.c, m.r, m.h));
    if (race.snaps.length > 40) race.snaps.shift();
    if (m.k) addPieces(m.k);
    for (const [id, list] of Object.entries(m.w)) { const b = race.riders.get(id); if (b) b.pieces.push(...list); }
  } else if (race && ['hunter', 'ko', 'bump', 'out', 'end'].includes(m.t)) {
    if (m.t === 'hunter') addHunter(m, null);
    race.events.push(m);
  } else if (m.t === 'end') {
    ended = m; show();
  }
}

// What happened, played when the page's view of the race reaches it.
function apply(m) {
  const me = lobby && lobby.me;
  if (m.t === 'hunter') {
    const h = race.hunters.get(m.id);
    if (h) h.model.visible = true;
    if (m.target === me) say('incoming');
  } else if (m.t === 'ko') {
    const h = race.hunters.get(m.id);
    if (h) { burst({...h, x: m.at[0], y: m.at[1], z: m.at[2]}, HUNT); dropBike(h); race.hunters.delete(m.id); }
    sounds.push({kind: 'ko', x: m.at[0], z: m.at[2]});
    if (m.by === me) { flash(m.how === 'wall' ? 'Hunter derezzed!' : 'Hunter hit the wall!'); say('ko'); }
  } else if (m.t === 'bump') {
    sounds.push({kind: 'bump', x: m.at[0], z: m.at[2]});
    if (m.by === me) { flash('Bumped!'); buzz(40); }
  } else if (m.t === 'out') {
    const b = race.riders.get(m.id);
    if (!b) return;
    b.alive = false; b.dist = m.dist; b.kos = m.kos;
    burst({...b, x: m.at[0], y: m.at[1], z: m.at[2]}, COLORS[b.ci]);
    b.model.visible = false; b.trail.line.visible = false; stopEngine(b);
    if (m.id === me) {
      sounds.push({kind: m.cause === 'crash' ? 'ko' : 'caught', x: b.x, z: b.z});
      buzz([60, 40, 200]);
      if (m.cause !== 'left') say(pick(LINES[m.cause === 'crash' ? 'crash' : 'caught']) + ` ${m.dist} meters.`, true);
      flash(m.cause === 'crash' ? 'Derezzed on a blue wall' : m.cause === 'left' ? 'You left the race' : 'Captured');
    } else {
      sounds.push({kind: 'ko', x: m.at[0], z: m.at[2]});
      flash(`${b.name} ${m.cause === 'crash' ? 'is derezzed' : m.cause === 'left' ? 'left the race' : 'is captured'}`);
    }
  } else if (m.t === 'end') {
    ended = m; stayAwake(false);
    setTimeout(() => { if (race && ended === m) { race.done = true; show(); } }, 1600);
  }
}

// Move everything on to where the bot was a moment ago, so movement is smooth however updates arrive.
function advance(now) {
  const want = Math.min(MAXDELAY, DELAY + race.late * 1.2);
  race.delay += (want - race.delay) * (want > race.delay ? 0.05 : 0.005);
  const at = now + race.offset - race.delay;
  race.clock = at;
  while (race.events.length && !(race.events[0].c > at)) apply(race.events.shift());
  const snaps = race.snaps;
  let i = snaps.length - 1;
  while (i > 0 && snaps[i].c > at) i--;
  if (i === snaps.length - 1 && i > 0) i -= 1;
  const a = snaps[i], b = snaps[i + 1] || a, span = Math.max(0.001, b.c - a.c);
  const k = b.c > a.c ? Math.min(1 + AHEAD / span, Math.max(0, (at - a.c) / span)) : 0;
  const blend = (bike, s0, s1) => {
    let dh = s1[4] - s0[4]; dh = Math.atan2(Math.sin(dh), Math.cos(dh));
    bike.lean += ((dh / span) / 2 - bike.lean) * 0.15;
    bike.pitch += (Math.atan2((s1[2] - s0[2]) / span, Math.max(1, s0[5])) - bike.pitch) * 0.2;
    bike.x = s0[1] + (s1[1] - s0[1]) * k; bike.y = s0[2] + (s1[2] - s0[2]) * k; bike.z = s0[3] + (s1[3] - s0[3]) * k;
    bike.h = s0[4] + dh * k; bike.speed = s0[5];
  };
  for (const r of race.riders.values()) {
    const s0 = a.r.get(r.id), s1 = b.r.get(r.id) || s0;
    if (!r.alive || !s0) continue;
    const wasAir = r.air;
    blend(r, s0, s1);
    r.air = !!s0[6]; r.grab = s0[7]; r.wallOn = !!s0[8]; r.power = s0[9]; r.kos = s0[11];
    r.live = s0[12] && s0[12].length ? s0[12] : null;
    r.dist = Math.max(0, Math.round(r.z));
    if (wasAir && !r.air) sounds.push({kind: 'land', x: r.x, z: r.z, v: 20});
    if (r.wallOn !== r.wasOn) { if (r.id === lobby.me && r.wasOn !== undefined) sounds.push({kind: r.wallOn ? 'wallon' : 'walloff'}); r.wasOn = r.wallOn; }
  }
  for (const h of race.hunters.values()) {
    const s0 = a.h.get(h.id), s1 = b.h.get(h.id) || s0;
    if (!s0) {           // gone from the bot without a knockout: it fell too far behind
      if (a.c > (h.seen || -99) && snaps[snaps.length - 1].c > at && !b.h.get(h.id) && h.seen !== undefined) {
        dropBike(h); race.hunters.delete(h.id);
      }
      continue;
    }
    h.seen = a.c; h.model.visible = true;
    const wasEnter = h.enter;
    blend(h, s0, s1);
    h.enter = !!s0[6];
    if (wasEnter && !h.enter) sounds.push({kind: 'land', x: h.x, z: h.z, v: 20});
  }
  for (const r of race.riders.values()) {
    while (r.pieces.length && at - r.pieces[0][6] > WALL_LIFE) r.pieces.shift();
  }
  if (!race.started && at >= 0) {
    race.started = true; sounds.push({kind: 'beep', go: true}); say('start', true);
  }
  if (at < 0 && Math.ceil(-at) < race.counted) {
    race.counted = Math.ceil(-at); sounds.push({kind: 'beep'}); say(String(race.counted), true);
  }
}

// ---- light walls: one pair of meshes for each rider ----
function wallMeshes(color) {
  const pos = new Float32Array(MAX_PIECES * 18), top = new Float32Array(MAX_PIECES * 6);
  const g = new THREE.BufferGeometry(), t = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3).setUsage(THREE.DynamicDrawUsage));
  t.setAttribute('position', new THREE.BufferAttribute(top, 3).setUsage(THREE.DynamicDrawUsage));
  const mesh = new THREE.Mesh(g, new THREE.MeshBasicMaterial({color, transparent: true, opacity: 0.5, side: THREE.DoubleSide, depthWrite: false}));
  const line = new THREE.LineSegments(t, new THREE.LineBasicMaterial({color: 0xffffff}));
  mesh.frustumCulled = line.frustumCulled = false;
  scene.add(mesh, line);
  return {mesh, top: line, pos, topPos: top};
}
function drawWall(r) {
  const w = r.wall, clock = race.clock;
  const list = r.wallOn && r.live && r.alive ? r.pieces.concat([[...r.live, r.x, r.y, r.z, clock]]) : r.pieces;
  let n = 0;
  for (let i = Math.max(0, list.length - MAX_PIECES); i < list.length; i++) {
    const [ax, ay, az, bx, by, bz, t] = list[i];
    const h = WALL * clamp(WALL_LIFE - (clock - t), 0, 1);       // a piece about to fade shrinks into the floor
    if (h <= 0.01) continue;
    w.pos.set([ax, ay, az, bx, by, bz, bx, by + h, bz, ax, ay, az, bx, by + h, bz, ax, ay + h, az], n * 18);
    w.topPos.set([ax, ay + h, az, bx, by + h, bz], n * 6);
    n += 1;
  }
  w.mesh.geometry.setDrawRange(0, n * 6); w.top.geometry.setDrawRange(0, n * 2);
  w.mesh.geometry.attributes.position.needsUpdate = w.top.geometry.attributes.position.needsUpdate = true;
}

// ---- sound ----
let listener = null;     // the bike the camera follows, for placing sounds
function placeSound(x, z) {
  if (!listener) return [0.5, 0];
  const dx = x - listener.x, dz = z - listener.z, d = Math.hypot(dx, dz);
  if (d < 0.5) return [1, 0];
  return [Math.max(0, 1 - d / 120) ** 1.5, (dx * -Math.sin(view.yaw) + dz * Math.cos(view.yaw)) / d];
}
function updateAudio() {
  if (!audio) return;
  const t = audio.ctx.currentTime, on = race && race.clock > -3 && !race.done;
  if (race) {
    for (const r of [...race.riders.values(), ...race.hunters.values()]) {
      if (!r.sound) continue;
      const hunter = race.hunters.has(r.id) && r.ci === undefined, own = r === listener;
      const [vol, pan] = own ? [1, 0] : placeSound(r.x, r.z);
      const pitch = hunter ? 70 + r.speed * 1.2 : 42 + r.speed * 2.1;
      r.sound.a.frequency.setTargetAtTime(pitch, t, 0.08);
      r.sound.b.frequency.setTargetAtTime(pitch * (hunter ? 1.5 : 0.5), t, 0.08);
      r.sound.filter.frequency.setTargetAtTime(300 + r.speed * 40 + (r.air ? 600 : 0), t, 0.1);
      r.sound.gain.gain.setTargetAtTime(on && r.model.visible ? (own ? 0.11 : hunter ? 0.07 * vol : 0.06 * vol) : 0, t, 0.1);
      r.sound.pan.pan.setTargetAtTime(own ? 0 : clamp(pan, -1, 1) * 0.8, t, 0.1);
    }
  }
  while (sounds.length) play(sounds.shift(), t);
}

// ---- the lobby card ----
const text = (el, s) => { if (el.textContent !== s) el.textContent = s; };
function show() {
  const riding = !!(lobby && lobby.riding && race && !race.done);
  $('card').hidden = riding && !race.ask;
  $('resume').hidden = !(riding && race.ask);
  if (riding && race.ask) {
    text($('title'), 'You\'re still racing');
    text($('msg'), `Your bike rode on while you were away: it's at ${mine() ? mine().dist : 0} m. Carry on from there, or leave this race and start a new one once it ends.`);
    $('go').hidden = true; $('peoplebox').hidden = true;
    return;
  }
  if (!lobby) {
    text($('title'), 'Race mode');
    text($('msg'), fails > 4 ? 'Can\'t reach the bot. Reload the page to log in again.' : fails ? 'Reconnecting…' : 'Connecting…');
    $('go').hidden = true; $('people').replaceChildren();
    return;
  }
  const on = !!lobby.arena && lobby.race;
  text($('where'), on ? (lobby.server ? lobby.server + ', ' : '') + lobby.name : '');
  if (ended && !riding) {
    text($('title'), 'Race over');
    const mineRank = ended.ranks.find(r => r.id === lobby.me);
    text($('msg'), (mineRank ? `You rode ${mineRank.dist} m and knocked out ${mineRank.kos} hunter${mineRank.kos === 1 ? '' : 's'}. Your best here is ${mineRank.best} m. ` : '') +
      (ended.ranks.length > 1 ? ended.text : ''));
  } else {
    text($('title'), 'Race mode');
    text($('msg'), lobby.notice || (lobby.starts !== null && on ? `Starting in ${lobby.starts}…` : intro));
  }
  $('go').hidden = !on || !lobby.seat || lobby.riding;
  text($('go'), lobby.ready ? 'Not ready' : ended ? 'Ride again' : 'Ready');
  const rows = (on ? lobby.people : []).map(p => {
    const li = document.createElement('li'), mark = document.createElement('i');
    if (p.color !== null) mark.style.background = '#' + COLORS[p.color].toString(16).padStart(6, '0');
    li.append(mark, `${p.name}${lobby.riding ? (p.riding ? ' · riding' : '') : p.color !== null ? ' · ready' : ''}`);
    return li;
  });
  $('people').replaceChildren(...rows);
  $('peoplebox').hidden = rows.length < 2;
}
const intro = 'Everyone in your voice channel shares one endless course. Red hunters jump in over the walls; if one stays ' +
  'beside you, it captures you. Ram one to knock back its hold, and switch on your light wall to derez any that ride into it. ' +
  'Red course walls bounce you off, bright blue ones derez you. Press Ready when you are.';

// ---- input ----
let sentInput = '';
function sendControls() {
  const s = ((keys.KeyD || keys.ArrowRight || keys.padR) ? 1 : 0) - ((keys.KeyA || keys.ArrowLeft || keys.padL) ? 1 : 0);
  const msg = JSON.stringify({t: 'in', s, g: keys.KeyW || keys.ArrowUp || touch ? 1 : 0});
  if (msg !== sentInput) { sentInput = msg; if (socket && socket.readyState === WebSocket.OPEN) socket.send(msg); }
}
const toggleWall = () => { const me = mine(); if (me && me.alive && race.clock >= 0) send({t: 'wall'}); };
addEventListener('keydown', e => {
  if (['KeyW', 'KeyA', 'KeyD', 'ArrowUp', 'ArrowLeft', 'ArrowRight'].includes(e.code)) { keys[e.code] = true; e.preventDefault(); sendControls(); }
  if (!e.repeat && e.code === 'KeyM') setMuted(!muted);
  if (!e.repeat && e.code === 'Space' && mine() && !race.done) { e.preventDefault(); toggleWall(); return; }
  if (!e.repeat && e.code === 'Enter' && !$('go').hidden && e.target.tagName !== 'BUTTON') { e.preventDefault(); $('go').click(); }
});
addEventListener('keyup', e => { keys[e.code] = false; sendControls(); });
addEventListener('blur', () => { for (const k in keys) keys[k] = false; sendControls(); });
$('go').onclick = () => { initAudio(); send({t: 'ready', on: !lobby.ready}); };
$('carry').onclick = () => { initAudio(); if (race) race.ask = false; view.pos = null; show(); };
$('quit').onclick = () => { initAudio(); send({t: 'forfeit'}); if (race) race.ask = false; show(); };
$('mute').onclick = () => { initAudio(); setMuted(!muted); $('mute').blur(); };
setMuted(muted);
volumePanel();
$('wallbtn').addEventListener('pointerdown', e => { e.preventDefault(); toggleWall(); });
for (const b of document.querySelectorAll('#pads button')) b.addEventListener('contextmenu', e => e.preventDefault());
function useTouch() {
  document.body.classList.toggle('touch', touch);
  $('full').hidden = !touch || !document.fullscreenEnabled;
  sendControls();
}
addEventListener('pointerdown', e => { if (e.pointerType === 'touch' && !touch) { touch = true; useTouch(); resize(); } }, {capture: true});
$('full').onclick = () => {
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  else document.documentElement.requestFullscreen({navigationUI: 'hide'}).catch(() => {});
  $('full').blur();
};
document.addEventListener('fullscreenchange', () => { $('full').textContent = document.fullscreenElement ? 'Exit full screen' : 'Full screen'; });
let wake = null;
async function stayAwake(on) {      // steering by the pads alone doesn't keep a phone's screen on
  if (on && !wake && navigator.wakeLock) {
    try { wake = await navigator.wakeLock.request('screen'); wake.addEventListener('release', () => { wake = null; }); } catch (e) { /* not allowed now */ }
  } else if (!on && wake) { wake.release().catch(() => {}); wake = null; }
}
for (const [sel, k] of [['#pads .l', 'padL'], ['#pads .r', 'padR']]) {
  const b = document.querySelector(sel);
  b.addEventListener('pointerdown', e => { keys[k] = true; b.setPointerCapture(e.pointerId); sendControls(); });
  for (const ev of ['pointerup', 'pointercancel']) b.addEventListener(ev, () => { keys[k] = false; sendControls(); });
}

// ---- drawing ----
let last = performance.now();
function frame(nowMs) {
  requestAnimationFrame(frame);
  const dt = Math.min(0.25, (nowMs - last) / 1000); last = nowMs;
  if (race) {
    advance(nowMs / 1000);
    for (const r of race.riders.values()) { if (r.alive) place(r); drawWall(r); }
    for (const h of race.hunters.values()) if (h.model.visible) place(h);
  }
  const me = mine();
  // Out of the race: follow whoever is still riding, furthest first.
  listener = me && me.alive ? me : race ? [...race.riders.values()].filter(r => r.alive).sort((a, b) => b.z - a.z)[0] || me : null;
  let near = null, nd = Infinity;
  if (race && me && me.alive) {
    for (const h of race.hunters.values()) {
      const d = Math.hypot(h.x - me.x, h.z - me.z);
      if (h.model.visible && !h.enter && d < nd && Math.abs(h.y - me.y) < 2.2) { nd = d; near = h; }
    }
  }
  tether.visible = !!(near && nd < GRAB_R * 1.4);
  if (tether.visible) {
    const a = tether.geometry.attributes.position;
    a.setXYZ(0, me.x, me.y + 1, me.z); a.setXYZ(1, near.x, near.y + 1, near.z); a.needsUpdate = true;
  }
  for (const s of sparks) {
    const age = (nowMs - s.born) / 1000, p = s.pts.geometry.attributes.position;
    for (let k = 0; k < s.vel.length; k++) { s.vel[k].y -= 30 * dt; p.setXYZ(k, p.getX(k) + s.vel[k].x * dt, Math.max(s.floor, p.getY(k) + s.vel[k].y * dt), p.getZ(k) + s.vel[k].z * dt); }
    p.needsUpdate = true; s.pts.material.opacity = Math.max(0, 1 - age / 1.4);
    if (age > 1.4) scene.remove(s.pts);
  }
  sparks = sparks.filter(s => nowMs - s.born < 1400);
  placeCamera(dt, nowMs);
  if (race && listener) tidy(Math.min(...[...race.riders.values()].filter(r => r.alive).map(r => r.z), camera.position.z));
  keepCity(camera.position.z);
  skyline.position.set(camera.position.x, 0, camera.position.z);
  playMusic(!!(race && !race.done && race.clock > -3.5));
  updateAudio();
  composer.render();
  hud(nowMs);
}

let drift = null;       // before a race: a few pieces of plain road for the camera to drift along
function placeCamera(dt, nowMs) {
  const b = listener;
  if (!b) {
    if (!pieces.length) { drift = true; addPieces([['flat', -60, 900, 1, 'bounce', 'bounce']]); }
    const z = (nowMs / 1000 * 12) % 400;
    camera.position.set(centre(z) + 8, 9, z);
    camera.lookAt(centre(z + 30), 2, z + 30);
    const still = fit(72);
    if (Math.abs(camera.fov - still) > 0.05) { camera.fov = still; camera.updateProjectionMatrix(); }
    return;
  }
  view.yaw = angleTo(view.yaw, b.h, 1 - Math.exp(-dt * 6));
  const fx = Math.cos(view.yaw), fz = Math.sin(view.yaw);
  const want = new THREE.Vector3(b.x - fx * 10, b.y + 4.4, b.z - fz * 10);
  const cu = want.x - centre(want.z);
  want.y = Math.min(want.y, ceiling(want.z, cu, b.y) - 0.6, ceiling(b.z, b.x - centre(b.z), b.y) - 0.6);
  want.y = Math.max(want.y, b.y + 1.5);
  if (!view.pos) view.pos = want.clone();
  view.pos.lerp(want, 1 - Math.exp(-dt * 10));
  camera.position.copy(view.pos);
  camera.lookAt(b.x + fx * 8, b.y + 1, b.z + fz * 8);
  const fov = fit(70 + (b.speed - CRUISE) / (TOP - CRUISE) * (calm ? 0 : 12));
  if (Math.abs(camera.fov - fov) > 0.05) { camera.fov = fov; camera.updateProjectionMatrix(); }
}

function hud(nowMs) {
  const clock = race ? race.clock : 1;
  const count = race && !race.done && clock < 0 ? String(Math.ceil(-clock)) : race && clock < 0.6 && clock >= 0 ? 'Go' : '';
  text($('count'), count);
  if (nowMs > flashUntil && $('flash').textContent) $('flash').textContent = '';
  const me = mine(), riding = !!(me && me.alive && race && !race.done);
  $('score').hidden = $('stats').hidden = $('wallhud').hidden = !(race && me);
  if (!race || !me) { $('grab').hidden = true; $('vignette').style.opacity = '0'; return; }
  text($('dist'), `${me.dist} m`);
  text($('kos'), `${me.kos} hunter${me.kos === 1 ? '' : 's'} knocked out`);
  const others = [...race.riders.values()].filter(r => r !== me).sort((a, b) => b.dist - a.dist);
  text($('others'), others.map(r => `${r.name}: ${r.dist} m${r.alive ? '' : ' (out)'}`).join('\n'));
  if (!me.alive && listener && listener !== me) text($('kos'), `Out. Watching ${listener.name}`);
  document.querySelector('#speed i').style.width = (me.speed / TOP * 100).toFixed(1) + '%';
  $('grab').hidden = !riding || me.grab <= 0.01;
  $('wallhud').classList.toggle('on', me.wallOn); $('wallbtn').classList.toggle('on', me.wallOn);
  text($('wallstate'), me.wallOn ? 'on' : 'off');
  document.querySelector('#wallhud i').style.width = (me.power * 100).toFixed(1) + '%';
  document.querySelector('#grab i').style.width = (me.grab * 100).toFixed(1) + '%';
  $('vignette').style.opacity = riding ? (me.grab * 0.8).toFixed(2) : '0';
  if (riding && me.grab > 0.3 && audio && Math.floor(nowMs / (300 - me.grab * 220)) !== hud.tick) {
    hud.tick = Math.floor(nowMs / (300 - me.grab * 220)); sounds.push({kind: 'lock'});
  }
  if (riding && me.grab > 0.55 && !hud.warned) { hud.warned = true; say('close'); }
  if (me.grab < 0.3) hud.warned = false;
}

$('menu').href = '/lightcycle' + location.search;
addEventListener('resize', resize); resize(); useTouch();
show();
connect();
requestAnimationFrame(frame);
