// intus walkthrough viewer
// Renders a Gaussian splat tour with PlayCanvas and walks it with a Rapier
// character controller (wall collision, stair auto-step, snap to ground).
//
// URL parameters
//   ?t=<id>          load tours/<id>/tour.json   (default: first id in tours/index.json, else "demo")
//   ?tour=<url>      load any tour.json by URL
//   ?room=<id|name>  start in this room
//   ?q=high|light    force the quality (otherwise chosen for the device, and remembered when changed)
//   ?edit            developer mode: F fly, G show collision, P copy spawn, position readout
//   ?lang=sv|en      force UI language

import { TourMap } from './map.js';
import { buildKeypad, buildStick, howToHTML, PHONE_FLIP } from './controls.js';
import { Gyro, yawPitchOf } from './gyro.js';
import { VisitRecorder, statsEnabled } from './stats.js';
import { statsUrl, getToken, loadSessions, aggregate, buildHeat3D } from './heat.js';
import { Measure } from './measure.js';

// Start downloading the engine and physics right away, in parallel with the tour itself.
const libs = Promise.all([import('./lib/playcanvas.mjs'), import('./lib/rapier.mjs')]);

const qs = new URLSearchParams(location.search);
const EDIT = qs.has('edit');
const $ = (id) => document.getElementById(id);
const store = {
  get(k) { try { return localStorage.getItem('intus.' + k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem('intus.' + k, v); } catch { /* private mode */ } },
};

// ---------------------------------------------------------------- strings
const STRINGS = {
  en: {
    loading: 'Loading', enter: 'Step inside', resume: 'Continue', tapEnter: 'Tap to step inside', enterVR: 'Enter VR', vrMenu: 'VR settings', vrBudget: 'Splat budget', vrScale: 'Resolution (next time you enter VR)', vrBase: 'Full detail up to', vrMul: 'Detail falloff', vrBehind: 'Behind you, coarser', vrReset: 'Reset', vrClose: 'Close', hTitle: 'Controls', hLeft: 'Left stick', hLeftT: 'walk', hRight: 'Right stick, sideways', hRightT: 'turn', hTele: 'Right stick, forward', hTeleT: 'teleport (let go to go)', hTrig: 'Trigger', hTrigT: 'choose a 360 ring', hMenu: 'Y or B', hMenuT: 'settings and pause', hHold: 'Hold X or A', hHoldT: 'pause and leave VR', hOk: 'Got it', hHelp: 'Controls', vrTitle: 'Settings', vrPause: 'Pause',
    move: 'Move', look: 'Look around', run: 'Walk faster', reset: 'Back to start', exit: 'Pause', map: 'Map',
    drag: 'Drag', stick: 'Joystick', hint: 'WASD to walk · mouse to look · M to measure · Esc to pause',
    hintTouch: 'Joystick to walk · drag to look', mouse: 'Mouse',
    spotHere: 'See the 360° photo here', spotGo: 'Go to the 360° spot', spotLeave: 'Back to walking', spotKey: 'E',
    lost: 'The picture had to restart.', lostReload: 'Reload',
    lookShort: 'Look', tilt: 'Tilt phone',
    heat: 'Heat map', heatLogin: 'Sign in on the statistics page to see it.', heatOpenStats: 'Statistics', heatVisits: 'visits',
    heatWalk: 'Walked', heatLook: 'Looked at', heatAll: 'All',
    gyro: 'Look around by moving your phone', gyroOn: 'Move your phone to look around', gyroOff: 'Drag to look around',
    gyroNone: "This phone doesn't report how it's turned", gyroDenied: 'Motion access was not allowed',
    err: 'The tour files could not be loaded.', expired: 'This tour is no longer available.', start: 'Start', goTo: 'Go to', floor: 'Floor', wholeHouse: 'Whole house',
    mapHint: 'Click a room to go there · drag to turn the house', mapHintTouch: 'Tap a room to go there',
    quality: 'Quality', qAuto: 'Auto', qHigh: 'High', qLight: 'Light', mb: 'MB',
    tools: 'Tools', measureKeyShort: 'M', fullscreen: 'Full screen (F)', fullscreenExit: 'Exit full screen (F)', close: 'Close',
    fsHelpTitle: 'Full screen', fsHelp: "This browser can't show a web page in full screen. Add the tour to your home screen instead: open the browser's Share menu and choose Add to Home Screen. Opened from there, it fills the whole screen.",
    measure: 'Measure', measureKey: 'Measure distances (M)', measureDone: 'Done', measureClear: 'Clear all',
    measureEmpty: 'No measurements yet', measureTip: 'Click two points. Hold Shift for a straight line.',
    measureTipTouch: 'Tap two points.', measureFirst: 'Click the first point', measureFirstTouch: 'Tap the first point',
  },
  sv: {
    loading: 'Laddar', enter: 'Kliv in', resume: 'Fortsätt', tapEnter: 'Tryck för att kliva in', enterVR: 'Gå in i VR', vrMenu: 'VR-inställningar', vrBudget: 'Splat-budget', vrScale: 'Upplösning (nästa VR-start)', vrBase: 'Full detalj upp till', vrMul: 'Detaljavtagande', vrBehind: 'Bakom dig, grövre', vrReset: 'Återställ', vrClose: 'Stäng', hTitle: 'Kontroller', hLeft: 'Vänster spak', hLeftT: 'gå', hRight: 'Höger spak i sidled', hRightT: 'snurra', hTele: 'Höger spak framåt', hTeleT: 'teleportera (släpp för att gå)', hTrig: 'Trigger', hTrigT: 'välj 360-ring', hMenu: 'Y eller B', hMenuT: 'inställningar och paus', hHold: 'Håll X eller A', hHoldT: 'pausa och lämna VR', hOk: 'Uppfattat', hHelp: 'Kontroller', vrTitle: 'Inställningar', vrPause: 'Pausa',
    move: 'Gå', look: 'Se dig omkring', run: 'Gå snabbare', reset: 'Till början', exit: 'Paus', map: 'Karta',
    drag: 'Dra', stick: 'Styrspak', hint: 'WASD för att gå · musen för att titta · M för att mäta · Esc för paus',
    hintTouch: 'Styrspak för att gå · dra för att titta', mouse: 'Mus',
    spotHere: 'Se 360°-fotot här', spotGo: 'Gå till 360°-punkten', spotLeave: 'Tillbaka till fri gång', spotKey: 'E',
    lost: 'Bilden behövde startas om.', lostReload: 'Ladda om',
    lookShort: 'Titta', tilt: 'Vrid mobilen',
    heat: 'Värmekarta', heatLogin: 'Logga in på statistiksidan för att se den.', heatOpenStats: 'Statistik', heatVisits: 'besök',
    heatWalk: 'Gick', heatLook: 'Tittade på', heatAll: 'Allt',
    gyro: 'Titta runt genom att röra telefonen', gyroOn: 'Rör telefonen för att se dig omkring', gyroOff: 'Dra för att se dig omkring',
    gyroNone: 'Telefonen rapporterar inte hur den vrids', gyroDenied: 'Åtkomst till rörelse tilläts inte',
    err: 'Visningens filer kunde inte laddas.', expired: 'Den här visningen är inte längre tillgänglig.', start: 'Start', goTo: 'Gå till', floor: 'Våning', wholeHouse: 'Hela huset',
    mapHint: 'Klicka på ett rum för att gå dit · dra för att vrida huset', mapHintTouch: 'Tryck på ett rum för att gå dit',
    quality: 'Kvalitet', qAuto: 'Auto', qHigh: 'Hög', qLight: 'Lätt', mb: 'MB',
    tools: 'Verktyg', measureKeyShort: 'M', fullscreen: 'Helskärm (F)', fullscreenExit: 'Lämna helskärm (F)', close: 'Stäng',
    fsHelpTitle: 'Helskärm', fsHelp: 'Den här webbläsaren kan inte visa en webbsida i helskärm. Lägg i stället visningen på hemskärmen: öppna webbläsarens Dela-meny och välj Lägg till på hemskärmen. Öppnad därifrån fyller den hela skärmen.',
    measure: 'Mät', measureKey: 'Mät avstånd (M)', measureDone: 'Klar', measureClear: 'Rensa alla',
    measureEmpty: 'Inga mätningar än', measureTip: 'Klicka på två punkter. Håll Shift för rak linje.',
    measureTipTouch: 'Tryck på två punkter.', measureFirst: 'Klicka på första punkten', measureFirstTouch: 'Tryck på första punkten',
  },
};
let T = STRINGS.en;

// ---------------------------------------------------------------- tour config
// Where tours live. Set once in the page:  <meta name="intus-tours" content="https://<your-bucket>/">
// Without it, tours load from the site's own tours/ folder.
const TOURS_BASE = new URL(document.querySelector('meta[name="intus-tours"]')?.content || 'tours/', document.baseURI).href;

async function resolveTourUrl() {
  if (qs.get('tour')) return new URL(qs.get('tour'), document.baseURI).href;
  let id = qs.get('t');
  if (!id) {
    for (const base of [TOURS_BASE, new URL('tours/', document.baseURI).href]) {
      try {
        const idx = await (await fetch(new URL('index.json', base), { cache: 'no-cache' })).json();
        id = idx.default || idx.tours?.[0]?.id;
        if (id) break;
      } catch { /* none here */ }
    }
  }
  id = encodeURIComponent(id || 'demo');
  for (const base of [TOURS_BASE, new URL('tours/', document.baseURI).href]) {
    const url = new URL(`${id}/tour.json`, base).href;
    try {
      const r = await fetch(url, { cache: 'no-cache' });
      if (r.ok) return { url, json: await r.json(), id: decodeURIComponent(id) };
    } catch { /* next */ }
  }
  throw new Error(`tour "${decodeURIComponent(id)}" not found`);
}

// ---------------------------------------------------------------- 360 spots
// tour.json: "spots": [{ "id", "pos": [x, y, z], "floor": y, "level", "room", "file": "spots/<id>.webp", "off"? }]
// ("spotsOff": true turns them all off; the studio sets both.)
// Places where the camera stood. Each is a ring on the floor; step onto it (or aim at it) and choose to snap
// there, and the photograph taken at that very point is laid over the model, so everything - the view out of the
// windows too - is the real picture. Walk off and you are back in the model. The person who held the camera is
// transparent in the picture, so the model shows there instead.
function makeSpots(pc, app, tour, resolve, T, hooks) {
  const list = tour.spotsOff || hooks.off ? [] : (tour.spots || []).filter((s) => s.file && s.pos && !s.off);
  if (!list.length) return null;
  const ui = app.scene.layers.getLayerById(pc.LAYERID_UI);
  ui.transparentSortMode = pc.SORTMODE_MANUAL;
  const flat = (color, opacity) => {
    const m = new pc.StandardMaterial();
    m.useLighting = false; m.useFog = false; m.useTonemap = false;
    m.diffuse.set(0, 0, 0); m.emissive.set(color, color, color);
    m.blendType = pc.BLEND_NORMAL; m.opacity = opacity; m.depthTest = false; m.depthWrite = false; m.cull = pc.CULLFACE_NONE;
    m.update();
    return m;
  };
  // the ring on the floor
  const ringMesh = (() => {
    const N = 56, r0 = 0.15, r1 = 0.215, pos = [], idx = [];
    for (let i = 0; i <= N; i++) {
      const a = (i / N) * 2 * Math.PI, c = Math.cos(a), sn = Math.sin(a);
      pos.push(c * r0, 0, sn * r0, c * r1, 0, sn * r1);
      if (i < N) { const k = i * 2; idx.push(k, k + 1, k + 3, k, k + 3, k + 2); }
    }
    const mesh = new pc.Mesh(app.graphicsDevice);
    mesh.setPositions(pos); mesh.setIndices(idx); mesh.update();
    return mesh;
  })();
  // The rings are drawn over the picture, and the splat keeps no record of depth, so on their own they would show
  // through every wall. Two unseen models stand in for the building: they are drawn first into the depth buffer,
  // and each ring is then cut where a wall or a piece of furniture stands in front of it. The collision model's
  // faces look into the walkable space and only those count, so a camera above its lid (a 360 photo taken with the
  // camera held high) still sees into the rooms.
  let screened = false;
  const screen = (t, twoSided) => {
    if (!t?.indices?.length) return;
    const wm = new pc.Mesh(app.graphicsDevice);
    wm.setPositions(t.vertices); wm.setIndices(t.indices); wm.update();
    const dm = new pc.StandardMaterial();
    dm.useLighting = false; dm.useFog = false; dm.useTonemap = false;
    dm.redWrite = dm.greenWrite = dm.blueWrite = dm.alphaWrite = false;
    dm.depthWrite = true; dm.depthTest = true; dm.cull = twoSided ? pc.CULLFACE_NONE : pc.CULLFACE_BACK; dm.update();
    const we = new pc.Entity('spot-screen');
    const wi = new pc.MeshInstance(wm, dm); wi.drawOrder = 1;
    we.addComponent('render', { meshInstances: [wi], layers: [pc.LAYERID_UI], castShadows: false, receiveShadows: false });
    app.root.addChild(we);
    screened = true;
  };
  screen(hooks.tris, false);                 // furniture and what else the collision model holds
  screen(hooks.walls, true);                 // the walls, from the tour's sight model (plain walls are missing from the other)
  for (const s of list) {
    s.mat = flat(1, 0);
    if (screened) { s.mat.depthTest = true; s.mat.depthBias = -1; s.mat.slopeDepthBias = -1; s.mat.update(); }
    s.ring = new pc.Entity(`spot-${s.id}`);
    const mi = new pc.MeshInstance(ringMesh, s.mat); mi.drawOrder = 20;
    s.ring.addComponent('render', { meshInstances: [mi], layers: [pc.LAYERID_UI], castShadows: false, receiveShadows: false });
    s.ring.setPosition(s.pos[0], (s.floor ?? s.pos[1] - 1.6) + 0.05, s.pos[2]);
    s.ring.enabled = false; s.shown = 0;
    app.root.addChild(s.ring);
  }
  // the photograph, on a sphere around the eye
  const NU = 64, NV = 32, pp = [], uv = [], ii = [];
  for (let j = 0; j <= NV; j++) for (let i = 0; i <= NU; i++) {
    const az = (i / NU) * 2 * Math.PI, el = Math.PI / 2 - (j / NV) * Math.PI;
    pp.push(Math.sin(az) * Math.cos(el), Math.sin(el), -Math.cos(az) * Math.cos(el));
    uv.push(i / NU, j / NV);                                       // the picture's first row is straight up
  }
  for (let j = 0; j < NV; j++) for (let i = 0; i < NU; i++) {
    const a = j * (NU + 1) + i, b = a + 1, c = a + NU + 1, d = c + 1;
    ii.push(a, c, b, b, c, d);
  }
  const sphere = new pc.Mesh(app.graphicsDevice);
  sphere.setPositions(pp); sphere.setUvs(0, uv); sphere.setIndices(ii); sphere.update();
  const pm = flat(1, 0);
  const pano = new pc.Entity('spot-photo');
  const pmi = new pc.MeshInstance(sphere, pm); pmi.drawOrder = 10;
  pano.addComponent('render', { meshInstances: [pmi], layers: [pc.LAYERID_UI], castShadows: false, receiveShadows: false });
  pano.setLocalScale(30, 30, 30); pano.enabled = false;
  app.root.addChild(pano);
  let panoTex = null;
  const showTex = (t) => { if (t === panoTex) return; panoTex = t; pm.emissiveMap = t; pm.opacityMap = t; pm.opacityMapChannel = 'a'; };

  // pictures are fetched when a spot is on offer, and only a few are kept; phones and the light version get the
  // smaller picture (texture limits, memory, data)
  const small = hooks.touch || hooks.light() || (app.graphicsDevice.maxTextureSize || 4096) < 6144;
  // A decoded picture is some 80 MB in memory. A phone keeps two, and fetches one only for the spot it stands on
  // (or the one that was chosen): looking around a room with many rings used to fetch them all at once.
  const keep = small ? 2 : 4;
  const loaded = new Map();
  const load = (s) => {
    let e = loaded.get(s.id);
    if (e) { e.used = performance.now(); return e; }
    e = { tex: null, used: performance.now(), asset: new pc.Asset(`spot-${s.id}`, 'texture', { url: resolve(small && s.fileS ? s.fileS : s.file) }, { srgb: true, mipmaps: true }) };
    e.asset.ready(() => {
      if (e.dropped) { e.asset.unload(); app.assets.remove(e.asset); return; }
      const t = e.asset.resource; t.addressU = pc.ADDRESS_REPEAT; t.addressV = pc.ADDRESS_CLAMP_TO_EDGE; t.anisotropy = small ? 1 : 4; e.tex = t;
    });
    e.asset.on('error', (err) => { console.warn(`360 photo ${s.file} failed to load:`, err); e.failed = true; });
    app.assets.add(e.asset); app.assets.load(e.asset);
    loaded.set(s.id, e);
    if (loaded.size > keep) {
      const old = [...loaded.entries()].filter(([id]) => id !== s.id && id !== cur?.id).sort((a, b) => a[1].used - b[1].used)[0];
      if (old) {
        if (old[1].tex === panoTex) showTex(null);
        if (old[1].tex || old[1].failed) { old[1].asset.unload(); app.assets.remove(old[1].asset); } else old[1].dropped = true;
        loaded.delete(old[0]);
      }
    }
    return e;
  };

  // the choice, as a button (works for touch and mouse; E on a keyboard)
  const pill = document.createElement('button');
  pill.id = 'spotPill';
  pill.style.cssText = 'position:fixed;left:50%;transform:translateX(-50%);z-index:7;white-space:nowrap;'
    + 'padding:11px 18px;border-radius:999px;border:1px solid rgba(255,255,255,.35);background:rgba(18,18,20,.72);color:#fff;'
    + 'font:500 14px/1 Inter,system-ui,sans-serif;letter-spacing:.01em;backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);'
    + 'cursor:pointer;opacity:0;pointer-events:none;transition:opacity .18s';
  document.getElementById('hud').appendChild(pill);
  let pillText = '';
  const setPill = (text) => {
    if (text === pillText) return;
    pillText = text;
    if (text) pill.innerHTML = `<span style="display:inline-block;width:14px;height:14px;border:2px solid #fff;border-radius:50%;vertical-align:-3px;margin-right:9px"></span>${text}`
      + (hooks.touch ? '' : `<span style="margin-left:10px;padding:2px 6px;border:1px solid rgba(255,255,255,.45);border-radius:5px;font-size:12px">${T.spotKey}</span>`);
    pill.style.opacity = text ? 1 : 0; pill.style.pointerEvents = text ? 'auto' : 'none';
  };

  let mode = 'walk', cur = null, target = null, near = null, fade = 0, t = 0, dur = 1, clock = 0, probe = 0;
  const FAR = 18;                                                        // metres: beyond this a ring is a speck
  const from = new pc.Vec3(), at = new pc.Vec3(), tmp = new pc.Vec3();
  const go = (s) => {
    from.copy(at); cur = s; t = 0;
    dur = Math.min(1.5, Math.max(0.35, from.distance(tmp.set(s.pos[0], s.pos[1], s.pos[2])) / 3.2));
    mode = 'glide'; load(s);
  };
  const leave = () => { if (mode !== 'in' && mode !== 'glide') return; hooks.setEye(at.y); mode = 'out'; };
  const api = {
    get holding() { return mode === 'glide' || mode === 'in'; },
    get mode() { return mode; },
    get current() { return cur && mode !== 'walk' ? cur.id : null; },
    get target() { return target?.id || null; },
    press() {
      if (mode === 'walk' && target) go(target);
      else if (mode === 'in') { if (target) go(target); else leave(); }
    },
    leave,
    goTo(s) { if (s && (mode === 'walk' || mode === 'in')) go(s); },
    // the ring within r metres (on the floor plane) of a point, if there is one in plain sight on that storey
    near(x, y, z, r) {
      let best = null, bd = r;
      for (const s of list) {
        if (s.sight === false || Math.abs((s.floor ?? y) - y) > 1.0) continue;
        const d = Math.hypot(s.pos[0] - x, s.pos[2] - z);
        if (d < bd) { bd = d; best = s; }
      }
      return best;
    },
    // once a frame: eye = where the walking camera is, returns where the camera should be instead (or null)
    frame(dt, c) {
      clock += dt;
      if (mode === 'walk' || mode === 'out') at.copy(c.eye);
      if (mode === 'in' && c.moving) leave();
      if (mode === 'glide') {
        t += dt;
        const k = Math.min(1, t / dur), e = k * k * (3 - 2 * k);
        at.lerp(from, tmp.set(cur.pos[0], cur.pos[1], cur.pos[2]), e);
        fade = Math.max(0, fade - dt / 0.2);
        const img = load(cur);
        if (k >= 1 && fade <= 0 && (img.tex || img.failed)) {
          if (img.failed) { hooks.place(cur.pos[0], cur.floor, cur.pos[2]); hooks.setEye(at.y); mode = 'walk'; }
          else { showTex(img.tex); hooks.place(cur.pos[0], cur.floor, cur.pos[2]); mode = 'in'; }
        }
      } else if (mode === 'in') {
        at.set(cur.pos[0], cur.pos[1], cur.pos[2]);
        fade = Math.min(1, fade + dt / 0.35);
      } else if (mode === 'out') {
        fade = Math.max(0, fade - dt / 0.25);
        if (fade <= 0) mode = 'walk';
      }
      pano.enabled = fade > 0;
      if (pano.enabled) { pano.setPosition(cur.pos[0], cur.pos[1], cur.pos[2]); pm.opacity = fade; pm.update(); }

      // which rings to show, and which one is on offer
      const floorY = mode === 'walk' || mode === 'out' ? c.feetY : cur.floor;
      near = null; let aimed = null, nd = 0.9, na = 7 * Math.PI / 180;
      // A ring can be aimed at and chosen when it is in plain sight: on this storey, within reach of the eye, and
      // with a free straight line from the eye to the ring on the floor (its middle or either edge), asked of the
      // collision model a few rings a frame. The ring under your feet always counts. The line starts below 1.5 m:
      // the collision model ends not far above a head, and a 360 photo may have been taken from higher up.
      const each = Math.max(2, Math.ceil(list.length / 6)), oy = floorY + Math.min(1.5, Math.max(0.6, at.y - floorY));
      for (let n = 0; n < each; n++) {
        const s = list[(probe = (probe + 1) % list.length)];
        const fy = (s.floor ?? floorY) + 0.08, dx = s.pos[0] - at.x, dz = s.pos[2] - at.z, d = Math.hypot(dx, dz);
        if (d < 1.2) { s.sight = true; continue; }
        const px = (-dz / d) * 0.17, pz = (dx / d) * 0.17;
        s.sight = [0, 1, -1].some((k) => hooks.clear(at.x, oy, at.z, s.pos[0] + k * px, fy, s.pos[2] + k * pz));
      }
      for (const s of list) {
        const dx = s.pos[0] - at.x, dz = s.pos[2] - at.z, d = Math.hypot(dx, dz);
        const here = s === cur && mode !== 'walk' && mode !== 'out';
        const see = !here && c.active && Math.abs((s.floor ?? floorY) - floorY) < 1.0 && d < FAR && s.sight !== false;
        if (see) {
          if (mode === 'walk' && d < nd) { nd = d; near = s; }
          const ry = (s.floor ?? floorY) + 0.03 - at.y, len = Math.hypot(d, ry) || 1;
          let ang = Math.acos(Math.min(1, (dx * c.forward.x + ry * c.forward.y + dz * c.forward.z) / len));
          if (c.aim) {   // pointing with a VR controller: the angle is taken from the hand, not the head
            const ax = s.pos[0] - c.aim.o.x, ay = (s.floor ?? floorY) + 0.03 - c.aim.o.y, az = s.pos[2] - c.aim.o.z, al = Math.hypot(ax, ay, az) || 1;
            ang = Math.acos(Math.min(1, (ax * c.aim.d.x + ay * c.aim.d.y + az * c.aim.d.z) / al));
          }
          if (d > 0.5 && ang < na) { na = ang; aimed = s; }
        }
        s.see = see; s.d = d;
      }
      target = near || aimed;
      if (target && (!small || target === near)) load(target);
      for (const s of list) {
        // bright close by, fainter with distance, and still faintly there far away
        const want = !s.see ? 0 : s === target ? 1 : 0.16 + 0.39 * Math.min(1, Math.max(0, (8 - s.d) / 5.5));
        s.shown += (want - s.shown) * Math.min(1, dt * 10);
        const on = s.shown > 0.01;
        if (on !== s.ring.enabled) s.ring.enabled = on;
        if (on) {
          const k = s === target ? 1.22 + 0.06 * Math.sin(clock * 5) : 1;
          s.ring.setLocalScale(k, 1, k);
          if (Math.abs(s.mat.opacity - s.shown) > 0.004) { s.mat.opacity = s.shown; s.mat.update(); }
        }
      }
      setPill(!c.active || mode === 'glide' || mode === 'out' ? '' : mode === 'in' ? (target ? T.spotGo : T.spotLeave) : near ? T.spotHere : aimed ? T.spotGo : '');
      return mode === 'glide' || mode === 'in' ? at : null;
    },
  };
  pill.addEventListener('click', (e) => { e.stopPropagation(); api.press(); });
  return api;
}

const DEFAULTS = {
  title: 'Walkthrough', eyebrow: '', subtitle: '', lang: null,
  splat: 'tour.sog', splatLite: null, splatLod: null, collision: 'collision.glb',
  spawn: { position: [0, 0, 0], yaw: 0 },
  eyeHeight: 1.6, walkSpeed: 1.4, runSpeed: 2.8,
  fov: 75, background: '#0d0d0e',
  stepHeight: 0.28, playerRadius: 0.22,
  bounds: null, path: null, map: null, measureScale: 1,
};

// ---------------------------------------------------------------- device + quality
const touch = matchMedia('(pointer: coarse)').matches || 'ontouchstart' in window;

// ---- full screen (the whole page, so the buttons and maps come along)
const fsElement = () => document.fullscreenElement || document.webkitFullscreenElement || null;
const fullscreenOK = !!(document.fullscreenEnabled || document.webkitFullscreenEnabled);
function toggleFullscreen() {
  if (!fullscreenOK) return;
  if (fsElement()) (document.exitFullscreen || document.webkitExitFullscreen)?.call(document)?.catch?.(() => {});
  else {
    const el = document.documentElement;
    (el.requestFullscreen || el.webkitRequestFullscreen)?.call(el, { navigationUI: 'hide' })?.catch?.(() => {});
  }
}
const FS_ENTER = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/></svg>';
const CLOSE_X = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';
const FS_EXIT = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 4v5H4M20 9h-5V4M15 20v-5h5M4 15h5v5"/></svg>';
function weakDevice() {
  const c = navigator.connection || {};
  if (c.saveData || ['slow-2g', '2g', '3g'].includes(c.effectiveType) || (c.downlink && c.downlink < 4)) return true;
  if (touch) return true;                                       // phones and tablets
  if (navigator.deviceMemory && navigator.deviceMemory <= 4) return true;
  if (navigator.hardwareConcurrency && navigator.hardwareConcurrency <= 4) return true;
  return false;
}
const qualitySetting = () => qs.get('q') || store.get('quality') || 'auto';
const chooseQuality = (tour) => {
  if (!tour.splatLite && !tour.splatLod) return 'high';
  const s = qualitySetting();
  if (s === 'high' || s === 'light') return s;
  return weakDevice() ? 'light' : 'high';
};

// ---------------------------------------------------------------- download with progress + resume
// Flaky wifi drops long downloads; this picks up where it stopped (HTTP range) instead of restarting.
async function download(url, onProgress, tries = 5) {
  let got = 0, total = 0, chunks = [];
  for (let attempt = 0; ; attempt++) {
    try {
      const res = await fetch(url, got ? { headers: { Range: `bytes=${got}-` } } : { cache: 'no-cache' });
      if (got && res.status !== 206) { got = 0; chunks = []; }
      if (!res.ok) throw new Error(`${url} (${res.status})`);
      if (!total) total = parseInt(res.headers.get('content-length') || '0', 10) + got;
      if (!res.body?.getReader) { const b = await res.arrayBuffer(); onProgress(b.byteLength, b.byteLength); return b; }
      const reader = res.body.getReader();
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(value); got += value.byteLength;
        onProgress(got, total);
      }
      return await new Blob(chunks).arrayBuffer();
    } catch (e) {
      if (attempt >= tries - 1) throw e;
      await new Promise((r) => setTimeout(r, 700 * (attempt + 1)));
    }
  }
}

// ---------------------------------------------------------------- GLB collision loader
// Minimal glTF 2.0 binary reader for the collision mesh written by collision.py (one node, no transforms).
function parseGlbTriangles(buf) {
  const dv = new DataView(buf);
  if (dv.getUint32(0, true) !== 0x46546c67) throw new Error('collision file is not a GLB');
  let off = 12, json = null, bin = null;
  while (off < buf.byteLength) {
    const len = dv.getUint32(off, true), type = dv.getUint32(off + 4, true);
    const start = off + 8;
    if (type === 0x4e4f534a) json = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, start, len)));
    else if (type === 0x004e4942) bin = buf.slice(start, start + len);
    off = start + len;
  }
  const positions = [], indices = [];
  let base = 0;
  for (const mesh of json.meshes) for (const prim of mesh.primitives) {
    if (prim.mode !== undefined && prim.mode !== 4) continue;
    const read = (i) => {
      const acc = json.accessors[i], view = json.bufferViews[acc.bufferView];
      const C = { 5121: Uint8Array, 5123: Uint16Array, 5125: Uint32Array, 5126: Float32Array }[acc.componentType];
      const n = acc.count * ({ SCALAR: 1, VEC3: 3 }[acc.type] || 1);
      return new C(bin.slice((view.byteOffset || 0) + (acc.byteOffset || 0)), 0, n);
    };
    const pos = read(prim.attributes.POSITION);
    for (let i = 0; i < pos.length; i++) positions.push(pos[i]);
    const count = pos.length / 3;
    const idx = prim.indices !== undefined ? read(prim.indices) : Uint32Array.from({ length: count }, (_, i) => i);
    for (let i = 0; i < idx.length; i++) indices.push(idx[i] + base);
    base += count;
  }
  return { vertices: new Float32Array(positions), indices: new Uint32Array(indices) };
}

// ---------------------------------------------------------------- main
async function main() {
  const { url: tourUrl, json, id: tourId } = await resolveTourUrl();
  const tour = { ...DEFAULTS, ...json };
  const lang = qs.get('lang') || tour.lang || (navigator.language || 'en').slice(0, 2);
  T = STRINGS[lang] || STRINGS.en;
  document.documentElement.lang = STRINGS[lang] ? lang : 'en';
  // a tour can have a last day (set in Viztus Studio, "expires": "2026-12-31"); after it the link only says so
  if (tour.expires && new Date().toLocaleDateString('sv-SE') > String(tour.expires).slice(0, 10)) {
    throw Object.assign(new Error(T.expired), { plain: true, title: tour.title });
  }
  document.title = tour.title;
  // Start screen. Most tours sit inside a listing page that already shows the name and address, so the studio can
  // choose the minimal one: just the button and how to move. "full" is the stand-alone screen with title, rooms and map.
  // (?intro=minimal or ?intro=full overrides the tour's own choice.)
  const introMode = ['minimal', 'full'].includes(qs.get('intro')) ? qs.get('intro') : tour.intro === 'minimal' ? 'minimal' : 'full';
  document.body.classList.toggle('intro-minimal', introMode === 'minimal');
  $('title').textContent = tour.title;
  $('eyebrow').textContent = tour.eyebrow || '';
  $('subtitle').textContent = tour.subtitle || '';
  $('enterLabel').textContent = T.loading;
  $('keys').innerHTML = howToHTML({ touch, gyro: touch && Gyro.supported, T });
  const resolve = (f) => new URL(f, tourUrl).href;

  // ---- floor map (drawn while everything else loads)
  let mapLarge = null, mapSmall = null, pendingRoom = qs.get('room');
  let goToRoom = null;  // set once the player exists
  if (tour.map && tour.map.rooms?.length) {
    const pick = (id, from) => {
      if (!id) { if (from === 'small') pause(); return; }
      if (goToRoom) goToRoom(id);
      else {  // still loading: remember the choice and show it as where you'll start
        pendingRoom = id; mapLarge.current = id;
        document.querySelectorAll('.room-chip').forEach((b) => b.classList.toggle('chosen', b.dataset.room === id));
      }
    };
    mapLarge = new TourMap($('mapLarge'), tour.map, { onPick: pick });
    mapLarge.mode = 'large';
    mapSmall = new TourMap($('mapSmall'), tour.map, { onPick: pick });
    mapSmall.mode = 'small';
    // turn the house so it's seen the way you'll look into it
    const first = mapLarge.rooms.find((r) => r.id === pendingRoom || (r.name || '').toLowerCase() === String(pendingRoom || '').toLowerCase())
      || mapLarge.room(tour.map.startRoom);
    const yaw0 = first?.start ? first.start.yaw || 0 : tour.spawn?.yaw || 0;
    mapLarge.faceView(yaw0); mapSmall.faceView(yaw0);
    // storey pickers: the big map (whole house before you enter, your storey once inside) and the small one
    const levels = tour.map.levels || [];
    if (levels.length > 1) {
      const opts = levels.map((_, i) => `<option value="${i}">${T.floor} ${i + 1}</option>`).join('');
      $('mapFloor').innerHTML = `<option value="all">${T.wholeHouse}</option>` + opts;
      $('miniFloor').innerHTML = opts;
      $('mapFloor').classList.remove('hidden');
      $('miniFloor').classList.remove('hidden');
      $('mapFloor').addEventListener('change', (e) => { mapLarge.only = e.target.value === 'all' ? null : +e.target.value; });
      $('miniFloor').addEventListener('change', (e) => { mapSmall.only = +e.target.value; mapSmall.pinnedFrom = mapSmall.hereLevel; });
      for (const el of [$('mapFloor'), $('miniFloor')]) el.addEventListener('pointerdown', (e) => e.stopPropagation());
    }
    $('introMap').classList.remove('hidden');
    $('intro').classList.add('with-map');
    $('mapHint').textContent = touch ? T.mapHintTouch : T.mapHint;
    // room buttons, by storey
    const rooms = mapLarge.rooms;
    const groups = levels.map((_, li) => rooms.filter((r) => r.level === li));
    $('roomList').innerHTML = groups.map((g, li) => !g.length ? '' :
      `<div class="room-group">${levels.length > 1 ? `<span class="room-floor">${T.floor} ${li + 1}</span>` : ''}${g.map((r) =>
        `<button class="room-chip${r.id === tour.map.startRoom ? ' start' : ''}" data-room="${r.id}">${(r.name || '').replace(/</g, '&lt;')}${r.id === tour.map.startRoom ? `<em>${T.start}</em>` : ''}</button>`).join('')}</div>`).join('');
    $('roomsTitle').textContent = T.goTo;
    $('rooms').classList.remove('hidden');
    $('roomList').addEventListener('click', (e) => { const b = e.target.closest('[data-room]'); if (b) pick(b.dataset.room, 'large'); });
    $('roomList').addEventListener('mouseover', (e) => { const b = e.target.closest('[data-room]'); mapLarge.hover = b ? b.dataset.room : null; });
    $('roomList').addEventListener('mouseleave', () => { mapLarge.hover = null; });
  }
  let last = performance.now();
  const mapLoop = (now) => {
    const dt = Math.min(0.1, (now - last) / 1000); last = now;
    if (mapLarge && !$('intro').classList.contains('hidden')) mapLarge.draw(dt);
    else if (mapSmall && !$('miniWrap').classList.contains('hidden')) {
      // the small map follows you onto another storey unless you picked one to look at
      const here = mapSmall.hereLevel;
      if (mapSmall.only !== null && mapSmall.pinnedFrom !== here) mapSmall.only = null;
      if (document.activeElement !== $('miniFloor')) $('miniFloor').value = String(mapSmall.only ?? here);
      mapSmall.draw(dt);
    }
    requestAnimationFrame(mapLoop);
  };
  requestAnimationFrame(mapLoop);

  // ---- quality
  let quality = chooseQuality(tour);
  // anonymous visit statistics (where people walk and look), if the page names a stats service
  const STATS_URL = document.querySelector('meta[name="intus-stats"]')?.content || '';
  const recorder = statsEnabled(STATS_URL) && tourId && /^[a-z0-9][a-z0-9-]{0,59}$/.test(tourId)
    ? new VisitRecorder({ url: STATS_URL, tour: tourId, device: touch ? 'touch' : 'desktop', lang: document.documentElement.lang }) : null;
  if (tour.splatLite || tour.splatLod) {
    $('quality').classList.remove('hidden');
    $('qualityLabel').textContent = T.quality;
    const seg = $('qualitySeg');
    seg.innerHTML = [['auto', T.qAuto], ['high', T.qHigh], ['light', T.qLight]]
      .map(([v, l]) => `<button data-q="${v}">${l}</button>`).join('');
    const mark = () => [...seg.children].forEach((b) => b.classList.toggle('on', b.dataset.q === qualitySetting()));
    mark();
    seg.addEventListener('click', (e) => {
      const b = e.target.closest('[data-q]'); if (!b) return;
      store.set('quality', b.dataset.q);
      mark();
      const want = chooseQuality(tour);
      if (want !== quality) switchQuality?.(want);
    });
  }
  let switchQuality = null;

  // ---- downloads, all in parallel
  const progressBar = $('progress').firstElementChild;
  const progressText = $('progressText');
  const showProgress = (got, total) => {
    if (!total) return;
    $('progress').classList.remove('indeterminate');
    progressBar.style.width = `${Math.min(100, (got / total) * 100).toFixed(1)}%`;
    progressText.textContent = `${(got / 1e6).toFixed(1)} / ${(total / 1e6).toFixed(1)} ${T.mb}`;
  };
  $('progress').classList.add('indeterminate');
  const splatFile = () => (quality === 'light' && tour.splatLite ? tour.splatLite : tour.splat);
  // A streamed tour (lod/lod-meta.json, made by publish_tour.py) is loaded by the engine itself, in chunks, finer
  // near the visitor and coarser far away (?lod=off uses the single tour.sog instead).
  const useLod = !!tour.splatLod && qs.get('lod') !== 'off';
  const splatData = useLod ? null : download(resolve(splatFile()), showProgress);
  const collisionData = tour.collision
    ? fetch(resolve(tour.collision)).then((r) => (r.ok ? r.arrayBuffer() : null)).catch(() => null)
    : Promise.resolve(null);
  // the tour's sight model: the walls that hide a 360 spot's ring (made with the spots; older tours have none)
  const wallData = tour.screen && tour.spots?.length && !tour.spotsOff
    ? fetch(resolve(tour.screen)).then((r) => (r.ok ? r.arrayBuffer() : null)).catch(() => null)
    : Promise.resolve(null);
  const [pc, { default: RAPIER }] = await libs;

  // ---- PlayCanvas app
  const canvas = $('c');
  const app = new pc.Application(canvas, {
    graphicsDeviceOptions: { antialias: false, alpha: false, powerPreference: 'high-performance' },
  });
  // The canvas fills the window through CSS (inset: 0). PlayCanvas' own fill-window mode copies
  // window.innerWidth/innerHeight into inline pixel sizes when 'resize' fires, and phones often fire
  // it before those numbers have changed, so the view stayed stretched or squeezed after turning the
  // device. Instead the drawing buffer follows the canvas' real size, checked every frame.
  app.setCanvasFillMode(pc.FILLMODE_NONE);
  app.setCanvasResolution(pc.RESOLUTION_AUTO);
  canvas.style.width = ''; canvas.style.height = '';
  // adaptive resolution: drop the render scale when frames get slow, raise it again when there's room
  const baseRatio = Math.min(window.devicePixelRatio || 1, touch ? 1.5 : 2);
  let renderScale = quality === 'light' ? 0.85 : 1;
  const minScale = Math.max(0.5, 0.75 / baseRatio);
  const applyScale = () => { app.graphicsDevice.maxPixelRatio = baseRatio * renderScale; app.updateCanvasSize(); };
  applyScale();
  window.addEventListener('resize', () => app.updateCanvasSize());
  app.start();

  // A device short of memory can take the graphics away from the page. The engine builds them up again when the
  // browser gives them back; when it does not (or on a phone, where what comes back is not always whole), say so
  // and offer a way back instead of leaving a black picture.
  {
    let note = null, timer = 0;
    const show = () => {
      if (note) return;
      note = document.createElement('button');
      note.id = 'lostNote';
      note.style.cssText = 'position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);z-index:30;padding:14px 20px;border-radius:14px;'
        + 'border:1px solid rgba(255,255,255,.35);background:rgba(18,18,20,.88);color:#fff;font:500 15px/1.4 Inter,system-ui,sans-serif;cursor:pointer;text-align:center';
      note.innerHTML = `${T.lost}<br><span style="display:inline-block;margin-top:8px;padding:6px 14px;border-radius:999px;background:#fff;color:#141414">${T.lostReload}</span>`;
      note.addEventListener('click', () => location.reload());
      document.body.appendChild(note);
    };
    canvas.addEventListener('webglcontextlost', () => { clearTimeout(timer); timer = setTimeout(show, touch ? 600 : 2500); });
    canvas.addEventListener('webglcontextrestored', () => { if (!touch) { clearTimeout(timer); note?.remove(); note = null; } });
  }

  const camera = new pc.Entity('camera');
  camera.addComponent('camera', {
    clearColor: new pc.Color().fromString(tour.background),
    fov: tour.fov, nearClip: 0.05, farClip: 500,
  });
  // the camera sits on a rig: in VR the headset moves the camera and the rig is where the walker stands
  const rig = new pc.Entity('rig');
  app.root.addChild(rig);
  rig.addChild(camera);

  const loadSplat = async (buf, file) => {
    // the PLY reader streams a Response, the SOG reader takes the bytes
    const asset = new pc.Asset(`tour-${file}`, 'gsplat', { url: resolve(file), filename: file, contents: /\.ply$/i.test(file) ? new Response(buf) : buf });
    await new Promise((ok, fail) => {
      asset.ready(ok);
      asset.on('error', (e) => fail(new Error(`splat: ${e}`)));
      app.assets.add(asset);
      app.assets.load(asset);
    });
    return asset;
  };

  // ---- physics + collision
  await RAPIER.init();
  const world = new RAPIER.World({ x: 0, y: 0, z: 0 });
  let tris = null;
  try {
    const buf = await collisionData;
    if (buf) tris = parseGlbTriangles(buf);
  } catch (e) { console.warn('Collision mesh failed to load:', e); }
  if (tris && tris.indices.length) world.createCollider(RAPIER.ColliderDesc.trimesh(tris.vertices, tris.indices));
  else world.createCollider(RAPIER.ColliderDesc.cuboid(1000, 0.05, 1000).setTranslation(0, -0.05, 0));

  // a world of its own for the sight model: it is asked about lines of sight and never stands in a walker's way
  let walls = null, sight = null;
  try {
    const buf = await wallData;
    if (buf) walls = parseGlbTriangles(buf);
    if (walls?.indices.length) {
      sight = new RAPIER.World({ x: 0, y: 0, z: 0 });
      sight.createCollider(RAPIER.ColliderDesc.trimesh(walls.vertices, walls.indices));
      sight.step();
    } else walls = null;
  } catch (e) { console.warn('Sight model failed to load:', e); walls = null; sight = null; }

  // How many splats may be drawn at once, and how fast detail falls off with distance (a visit can override
  // them with ?budget=1500000&lodBase=5&lodMul=1.6, for trying a tour out).
  const lodBudget = () => Math.round(Number(qs.get('budget')) || (quality === 'light' ? (touch ? 450_000 : 800_000) : (touch ? 1_200_000 : 3_000_000)));
  const lodBase = Number(qs.get('lodBase')) || 5, lodMul = Number(qs.get('lodMul')) || 1.5;
  let splatAsset;
  if (useLod) {
    splatAsset = new pc.Asset('tour-lod', 'gsplat', { url: resolve(tour.splatLod), filename: 'lod-meta.json' });
    await new Promise((ok, fail) => {
      splatAsset.ready(ok);
      splatAsset.on('error', (e) => fail(new Error(`splat: ${e}`)));
      app.assets.add(splatAsset);
      app.assets.load(splatAsset);
    });
  } else splatAsset = await loadSplat(await splatData, splatFile());
  const splat = new pc.Entity('splat');
  splat.addComponent('gsplat', useLod ? { asset: splatAsset, lodBaseDistance: lodBase, lodMultiplier: lodMul } : { asset: splatAsset });
  splat.setEulerAngles(0, 0, 180);   // PLY/SOG data -> engine space (PlayCanvas convention)
  app.root.addChild(splat);
  if (useLod) {
    const g = app.scene.gsplat;
    g.splatBudgetMode = 'limit';      // distance decides the detail; the budget is a ceiling, not a target
    g.splatBudget = lodBudget();
    g.lodBehindPenalty = 3;           // what is behind the visitor is drawn coarse (and not at all when out of view)
    // let the first chunks arrive before the visitor can step in (a few seconds at most)
    const t0 = performance.now();
    while (performance.now() - t0 < 12000 && !((app.stats.frame.gsplats || 0) > 20000)) await new Promise((r) => setTimeout(r, 100));
  }

  switchQuality = async (want) => {
    if (useLod) {   // same tour, a different ceiling: nothing to download
      quality = want;
      app.scene.gsplat.splatBudget = lodBudget();
      renderScale = Math.min(1, want === 'light' ? Math.max(renderScale, 0.85) : renderScale); applyScale();
      return;
    }
    const prev = quality;
    quality = want;
    $('qualitySeg').classList.add('busy');
    try {
      const file = splatFile();
      const asset = await loadSplat(await download(resolve(file), () => {}), file);
      const old = splatAsset;
      splat.gsplat.asset = asset;
      splatAsset = asset;
      app.assets.remove(old); old.unload();
      renderScale = Math.min(1, renderScale + (want === 'light' ? 0.15 : 0)); applyScale();
    } catch (e) { console.warn(e); quality = prev; }
    $('qualitySeg').classList.remove('busy');
  };


  // ---- player
  const R = tour.playerRadius;
  const HALF = Math.max(0.1, (1.75 - 2 * R) / 2);      // capsule ~1.75 m tall
  const CENTER = HALF + R;                              // feet -> capsule centre
  const body = world.createRigidBody(RAPIER.RigidBodyDesc.kinematicPositionBased());
  const collider = world.createCollider(RAPIER.ColliderDesc.capsule(HALF, R), body);
  const kcc = world.createCharacterController(0.02);
  kcc.setUp({ x: 0, y: 1, z: 0 });
  kcc.enableAutostep(tour.stepHeight, 0.05, false);
  kcc.enableSnapToGround(0.35);
  kcc.setMaxSlopeClimbAngle((55 * Math.PI) / 180);
  kcc.setMinSlopeSlideAngle((65 * Math.PI) / 180);
  kcc.setSlideEnabled(true);

  // what the visitor is looking at: first wall/floor along the view (for the look heat map)
  const castView = (o, d) => {
    const hit = world.castRayAndGetNormal(new RAPIER.Ray({ x: o[0], y: o[1], z: o[2] }, { x: d[0], y: d[1], z: d[2] }), 25, true,
      undefined, undefined, collider);
    if (!hit) return null;
    const t = hit.timeOfImpact;
    return { p: [o[0] + d[0] * t, o[1] + d[1] * t, o[2] + d[2] * t], n: [hit.normal.x, hit.normal.y, hit.normal.z] };
  };
  const feet = new pc.Vec3(), prevFeet = new pc.Vec3(), drawFeet = new pc.Vec3();
  let yaw = 0, pitch = 0, vy = 0, fly = false, smoothEye = null;
  const gyro = new Gyro();
  const place = (x, y, z, yw = yaw, pt = 0) => {
    if (gyro.on) gyro.setYaw(yw);
    feet.set(x, y + 0.02, z); prevFeet.copy(feet);
    yaw = yw; pitch = pt; vy = 0; smoothEye = null;
    body.setTranslation({ x, y: y + CENTER + 0.02, z }, true);
    body.setNextKinematicTranslation({ x, y: y + CENTER + 0.02, z });
  };
  // where the tour starts: the room marked as start in the studio, else the spawn point
  const startRoom = mapLarge?.room(tour.map?.startRoom) || null;
  const respawn = () => {
    if (startRoom?.start) {
      const [x, y, z] = startRoom.start.position;
      place(x, y, z, startRoom.start.yaw || 0, 0);
    } else {
      const [x, y, z] = tour.spawn.position;
      place(x, y, z, tour.spawn.yaw || 0, tour.spawn.pitch || 0);
    }
  };
  respawn();
  goToRoom = (id) => {
    const r = mapLarge?.room(id);
    if (!r?.start) return;
    const [x, y, z] = r.start.position;
    place(x, y, z, r.start.yaw || 0, 0);
    currentRoom = null;
    start();
  };
  if (pendingRoom) {
    const r = mapLarge?.rooms.find((q) => q.id === pendingRoom || (q.name || '').toLowerCase() === String(pendingRoom).toLowerCase());
    if (r?.start) { const [x, y, z] = r.start.position; place(x, y, z, r.start.yaw || 0); }
  }

  // ---- 360 spots (optional)
  const spots = makeSpots(pc, app, tour, resolve, T, {
    touch, light: () => quality === 'light', off: qs.get('spots') === 'off',
    // is b in plain sight from a? (nothing of the building or its furniture on the straight line between them)
    tris, walls,
    clear: (ax, ay, az, bx, by, bz) => {
      const dx = bx - ax, dy = by - ay, dz = bz - az, len = Math.hypot(dx, dy, dz);
      if (len < 0.3) return true;
      const ray = new RAPIER.Ray({ x: ax, y: ay, z: az }, { x: dx / len, y: dy / len, z: dz / len });
      if (world.castRay(ray, len - 0.15, true, undefined, undefined, collider)) return false;
      return !(sight && sight.castRay(ray, len - 0.15, true));
    },
    place: (x, y, z) => place(x, y, z, yaw, pitch),
    setEye: (y) => { smoothEye = y; },
  });

  // ---- debug collision overlay (edit mode, key G)
  let overlay = null;
  if (EDIT && tris) {
    const mesh = new pc.Mesh(app.graphicsDevice);
    mesh.setPositions(tris.vertices);
    mesh.setIndices(tris.indices);
    mesh.update();
    mesh.generateWireframe();
    const mat = new pc.StandardMaterial();
    mat.emissive = new pc.Color(1, 0.45, 0.1);
    mat.useLighting = false;
    mat.update();
    const mi = new pc.MeshInstance(mesh, mat);
    mi.renderStyle = pc.RENDERSTYLE_WIREFRAME;
    overlay = new pc.Entity('collision');
    overlay.addComponent('render', { meshInstances: [mi] });
    overlay.enabled = false;
    app.root.addChild(overlay);
  }

  // ---- input
  const keys = new Set();
  const stick = { x: 0, y: 0 };
  let active = false;
  let inXr = false, xrHeading = 0, snapLatch = false;
  let measure = null;
  addEventListener('keydown', (e) => {
    if (!active) return;
    if (measure && e.code === 'KeyM' && !e.metaKey && !e.ctrlKey) { e.preventDefault(); if (!e.repeat) toggleMeasure(); return; }
    if (measure?.on) {
      if (e.code === 'Escape') { if (!measure.cancel()) toggleMeasure(); }
      if (e.code === 'Backspace' || e.code === 'Delete') measure.undo();
      return;
    }
    keys.add(e.code);
    if (e.code === 'KeyE' && !e.repeat && spots && !(EDIT && fly)) spots.press();
    if (e.code === 'KeyR') { spots?.leave(); respawn(); }
    if (e.code === 'KeyK' && mapSmall) {
      const shown = !$('miniWrap').classList.toggle('hidden');
      store.set('minimap', shown ? 'on' : 'off');
    }
    if (EDIT && e.code === 'KeyF') { fly = !fly; vy = 0; }
    else if (e.code === 'KeyF' && !e.repeat && !e.metaKey && !e.ctrlKey) toggleFullscreen();
    if (EDIT && e.code === 'KeyG' && overlay) overlay.enabled = !overlay.enabled;
    if (EDIT && e.code === 'KeyP') {
      const spawn = { position: [+feet.x.toFixed(3), +feet.y.toFixed(3), +feet.z.toFixed(3)], yaw: +yaw.toFixed(1) };
      navigator.clipboard?.writeText(`"spawn": ${JSON.stringify(spawn)}`);
      console.log('spawn', JSON.stringify(spawn));
      flash(`Copied spawn ${JSON.stringify(spawn)}`);
    }
  });
  addEventListener('keyup', (e) => keys.delete(e.code));
  addEventListener('blur', () => keys.clear());

  let lockChangedAt = 0;
  document.addEventListener('pointerlockchange', () => { lockChangedAt = performance.now(); });
  const look = (dx, dy, k) => {
    yaw -= dx * k;
    pitch = Math.max(-85, Math.min(85, pitch - dy * k));
  };
  document.addEventListener('mousemove', (e) => {
    // (Chrome sometimes reports a huge jump when the lock starts or ends - ignore those)
    if (document.pointerLockElement === canvas && performance.now() - lockChangedAt > 150
      && Math.abs(e.movementX) < 250 && Math.abs(e.movementY) < 250) look(e.movementX, e.movementY, 0.12);
  });

  // touch: joystick on the left, drag anywhere else to look
  const stickEl = $('stick'), knob = $('knob'), stickZone = $('stickZone');
  buildStick(stickEl, 112);
  buildKeypad($('keypad'));
  let stickId = null, lookId = null, lx = 0, ly = 0;
  // The stick works from anywhere in the lower-left corner: a thumb that lands beside it
  // (or where the system keeps touches near the screen edge to itself) still steers.
  // Landing outside the drawn stick moves the stick under the thumb until it lets go.
  let sx = 0, sy = 0, sr = 56;
  const stickStart = (t) => {
    stickEl.style.transform = '';
    const r = stickEl.getBoundingClientRect();
    sr = r.width / 2; sx = r.left + sr; sy = r.top + sr;
    if (Math.hypot(t.clientX - sx, t.clientY - sy) > sr + 12) {
      const nx = Math.min(Math.max(t.clientX, sr + 8), innerWidth - sr - 8), ny = Math.min(Math.max(t.clientY, sr + 8), innerHeight - sr - 8);
      stickEl.style.transform = `translate(${nx - sx}px, ${ny - sy}px)`;
      sx = nx; sy = ny;
    }
    stickMove(t);
  };
  const stickMove = (t) => {
    let x = (t.clientX - sx) / sr;
    let y = (t.clientY - sy) / sr;
    const m = Math.hypot(x, y); if (m > 1) { x /= m; y /= m; }
    stick.x = x; stick.y = y;
    knob.style.transform = `translate(${x * 20}px, ${y * 20}px)`;
  };
  stickZone.addEventListener('touchstart', (e) => {
    e.preventDefault();
    if (stickId !== null && [...e.touches].some((t) => t.identifier === stickId)) return;   // already steering
    stickId = e.changedTouches[0].identifier; stickStart(e.changedTouches[0]);
  }, { passive: false });
  canvas.addEventListener('touchstart', (e) => { const t = e.changedTouches[0]; lookId = t.identifier; lx = t.clientX; ly = t.clientY; }, { passive: true });
  addEventListener('touchmove', (e) => {
    for (const t of e.changedTouches) {
      if (t.identifier === stickId) stickMove(t);
      else if (t.identifier === lookId) {
        if (gyro.on) gyro.turn(-(t.clientX - lx) * 0.25); else look(t.clientX - lx, t.clientY - ly, 0.25);
        lx = t.clientX; ly = t.clientY;
      }
    }
  }, { passive: true });
  const touchEnd = (e) => {
    for (const t of e.changedTouches) {
      if (t.identifier === stickId) { stickId = null; stick.x = stick.y = 0; knob.style.transform = ''; stickEl.style.transform = ''; }
      if (t.identifier === lookId) lookId = null;
    }
  };
  addEventListener('touchend', touchEnd);
  addEventListener('touchcancel', touchEnd);

  // ---- enter / pause
  const intro = $('intro'), enter = $('enter');
  enter.disabled = false;
  $('enterLabel').textContent = touch ? T.tapEnter : T.enter;
  $('progress').classList.add('hidden');
  progressText.textContent = '';
  document.body.classList.add('ready');
  const showMini = () => { if (mapSmall && store.get('minimap') !== 'off') $('miniWrap').classList.remove('hidden'); };
  let entered = false;
  function start() {
    active = true; entered = true;
    mapSmall?.faceView(yaw);
    intro.classList.add('hidden');
    $('hud').classList.remove('hidden');
    showMini();
    if (touch) stickZone.classList.remove('hidden');
    else { $('keypad').classList.remove('hidden'); canvas.requestPointerLock?.(); }
  }
  function pause() {
    if (measure?.on) measure.setOn(false);
    active = false; keys.clear();
    if (mapLarge && entered) {  // inside the tour: the big map shows the storey you're on, turned the way you look
      mapLarge.faceView(yaw);
      mapLarge.only = mapLarge.hereLevel;
      if ($('mapFloor').options.length) $('mapFloor').value = String(mapLarge.only);
    }
    $('enterLabel').textContent = T.resume;
    intro.classList.remove('hidden');
    $('hud').classList.add('hidden');
    if (touch) stickZone.classList.add('hidden');
    if (document.pointerLockElement) document.exitPointerLock?.();
  }
  enter.addEventListener('click', start);
  canvas.addEventListener('click', () => { if (active && !touch && !measure?.on && document.pointerLockElement !== canvas) canvas.requestPointerLock?.(); });
  // a click while looking around takes the 360 spot on offer
  canvas.addEventListener('click', () => { if (active && !touch && !measure?.on && document.pointerLockElement === canvas && performance.now() - lockChangedAt > 400 && spots?.target) spots.press(); });
  document.addEventListener('pointerlockchange', () => {
    if (!touch && document.pointerLockElement !== canvas && active && !EDIT && !measure?.on) pause();
  });

  $('badgeTitle').textContent = tour.title;
  const hint = $('hint');
  hint.textContent = touch ? T.hintTouch : T.hint;
  setTimeout(() => { hint.style.opacity = 0; }, 7000);
  const flash = (msg) => { hint.textContent = msg; hint.style.opacity = 1; setTimeout(() => { hint.style.opacity = 0; }, 2500); };
  // full screen. Where the browser can't do it for a page (any browser on iPhone), the button explains
  // how to get it from the home screen instead; opened from there it's already full screen, so no button.
  const standalone = navigator.standalone || matchMedia('(display-mode: standalone), (display-mode: fullscreen)').matches;
  if (!fullscreenOK && !standalone) {
    const fb = $('fsBtn'), help = $('fsHelp');
    fb.classList.remove('hidden');
    $('hud').classList.add('has-round');
    fb.innerHTML = FS_ENTER; fb.title = T.fullscreen.replace(/ \(F\)$/, ''); fb.setAttribute('aria-label', fb.title);
    $('fsHelpTitle').textContent = T.fsHelpTitle; $('fsHelpText').textContent = T.fsHelp;
    $('fsHelpX').innerHTML = CLOSE_X; $('fsHelpX').setAttribute('aria-label', T.close);
    const setHelp = (open) => { help.classList.toggle('hidden', !open); fb.setAttribute('aria-pressed', String(open)); };
    fb.addEventListener('click', (e) => { e.stopPropagation(); setHelp(help.classList.contains('hidden')); });
    $('fsHelpX').addEventListener('click', () => setHelp(false));
    addEventListener('pointerdown', (e) => { if (!help.classList.contains('hidden') && !help.contains(e.target) && e.target !== fb && !fb.contains(e.target)) setHelp(false); });
  }
  if (fullscreenOK) {
    const fb = $('fsBtn');
    fb.classList.remove('hidden');
    $('hud').classList.add('has-round');
    const sync = () => {
      const on = !!fsElement();
      fb.innerHTML = on ? FS_EXIT : FS_ENTER;
      fb.title = on ? T.fullscreenExit : T.fullscreen;
      fb.setAttribute('aria-label', fb.title); fb.setAttribute('aria-pressed', String(on));
    };
    sync();
    document.addEventListener('fullscreenchange', sync);
    document.addEventListener('webkitfullscreenchange', sync);
    fb.addEventListener('click', toggleFullscreen);
  }
  if (touch && Gyro.supported) {
    const btn = $('gyroBtn');
    btn.innerHTML = PHONE_FLIP;
    btn.classList.remove('hidden');
    $('hud').classList.add('has-round');
    btn.title = T.gyro; btn.setAttribute('aria-label', T.gyro);
    btn.addEventListener('click', async () => {
      if (gyro.on) { gyro.disable(); pitch = 0; btn.classList.remove('on'); btn.setAttribute('aria-pressed', 'false'); flash(T.gyroOff); return; }
      try {
        await gyro.enable(yaw);
        if (recorder) recorder.gyro = true;
        btn.classList.add('on'); btn.setAttribute('aria-pressed', 'true'); flash(T.gyroOn);
      } catch (e) { flash(e.message === 'denied' ? T.gyroDenied : T.gyroNone); }
    });
  }
  if (EDIT) $('dev').classList.remove('hidden');

  // ---- measuring: freeze the view, click two points (M or the ruler button)
  measure = new Measure({
    pc, app, camera, splat, cast: castView,
    T: { ...T, measureTip: touch ? T.measureTipTouch : T.measureTip, measureKeyShort: touch ? '' : T.measureKeyShort },
    lang: document.documentElement.lang, planAngle: tour.map?.angle || 0, scale: tour.measureScale || 1,
    onToggle: () => toggleMeasure(),
  });
  $('tools').classList.remove('hidden');
  // the tools drawer at the right edge (measuring now; room for more later)
  const drawer = $('drawer');
  let drawerWasOpen = false;
  const setDrawer = (open) => {
    drawer.classList.toggle('open', open);
    $('drawerTab').setAttribute('aria-expanded', String(open));
    $('drawerTab').title = T.tools;
  };
  $('drawerTitle').textContent = T.tools;
  drawer.classList.remove('hidden');
  $('drawerTab').addEventListener('click', (e) => { e.currentTarget.blur(); setDrawer(!drawer.classList.contains('open')); });
  for (const ev of ['pointerdown', 'click']) drawer.addEventListener(ev, (e) => e.stopPropagation());
  function toggleMeasure() {
    if (!active) return;
    const on = !measure.on;
    keys.clear();
    if (on) { drawerWasOpen = drawer.classList.contains('open'); setDrawer(true); } else setDrawer(drawerWasOpen);
    measure.setOn(on);
    if (on) {
      if (document.pointerLockElement) document.exitPointerLock?.();
      if (gyro.on) { gyro.disable(); pitch = 0; $('gyroBtn').classList.remove('on'); $('gyroBtn').setAttribute('aria-pressed', 'false'); }
      stickZone.classList.add('hidden');
      flash(touch ? T.measureFirstTouch : T.measureFirst);
    } else {
      if (touch) stickZone.classList.remove('hidden');
      else canvas.requestPointerLock?.();
    }
  }
  {
    // mouse: move = crosshair, click = point, drag = look around; touch: tap = point (drag looks, as always)
    let down = null;
    const at = (e) => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
    canvas.addEventListener('pointerdown', (e) => { if (measure.on) down = { x: e.clientX, y: e.clientY, moved: false, lx: e.clientX, ly: e.clientY }; });
    canvas.addEventListener('pointermove', (e) => {
      if (!measure.on) return;
      if (down) {
        if (Math.hypot(e.clientX - down.x, e.clientY - down.y) > 5) down.moved = true;
        if (down.moved && e.pointerType === 'mouse') { look(e.clientX - down.lx, e.clientY - down.ly, 0.18); down.lx = e.clientX; down.ly = e.clientY; }
        if (down.moved) return;
      }
      if (e.pointerType === 'mouse') measure.move(...at(e), e.shiftKey);
    });
    canvas.addEventListener('pointerup', (e) => {
      const d = down; down = null;
      if (!measure.on || !d || d.moved || e.button !== 0) return;
      measure.click(...at(e), e.shiftKey);
    });
    canvas.addEventListener('pointerleave', () => { if (measure.on && !down) measure.cross.classList.add('hidden'); });
    canvas.addEventListener('contextmenu', (e) => { if (measure.on) { e.preventDefault(); measure.cancel(); } });
  }

  // ---- rooms: which one are we in?
  let currentRoom = null, toastT = null;
  const updateRoom = () => {
    if (!mapLarge) return;
    const id = mapLarge.roomAt(feet.x, feet.y, feet.z);
    if (id && id !== currentRoom) {
      const changed = currentRoom !== null;
      currentRoom = id;
      const name = mapLarge.room(id)?.name || '';
      $('badgeRoom').textContent = name;
      $('badgeRoom').classList.toggle('hidden', !name);
      if (changed && active && name) {
        const t = $('roomToast');
        t.textContent = name; t.classList.add('show');
        clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove('show'), 1800);
      }
    }
    for (const m of [mapLarge, mapSmall]) {
      m.current = currentRoom; m.feet = [drawFeet.x, drawFeet.y, drawFeet.z]; m.yaw = yaw;
    }
  };

  // ---- simulation
  const STEP = 1 / 60;
  let acc = 0, ema = 1 / 60, lastAdjust = performance.now(), roomT = 0;
  const forward = new pc.Vec3(), right = new pc.Vec3(), move = new pc.Vec3(), tmp = new pc.Vec3();
  const minY = tour.bounds ? tour.bounds.min[1] - 3 : -20;

  // light up the keys (and the joystick arrows) for the way you're moving
  const dirEls = [...document.querySelectorAll('#keypad [data-dir], #stick [data-dir]')];
  let dirState = '';
  const showDirections = () => {
    const k = (...c) => active && c.some((x) => keys.has(x));
    const d = {
      f: k('KeyW', 'ArrowUp') || stick.y < -0.35, b: k('KeyS', 'ArrowDown') || stick.y > 0.35,
      l: k('KeyA', 'ArrowLeft') || stick.x < -0.35, r: k('KeyD', 'ArrowRight') || stick.x > 0.35,
    };
    const st = `${+d.f}${+d.b}${+d.l}${+d.r}`;
    if (st === dirState) return;
    dirState = st;
    for (const el of dirEls) el.classList.toggle('on', d[el.dataset.dir]);
    $('keypad').classList.toggle('active', st !== '0000');
  };

  // ---- VR (WebXR): "Enter VR" shows when the headset can do it and the tour is streamed (the splat ceiling keeps it light)
  const xrPad = { mx: 0, my: 0, tx: 0, ty: 0 };
  const readXrPad = () => {
    let mx = 0, my = 0, tx = 0, ty = 0;
    for (const src of app.xr.input.inputSources) {
      const a = src.gamepad?.axes;
      if (!a) continue;
      const x = a[2] ?? 0, y = a[3] ?? 0;
      if (src.handedness === 'left') { mx = x; my = y; } else if (src.handedness === 'right') { tx = x; ty = y; }
    }
    const dz = (v) => (Math.abs(v) < 0.15 ? 0 : v);
    xrPad.mx = dz(mx); xrPad.my = dz(my); xrPad.tx = tx; xrPad.ty = ty;
  };

  // pointing: a thin beam from each hand; the trigger takes a 360 ring you point at; the right stick pushed
  // forward shows an arc to the floor, and letting go moves you there (onto a ring: straight into its picture)
  const beamMat = (r, g, b, a) => {
    const m = new pc.StandardMaterial();
    m.useLighting = false; m.useFog = false; m.useTonemap = false;
    m.diffuse.set(0, 0, 0); m.emissive.set(r, g, b); m.opacity = a; m.blendType = pc.BLEND_NORMAL;
    m.depthTest = false; m.depthWrite = false; m.cull = pc.CULLFACE_NONE; m.update();
    return m;
  };
  const matLaser = beamMat(1, 1, 1, 0.5), matOk = beamMat(0.35, 1, 0.55, 0.9), matBad = beamMat(1, 0.35, 0.35, 0.8);
  const mkShape = (type, mat) => {
    const e = new pc.Entity();
    e.addComponent('render', { type, material: mat, layers: [pc.LAYERID_UI], castShadows: false, receiveShadows: false });
    e.enabled = false; app.root.addChild(e);
    return e;
  };
  const lasers = { left: mkShape('box', matLaser), right: mkShape('box', matLaser) };
  const arcSeg = Array.from({ length: 40 }, () => mkShape('box', matOk));
  const landing = mkShape('cylinder', matOk);
  const stretch = (e, a, b, w) => {   // a thin box from point a to point b
    const len = a.distance(b);
    e.setPosition((a.x + b.x) / 2, (a.y + b.y) / 2, (a.z + b.z) / 2);
    e.lookAt(b); e.setLocalScale(w, w, Math.max(0.001, len));
  };
  const hands = { left: null, right: null };
  if (EDIT) window.__vr = { hands, tel: null };
  const tel = { on: false, ok: false, p: new pc.Vec3(), spot: null };
  const pA = new pc.Vec3(), pB = new pc.Vec3(), vv = new pc.Vec3();
  if (EDIT) window.__vr.tel = tel;
  const hideXrUi = () => { lasers.left.enabled = lasers.right.enabled = false; arcSeg.forEach((e) => { e.enabled = false; }); landing.enabled = false; tel.on = false; };
  const readHands = () => {
    hands.left = hands.right = null;
    for (const src of app.xr.input.inputSources) {
      if (src.targetRayMode !== 'tracked-pointer' || !(src.handedness in hands)) continue;
      hands[src.handedness] = { o: src.getOrigin().clone(), d: src.getDirection().clone() };
    }
  };
  const xrPointing = () => {
    for (const side of ['left', 'right']) {
      const h = hands[side], e = lasers[side];
      if (!h || tel.on) { e.enabled = false; continue; }
      const hit = castView([h.o.x, h.o.y, h.o.z], [h.d.x, h.d.y, h.d.z]);
      const len = hit ? Math.min(6, Math.hypot(hit.p[0] - h.o.x, hit.p[1] - h.o.y, hit.p[2] - h.o.z)) : 3;
      pA.copy(h.o); pB.copy(h.d).mulScalar(len).add(h.o);
      stretch(e, pA, pB, 0.004); e.enabled = true;
    }
    // the teleport arc
    const h = hands.right || hands.left;
    if (!tel.on && xrPad.ty < -0.6 && h && !measure?.on && !menuOpen) tel.on = true;
    if (!tel.on) return;
    if (xrPad.ty > -0.25 || !h) {   // let go: go there
      if (tel.ok) {
        if (tel.spot) spots.goTo(tel.spot);
        else { if (spots?.holding || spots?.mode === 'in') spots.leave(); place(tel.p.x, tel.p.y, tel.p.z, yaw, pitch); }
      }
      hideXrUi();
      return;
    }
    pA.copy(h.o); vv.copy(h.d).mulScalar(7);
    let n = 0, ok = false; const dt = 0.04;
    for (; n < arcSeg.length; n++) {
      pB.set(pA.x + vv.x * dt, pA.y + vv.y * dt - 0.5 * 9.8 * dt * dt, pA.z + vv.z * dt);
      vv.y -= 9.8 * dt;
      const dx = pB.x - pA.x, dy = pB.y - pA.y, dz = pB.z - pA.z, len = Math.hypot(dx, dy, dz);
      const hit = world.castRayAndGetNormal(new RAPIER.Ray({ x: pA.x, y: pA.y, z: pA.z }, { x: dx / len, y: dy / len, z: dz / len }), len, true, undefined, undefined, collider);
      if (hit) {
        const t = hit.timeOfImpact;
        pB.set(pA.x + (dx / len) * t, pA.y + (dy / len) * t, pA.z + (dz / len) * t);
        // a floor (not a wall or a ceiling) with room for a head above it
        ok = hit.normal.y > 0.6 && !world.castRay(new RAPIER.Ray({ x: pB.x, y: pB.y + 0.1, z: pB.z }, { x: 0, y: 1, z: 0 }), 1.5, true, undefined, undefined, collider);
        arcSeg[n].setPosition(0, 0, 0); stretch(arcSeg[n], pA, pB, 0.012); arcSeg[n].enabled = true; n++;
        break;
      }
      stretch(arcSeg[n], pA, pB, 0.012); arcSeg[n].enabled = true;
      pA.copy(pB);
      if (pB.y < -50) break;
    }
    for (let k = n; k < arcSeg.length; k++) arcSeg[k].enabled = false;
    tel.ok = ok; tel.spot = ok && spots ? spots.near(pB.x, pB.y, pB.z, 0.9) : null;
    tel.p.copy(pB);
    const mat = ok ? matOk : matBad;
    arcSeg.forEach((e) => { if (e.enabled) e.render.material = mat; });
    landing.render.material = mat;
    if (tel.spot) landing.setPosition(tel.spot.pos[0], (tel.spot.floor ?? pB.y) + 0.03, tel.spot.pos[2]); else landing.setPosition(pB.x, pB.y + 0.02, pB.z);
    landing.setLocalScale(tel.spot ? 0.55 : 0.4, 0.01, tel.spot ? 0.55 : 0.4);
    landing.enabled = true;
  };
  // ---- settings menu inside VR (button Y / B on either controller): try values without typing ----
  const VRKEY = 'viztus.vr';
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(VRKEY) || '{}') || {}; } catch { saved = {}; }
  const qn = (k) => Number(qs.get(k)) || 0;
  const cfg = {
    budget: qn('vrbudget') || saved.budget || 350_000,
    scale: qn('vrscale') || saved.scale || 0.8,
    base: qn('lodBase') || saved.base || lodBase,
    mul: qn('lodMul') || saved.mul || lodMul,
    behind: saved.behind || 3,
  };
  const DEF = { budget: 350_000, scale: 0.8, base: lodBase, mul: lodMul, behind: 3 };
  const OPTS = {
    budget: [100_000, 150_000, 250_000, 350_000, 500_000, 750_000, 1_000_000, 1_500_000],
    scale: [0.5, 0.6, 0.7, 0.8, 0.9, 1.0],
    base: [2, 3, 4, 5, 7, 10],
    mul: [1.2, 1.5, 2, 2.5, 3],
    behind: [1, 2, 3, 5],
  };
  const ROWS = [
    ['budget', T.vrBudget || 'Splat budget', (v) => (v >= 1e6 ? (v / 1e6).toFixed(1) + ' M' : Math.round(v / 1000) + ' k'), true],
    ['scale', T.vrScale || 'Resolution (next time)', (v) => Math.round(v * 100) + ' %', false],
    ['base', T.vrBase || 'Detail distance', (v) => v + ' m', true],
    ['mul', T.vrMul || 'Detail falloff', (v) => '× ' + v, true],
    ['behind', T.vrBehind || 'Behind you coarser', (v) => '× ' + v, true],
  ];
  const applyVr = () => {
    if (!inXr) return;
    const g = app.scene.gsplat;
    g.splatBudget = Math.round(cfg.budget);
    g.lodBehindPenalty = cfg.behind;
    if (splat.gsplat) { splat.gsplat.lodBaseDistance = cfg.base; splat.gsplat.lodMultiplier = cfg.mul; }
  };
  const saveVr = () => { try { localStorage.setItem(VRKEY, JSON.stringify(cfg)); } catch { /* private mode */ } };
  const stepOpt = (key, dir) => {
    const o = OPTS[key]; let i = 0, best = 1e18;
    o.forEach((v, k) => { const d = Math.abs(v - cfg[key]); if (d < best) { best = d; i = k; } });
    cfg[key] = o[Math.max(0, Math.min(o.length - 1, i + dir))];
    applyVr(); saveVr();
  };
  const MW = 960, MH = 1060, MSX = 0.9, MSY = MSX * MH / MW;
  const mCanvas = document.createElement('canvas'); mCanvas.width = MW; mCanvas.height = MH;
  const mctx = mCanvas.getContext('2d');
  const mTex = new pc.Texture(app.graphicsDevice, { width: MW, height: MH, format: pc.PIXELFORMAT_RGBA8, mipmaps: false, minFilter: pc.FILTER_LINEAR, magFilter: pc.FILTER_LINEAR });
  mTex.setSource(mCanvas);
  const mMat = new pc.StandardMaterial();
  mMat.useLighting = false; mMat.useFog = false; mMat.useTonemap = false;
  mMat.diffuse.set(0, 0, 0); mMat.emissiveMap = mTex; mMat.emissive.set(1, 1, 1);
  mMat.opacityMap = mTex; mMat.opacityMapChannel = 'a'; mMat.opacity = 1; mMat.blendType = pc.BLEND_NORMAL; mMat.cull = pc.CULLFACE_NONE; mMat.depthTest = false; mMat.depthWrite = false; mMat.update();
  const menu = new pc.Entity('vrmenu');
  const mPlane = new pc.Entity('vrmenu-plane');
  mPlane.addComponent('render', { type: 'plane', material: mMat, layers: [pc.LAYERID_UI], castShadows: false, receiveShadows: false });
  mPlane.setLocalEulerAngles(90, 0, 0); mPlane.setLocalScale(MSX, 1, MSY);
  menu.addChild(mPlane); menu.enabled = false; app.root.addChild(menu);
  let menuOpen = false, mMode = 'menu', mHits = [], mHover = null, mDirty = true, mFps = 60, mLast = 0, mPrev = false, mHelpUntil = 0, aHold = 0;
  const roundRect = (x, y, w, h, r) => { mctx.beginPath(); if (mctx.roundRect) mctx.roundRect(x, y, w, h, r); else mctx.rect(x, y, w, h); };
  const FONT = 'Inter,system-ui,-apple-system,Segoe UI,sans-serif';
  const HELP = [
    [T.hLeft || 'Left stick', T.hLeftT || 'walk'],
    [T.hRight || 'Right stick, sideways', T.hRightT || 'turn'],
    [T.hTele || 'Right stick, forward', T.hTeleT || 'teleport (let go to go)'],
    [T.hTrig || 'Trigger', T.hTrigT || 'choose a 360 ring'],
    [T.hMenu || 'Y or B', T.hMenuT || 'settings and pause'],
    [T.hHold || 'Hold X or A', T.hHoldT || 'pause and leave VR'],
  ];
  const drawMenu = () => {
    const c = mctx; mHits = [];
    c.clearRect(0, 0, MW, MH);
    // frosted-glass card like the start screen: translucent, hairline border, rounded corners
    const g = c.createLinearGradient(0, 0, 0, MH);
    g.addColorStop(0, 'rgba(26,26,30,0.74)'); g.addColorStop(1, 'rgba(14,14,16,0.82)');
    c.fillStyle = g; roundRect(0, 0, MW, MH, 56); c.fill();
    c.strokeStyle = 'rgba(246,246,246,0.18)'; c.lineWidth = 3; roundRect(1.5, 1.5, MW - 3, MH - 3, 55); c.stroke();
    c.textBaseline = 'middle'; c.textAlign = 'left';
    const pill = (x, y, w, h, label, fn, kind) => {
      const id = mHits.length; mHits.push({ x, y, w, h, fn });
      const hov = mHover === id;
      if (kind === 'primary') { c.fillStyle = hov ? '#ffffff' : 'rgba(246,246,246,0.92)'; roundRect(x, y, w, h, h / 2); c.fill(); c.fillStyle = '#141414'; }
      else { c.fillStyle = hov ? 'rgba(246,246,246,0.22)' : 'rgba(246,246,246,0.08)'; roundRect(x, y, w, h, h / 2); c.fill(); c.strokeStyle = hov ? 'rgba(246,246,246,0.7)' : 'rgba(246,246,246,0.22)'; c.lineWidth = 2; roundRect(x, y, w, h, h / 2); c.stroke(); c.fillStyle = '#f6f6f6'; }
      c.font = `500 ${kind === 'step' ? 52 : 34}px ${FONT}`; c.textAlign = 'center';
      c.fillText(label, x + w / 2, y + h / 2 + 2); c.textAlign = 'left';
    };
    const eyebrow = (t) => { c.fillStyle = 'rgba(246,246,246,0.55)'; c.font = `500 24px ${FONT}`; c.letterSpacing = '5px'; c.fillText(t.toUpperCase(), 64, 82); c.letterSpacing = '0px'; };
    if (mMode === 'help') {
      eyebrow('Viztus VR');
      c.fillStyle = '#f6f6f6'; c.font = `500 60px ${FONT}`; c.fillText(T.hTitle || 'Controls', 64, 150);
      HELP.forEach(([k, v], i) => {
        const y = 250 + i * 116;
        c.fillStyle = 'rgba(246,246,246,0.08)'; roundRect(64, y - 38, MW - 128, 92, 30); c.fill();
        c.fillStyle = '#f6f6f6'; c.font = `500 34px ${FONT}`; c.fillText(k, 96, y + 8);
        c.fillStyle = 'rgba(246,246,246,0.62)'; c.font = `400 31px ${FONT}`; c.textAlign = 'right'; c.fillText(v, MW - 96, y + 8); c.textAlign = 'left';
      });
      pill(64, 940, MW - 128, 90, T.hOk || 'Got it', () => setMenu(false), 'primary');
    } else {
      eyebrow(T.vrMenu || 'VR settings');
      const n = app.stats.frame.gsplats || 0;
      c.fillStyle = '#f6f6f6'; c.font = `500 60px ${FONT}`; c.fillText(T.vrTitle || 'Settings', 64, 150);
      c.fillStyle = 'rgba(246,246,246,0.62)'; c.font = `400 28px ${FONT}`; c.textAlign = 'right';
      c.fillText(`${Math.round(mFps)} fps · ${(n / 1e6).toFixed(2)} M splats`, MW - 64, 150); c.textAlign = 'left';
      ROWS.forEach(([key, label, fmt], i) => {
        const y = 215 + i * 118;
        c.fillStyle = 'rgba(246,246,246,0.62)'; c.font = `400 28px ${FONT}`; c.fillText(label, 64, y + 20);
        c.fillStyle = '#f6f6f6'; c.font = `500 46px ${FONT}`; c.fillText(fmt(cfg[key]), 64, y + 70);
        pill(MW - 64 - 230, y, 100, 100, '−', () => stepOpt(key, -1), 'step');
        pill(MW - 64 - 110, y, 100, 100, '+', () => stepOpt(key, 1), 'step');
      });
      pill(64, 835, 410, 80, T.vrReset || 'Reset', () => { Object.assign(cfg, DEF); applyVr(); saveVr(); });
      pill(MW - 64 - 410, 835, 410, 80, T.hHelp || 'Controls', () => setMenu(true, 'help'));
      pill(64, 940, 410, 90, T.vrPause || 'Pause · leave VR', () => { setMenu(false); app.xr.end(); });
      pill(MW - 64 - 410, 940, 410, 90, T.vrClose || 'Close', () => setMenu(false), 'primary');
    }
    mTex.setSource(mCanvas); mDirty = false;
  };
  const setMenu = (on, mode = 'menu') => {
    menuOpen = on; menu.enabled = on; mMode = mode; mHelpUntil = on && mode === 'help' ? performance.now() + 20000 : 0;
    if (!on) { mHover = null; return; }
    const cp = camera.getPosition(), f = camera.forward;
    const hx = f.x, hz = f.z, hl = Math.hypot(hx, hz) || 1;
    const px = cp.x + (hx / hl) * 1.1, py = cp.y - 0.05, pz = cp.z + (hz / hl) * 1.1;
    menu.setPosition(px, py, pz);
    menu.lookAt(px + (px - cp.x), py, pz + (pz - cp.z));   // its back to the visitor: the plane's front (+Z) faces them
    mDirty = true;
  };
  const mInv = new pc.Mat4(), mO = new pc.Vec3(), mD = new pc.Vec3();
  // which button the ray of a hand points at (null if none); also the point on the panel
  const menuHit = (h) => {
    if (!h) return null;
    mInv.copy(menu.getWorldTransform()).invert();
    mInv.transformPoint(h.o, mO); mInv.transformVector(h.d, mD);
    if (Math.abs(mD.z) < 1e-4) return null;
    const t = -mO.z / mD.z; if (t < 0) return null;
    const x = mO.x + mD.x * t, y = mO.y + mD.y * t;
    const u = (x / MSX + 0.5) * MW, v = (0.5 - y / MSY) * MH;
    if (u < 0 || v < 0 || u > MW || v > MH) return null;
    const i = mHits.findIndex((b) => u >= b.x && u <= b.x + b.w && v >= b.y && v <= b.y + b.h);
    return { i, u, v, t };
  };
  const menuFrame = (dt) => {
    // open / close with Y or B on either controller
    let pressed = false;
    for (const src of app.xr.input.inputSources) if (src.gamepad?.buttons?.[5]?.pressed) pressed = true;
    if (pressed && !mPrev) setMenu(!menuOpen);
    mPrev = pressed;
    let ax = false;
    for (const src of app.xr.input.inputSources) if (src.gamepad?.buttons?.[4]?.pressed) ax = true;
    aHold = ax ? aHold + dt : 0;
    if (aHold > 1.0) { aHold = -1e9; setMenu(false); app.xr.end(); return; }
    if (menuOpen && mHelpUntil && performance.now() > mHelpUntil) setMenu(false);
    mFps = mFps * 0.95 + (1 / Math.max(dt, 1e-3)) * 0.05;
    if (!menuOpen) return;
    let hov = null;
    for (const side of ['right', 'left']) { const r = menuHit(hands[side]); if (r && r.i >= 0) { hov = r.i; break; } }
    if (hov !== mHover) { mHover = hov; mDirty = true; }
    const now = performance.now();
    if (mDirty || now - mLast > 400) { mLast = now; drawMenu(); }
  };
  const menuClick = (src) => {
    const r = menuHit(hands[src.handedness]);
    if (r && r.i >= 0) { mHits[r.i].fn(); mDirty = true; }
  };
  if (EDIT) window.__vr = Object.assign(window.__vr || {}, { cfg, menu: () => ({ open: menuOpen, mode: mMode, hits: mHits, hover: mHover }), setMenu, drawMenu, png: () => mCanvas.toDataURL(), hit: (side) => { const r = menuHit(hands[side]); return r && { i: r.i, u: r.u, v: r.v, t: r.t, h: mHits[1] }; },
    btnWorld: (i) => { const b = mHits[i]; const v = new pc.Vec3(((b.x + b.w / 2) / MW - 0.5) * MSX, (0.5 - (b.y + b.h / 2) / MH) * MSY, 0); return menu.getWorldTransform().transformPoint(v, new pc.Vec3()); } });
  const xrSelect = (src) => {
    if (menuOpen) { menuClick(src); return; }
    if (active && !tel.on && !measure?.on) spots?.press();
  };
  app.xr?.input.on('add', (src) => src.on('selectstart', () => xrSelect(src)));
  const vrBtn = document.createElement('button');
  vrBtn.textContent = T.enterVR; vrBtn.className = 'enter vr hidden';
  const enterRow = document.createElement('div'); enterRow.className = 'enter-row';
  enter.parentNode.insertBefore(enterRow, enter); enterRow.append(vrBtn, enter);
  const vrAvailable = () => { const on = useLod && app.xr?.isAvailable(pc.XRTYPE_VR); vrBtn.classList.toggle('hidden', !on); enter.classList.toggle('sec', !!on); enterRow.classList.toggle('two', !!on); };
  app.xr?.on(`available:${pc.XRTYPE_VR}`, vrAvailable);
  vrAvailable();
  vrBtn.addEventListener('click', () => {
    if (!app.xr?.isAvailable(pc.XRTYPE_VR)) return;
    app.xr.start(camera.camera, pc.XRTYPE_VR, pc.XRSPACE_LOCALFLOOR, {
      framebufferScaleFactor: cfg.scale,
      callback: (err) => { if (err) console.warn('VR did not start:', err); },
    });
  });
  app.xr?.on('start', () => {
    inXr = true;
    applyVr();
    vrBtn.classList.add('hidden');
    setTimeout(() => { if (inXr) setMenu(true, 'help'); }, 900);
    if (!entered) start(); else active = true;
  });
  app.xr?.on('end', () => {
    inXr = false; hideXrUi();
    rig.setPosition(0, 0, 0); rig.setEulerAngles(0, 0, 0);
    app.scene.gsplat.splatBudget = lodBudget(); app.scene.gsplat.lodBehindPenalty = 3;
    if (splat.gsplat) { splat.gsplat.lodBaseDistance = lodBase; splat.gsplat.lodMultiplier = lodMul; }
    setMenu(false);
    vrAvailable();
    pause();
  });

  app.on('update', (dt) => {
    dt = Math.min(dt, 0.1);
    app.updateCanvasSize();   // cheap when nothing changed; catches late size changes after turning the device
    // adaptive resolution (only while walking, and not more often than every 1.5 s)
    ema = ema * 0.94 + dt * 0.06;
    const now = performance.now();
    if (active && now - lastAdjust > 1500) {
      if (ema > 1 / 42 && renderScale > minScale) { renderScale = Math.max(minScale, renderScale - 0.1); applyScale(); lastAdjust = now; }
      else if (ema < 1 / 57 && renderScale < 1 && now - lastAdjust > 5000) { renderScale = Math.min(1, renderScale + 0.05); applyScale(); lastAdjust = now; }
    }
    acc += dt;
    while (acc >= STEP) {
      acc -= STEP;
      prevFeet.copy(feet);
      const yr = inXr ? xrHeading : (yaw * Math.PI) / 180;
      forward.set(-Math.sin(yr), 0, -Math.cos(yr));
      right.set(Math.cos(yr), 0, -Math.sin(yr));
      let f = 0, s = 0, u = 0;
      if (active && !measure?.on && !spots?.holding) {
        if (keys.has('KeyW') || keys.has('ArrowUp')) f += 1;
        if (keys.has('KeyS') || keys.has('ArrowDown')) f -= 1;
        if (keys.has('KeyD') || keys.has('ArrowRight')) s += 1;
        if (keys.has('KeyA') || keys.has('ArrowLeft')) s -= 1;
        if (keys.has('KeyE') || keys.has('Space')) u += 1;
        if (keys.has('KeyQ') || keys.has('KeyC')) u -= 1;
        f -= stick.y; s += stick.x;
        if (inXr) { f -= xrPad.my; s += xrPad.mx; }
      }
      const run = keys.has('ShiftLeft') || keys.has('ShiftRight');
      const speed = (run ? tour.runSpeed : tour.walkSpeed) * (fly ? 1.5 : 1);
      move.set(forward.x * f + right.x * s, 0, forward.z * f + right.z * s);
      if (move.length() > 1) move.normalize();
      move.mulScalar(speed * STEP);

      if (fly) {
        feet.add(move); feet.y += u * speed * STEP;
        body.setNextKinematicTranslation({ x: feet.x, y: feet.y + CENTER, z: feet.z });
      } else {
        vy = Math.max(vy - 9.81 * STEP, -20);
        kcc.computeColliderMovement(collider, { x: move.x, y: vy * STEP, z: move.z });
        const m = kcc.computedMovement();
        if (kcc.computedGrounded()) vy = 0;
        const p = body.translation();
        const nx = p.x + m.x, ny = p.y + m.y, nz = p.z + m.z;
        body.setNextKinematicTranslation({ x: nx, y: ny, z: nz });
        feet.set(nx, ny - CENTER, nz);
        if (feet.y < minY) respawn();
      }
      world.step();
    }
    // draw between the last two physics steps: smooth motion at any refresh rate (no 60 Hz judder)
    drawFeet.lerp(prevFeet, feet, acc / STEP);
    const eyeY = drawFeet.y + tour.eyeHeight;
    smoothEye = smoothEye === null || fly ? eyeY : pc.math.lerp(smoothEye, eyeY, 1 - Math.exp(-dt * 14));
    if (inXr) {
      // VR: the headset sets the camera's own pose; the rig stands where the walker is and turns with the right stick
      readXrPad(); readHands();
      if (Math.abs(xrPad.tx) > 0.7 && !snapLatch) { yaw -= Math.sign(xrPad.tx) * 30; snapLatch = true; }
      else if (Math.abs(xrPad.tx) < 0.3) snapLatch = false;
      rig.setPosition(drawFeet.x, drawFeet.y, drawFeet.z);
      rig.setEulerAngles(0, yaw, 0);
      xrPointing(); menuFrame(dt);
      const hf = camera.forward;
      if (Math.hypot(hf.x, hf.z) > 0.2) xrHeading = Math.atan2(-hf.x, -hf.z);
    } else {
    camera.setPosition(drawFeet.x, smoothEye, drawFeet.z);
    const gq = gyro.frame(dt);
    if (gq) {
      camera.setRotation(new pc.Quat(gq[0], gq[1], gq[2], gq[3]));
      ({ yaw, pitch } = yawPitchOf(gq));
    } else camera.setEulerAngles(pitch, yaw, 0);
    }
    if (spots) {
      const moving = active && !measure?.on && (['KeyW', 'KeyA', 'KeyS', 'KeyD', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].some((k) => keys.has(k)) || Math.hypot(stick.x, stick.y) > 0.35);
      const aimH = inXr ? (hands.right || hands.left) : null;
      const hold = spots.frame(dt, { eye: camera.getPosition(), feetY: drawFeet.y, forward: camera.forward, room: currentRoom, moving: moving || (inXr && Math.hypot(xrPad.mx, xrPad.my) > 0.35), active: active && !measure?.on, aim: aimH });
      if (hold && !inXr) camera.setPosition(hold);
    }
    showDirections();
    measure?.frame();
    if ((roomT += dt) > 0.1) { roomT = 0; updateRoom(); }
    if (recorder && active && document.visibilityState === 'visible') {
      recorder.quality = quality;
      const fw = camera.forward;
      recorder.tick({
        dt, feet: [drawFeet.x, drawFeet.y, drawFeet.z], level: mapLarge ? mapLarge.levelAt(drawFeet.y) : 0, room: currentRoom,
        eye: [drawFeet.x, smoothEye, drawFeet.z], dir: [fw.x, fw.y, fw.z], cast: castView,
      });
    }
    if (EDIT) {
      $('dev').textContent =
        `pos  ${feet.x.toFixed(2)} ${feet.y.toFixed(2)} ${feet.z.toFixed(2)}\nyaw  ${yaw.toFixed(0)}°   ${fly ? 'FLY' : 'walk'}\n` +
        `room ${currentRoom || '-'}   ${quality}  scale ${renderScale.toFixed(2)}  ${(1 / ema).toFixed(0)} fps  ${((app.stats.frame.gsplats || 0) / 1e6).toFixed(2)}M splats${useLod ? ' (streamed)' : ''}\n` +
        `F fly · G collision · P copy spawn`;
    }
    void tmp;
  });

  // ---- heat mode (?heat): where visitors walked and what they looked at, as layers in 3D
  if (qs.has('heat')) {
    const panel = document.createElement('div');
    panel.className = 'heat-panel';
    document.body.appendChild(panel);
    const days = Number(qs.get('days') ?? 30);
    const statsPage = new URL('stats', document.baseURI).href;
    if (!statsUrl() || !getToken()) {
      panel.innerHTML = `<b>${T.heat}</b><span>${T.heatLogin}</span><a href="${statsPage}">${T.heatOpenStats}</a>`;
    } else {
      panel.innerHTML = `<b>${T.heat}</b><span>${T.loading}…</span>`;
      try {
        const A = aggregate(await loadSessions(tourId, days ? Date.now() - days * 864e5 : 0));
        const H = buildHeat3D({ pc, app, camera, tris, levels: tour.map?.levels, A, cast: castView });
        const opt = (d, l) => `<option value="${d}" ${d === days ? 'selected' : ''}>${l}</option>`;
        panel.innerHTML = `<b>${T.heat}</b><span>${A.visits} ${T.heatVisits}</span>
          <label><input type="checkbox" data-l="walk" ${H.walk ? 'checked' : 'disabled'}><i class="sw walk"></i>${T.heatWalk}</label>
          <label><input type="checkbox" data-l="look" ${H.look ? 'checked' : 'disabled'}><i class="sw look"></i>${T.heatLook}</label>
          <select>${opt(7, '7 d')}${opt(30, '30 d')}${opt(90, '90 d')}${opt(0, T.heatAll)}</select>
          <a href="${statsPage}?t=${encodeURIComponent(tourId)}">${T.heatOpenStats}</a>`;
        panel.querySelectorAll('input[data-l]').forEach((c) => c.addEventListener('change', () => { const e = H[c.dataset.l]; if (e) e.enabled = c.checked; }));
        panel.querySelector('select').addEventListener('change', (e) => { const u = new URL(location.href); u.searchParams.set('days', e.target.value); location.href = u.href; });
      } catch (e) {
        panel.innerHTML = `<b>${T.heat}</b><span>${e.status === 401 ? T.heatLogin : e.message}</span><a href="${statsPage}">${T.heatOpenStats}</a>`;
      }
    }
  }

  // small scripting hook (used by tests and for embedding)
  window.__tour = {
    app, tour, keys, respawn, goToRoom,
    get feet() { return [feet.x, feet.y, feet.z]; },
    get view() { return { yaw, pitch }; },
    get room() { return currentRoom; },
    get quality() { return quality; },
    get renderScale() { return renderScale; },
    setView: (y, p = 0) => { yaw = y; pitch = p; },
    teleport: (x, y, z) => { place(x, y, z, yaw, pitch); },
    setActive: (v) => { active = v; },
    pause, start, get measure() { return measure; }, toggleMeasure: () => toggleMeasure(),
    spots,
  };
}

main().catch((e) => {
  console.error(e);
  $('intro').classList.add('hidden');
  $('error').classList.remove('hidden');
  $('errorText').textContent = e.plain ? e.message : `${T.err} ${e.message || e}`;
  if (e.title) { $('error').querySelector('h1').textContent = e.title; document.title = e.title; }
  window.__tourError = String(e.message || e);
});
