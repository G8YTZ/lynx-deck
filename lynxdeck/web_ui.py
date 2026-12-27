"""The web UI, served as a single self-contained page."""

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Lynx Deck</title>
<style>
  :root { --red:#e10a0a; --bg:#111; --panel:#1c1c1c; --line:#333; --text:#eee; }
  * { box-sizing:border-box; }
  body { margin:0; font:15px/1.45 -apple-system,Segoe UI,Roboto,sans-serif;
         background:var(--bg); color:var(--text); }
  header { background:var(--red); padding:14px 20px; font-size:20px; font-weight:700; }
  header span { font-weight:400; opacity:.85; font-size:14px; margin-left:8px; }
  main { max-width:900px; margin:0 auto; padding:20px; }
  .panel { background:var(--panel); border:1px solid var(--line);
           border-radius:8px; padding:16px; margin-bottom:18px; }
  .row { display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
  button { background:var(--red); color:#fff; border:0; border-radius:6px;
           padding:10px 18px; font-size:15px; font-weight:600; cursor:pointer; }
  button.ghost { background:#2a2a2a; border:1px solid var(--line); }
  button:disabled { opacity:.4; cursor:default; }
  table { width:100%; border-collapse:collapse; }
  th,td { text-align:left; padding:8px 10px; border-bottom:1px solid var(--line); }
  th { font-size:12px; text-transform:uppercase; opacity:.6; }
  tr.on td { background:#2a1010; }
  tr.clip:hover td { background:#242424; cursor:pointer; }
  .tc { font-family:ui-monospace,Menlo,Consolas,monospace; font-size:22px; }
  .pill { padding:2px 10px; border-radius:99px; font-size:12px; font-weight:700; }
  .ok { background:#12451f; color:#7ee08f; }
  .bad { background:#4a1212; color:#ff9c9c; }
  .muted { opacity:.6; font-size:13px; }
  .drop { border:2px dashed var(--line); border-radius:8px; padding:26px;
          text-align:center; margin-top:10px; transition:.15s; }
  .drop.over { border-color:var(--red); background:#2a1010; }
  .link { color:var(--red); cursor:pointer; text-decoration:underline; }
  .bar { height:6px; background:#2a2a2a; border-radius:99px; overflow:hidden; margin-top:6px; }
  .bar i { display:block; height:100%; background:var(--red); width:0; }
  select { background:#2a2a2a; color:var(--text); border:1px solid var(--line);
           border-radius:5px; padding:4px 6px; font-size:13px; }
  .del { color:#888; cursor:pointer; }
  table.kv th { width:150px; opacity:.6; font-weight:600; vertical-align:top; }
  table.kv td { font-size:14px; }
  table.kv td, table.kv th { border-bottom:1px solid #262626; padding:7px 10px 7px 0; }
  input[type=number] { background:#2a2a2a; color:var(--text); border:1px solid var(--line);
                       border-radius:5px; padding:5px 8px; width:90px; font-size:13px; }
  .warn { color:#ffb454; }
  /* as Lynx's bar: picture blue-grey, sound grey */
  .badge { color:#fff; font-weight:600; padding:10px 18px; border-radius:6px; font-size:15px;
           border:1px solid transparent; line-height:normal; display:inline-block; }
  .badge.vid { background:#304860; } .badge.snd { background:#404048; }
  .badge.out { background:#1f5a3a; }
  .badge.tx { background:#1f4a6a; }
  .badge.txbad { background:#b3261e; }
  .del:hover { color:var(--red); }
  /* Red tick boxes everywhere: browsers otherwise pick their own colour
     (white on Firefox for Mac, red on Firefox for Ubuntu). */
  input[type=checkbox] { accent-color:var(--red); width:16px; height:16px; cursor:pointer; }
  .dogprev { display:block; width:100%; max-width:480px; aspect-ratio:16/9; margin-top:10px;
             border:1px solid var(--line); border-radius:6px;
             background:#000 url() center/contain no-repeat; }
</style>
</head>
<body>
<header>Lynx Deck <span id="model"></span>
  <a href="/schedule" style="float:right;color:#fff;font-size:14px;font-weight:400">Schedule</a></header>
<main>
  <div class="panel">
    <div class="row" style="justify-content:space-between">
      <div>
        <div class="tc" id="tc">00:00:00:00</div>
        <div class="muted"><span id="status">-</span> &middot; clip <span id="clip">-</span></div>
      </div>
      <div class="row">
        <span class="pill" id="health">...</span>
        <span class="muted" id="fmt"></span>
      </div>
    </div>
    <div class="row" style="margin-top:14px; justify-content:space-between">
      <div class="row">
        <button onclick="act('play')">Play</button>
        <button class="ghost" onclick="act('stop')">Stop</button>
        <button class="ghost" onclick="toggle('loop')">Loop: <span id="loop">off</span></button>
        <button class="ghost" onclick="toggle('singleClip')">Single: <span id="single">off</span></button>
      </div>
      <div class="row" id="badges"></div>
    </div>
  </div>

  <div class="panel">
    <div class="row" style="justify-content:space-between; margin-bottom:8px">
      <strong>Clips</strong>
      <button class="ghost" onclick="rescan()">Rescan</button>
    </div>
    <table><thead><tr><th>#</th><th>Name</th><th>Type</th><th>Duration</th>
      <th>At end</th><th title="Draw the DOG over this clip">DOG</th>
      <th title="Trim, as an editor: where the clip starts and ends, in seconds. Out 0 = its own end.">In / Out</th><th></th></tr></thead>
    <tbody id="clips"></tbody></table>
  </div>

  <div class="panel">
    <strong>Upload media</strong>
    <div id="drop" class="drop">
      Drop video or stills here, or <label class="link">choose files
      <input type="file" id="file" multiple hidden
             accept=".mp4,.mov,.mkv,.m4v,.ts,.png,.jpg,.jpeg"></label>
    </div>
    <div id="progress" class="muted" style="margin-top:10px"></div>
    <div class="muted">H.264 or H.265 video, PNG or JPG stills. Number the
      filenames (01_, 02_ ...) to set the running order.</div>
  </div>

  <div class="panel">
    <strong>DOG</strong>
    <div id="dogdrop" class="drop">
      Drop the DOG here (a transparent PNG, the same 1920&times;1080 artwork the ATEM keys),
      or <label class="link">choose a file
      <input type="file" id="dogfile" hidden accept=".png,image/png"></label>
    </div>
    <div id="dogstatus" style="margin-top:8px"></div>
    <div id="dogprev" class="dogprev" style="display:none"></div>
    <div class="muted">It goes over every clip ticked in the DOG column. Untick clips that
      carry their own ident, such as test cards. No DOG uploaded means no DOG on air.</div>
  </div>

  <div class="panel">
    <div class="row" style="justify-content:space-between; margin-bottom:10px">
      <strong>Status</strong>
      <span class="muted" id="statusline"></span>
    </div>
    <table class="kv">
      <tr><th>Output</th><td id="s-output">-</td></tr>
      <tr id="r-srt" style="display:none"><th>SRT to the Tx</th><td id="s-srt">-</td></tr>
      <tr><th>Playing</th><td id="s-clip">-</td></tr>
      <tr><th>Controllers</th><td id="s-ctrl">-</td></tr>
      <tr><th>Network</th><td id="s-net">-</td></tr>
      <tr><th>Player</th><td id="s-health">-</td></tr>
    </table>
    <div class="row" style="margin-top:12px">
      <button class="ghost" id="wifibtn" onclick="toggleWifi()">Wi-Fi</button>
      <span class="muted">Wi-Fi off avoids a second route at a repeater site.</span>
    </div>
  </div>

  <div class="panel">
    <strong>Settings</strong>
    <table class="kv" style="margin-top:8px">
      <tr><th>Output</th><td>
        <select id="set-output" onchange="showSrtRows()">
          <option value="hdmi">HDMI (the DOG and clock drawn here)</option>
          <option value="srt">SRT to a Lynx-Tx (the Tx draws the DOG and clock)</option>
        </select>
        <span class="muted">(changing it restarts the Deck: a few seconds off air)</span></td></tr>
      <tr id="r-set-hdmisound"><th>HDMI sound</th><td>
        <select id="set-hdmiSound">
          <option value="5.1" id="opt-51">Automatic - 5.1 when the device takes it, otherwise 2.0</option>
          <option value="stereo">2.0 always - every clip as stereo, whatever the device takes</option>
        </select>
        <span class="muted">(changing it restarts the Deck: a few seconds off air)</span>
        <div id="sinkinfo" class="muted" style="margin-top:4px"></div></td></tr>
      <tr id="r-set-txsignal"><th>Tx address</th><td>
        <input type="text" id="set-txSignal" size="22" placeholder="automatic">
        <span class="muted">(leave it empty and the Deck finds the Lynx-Tx its HDMI cable goes into; or type the Tx's IP address)</span>
        <div id="txfound" class="muted" style="margin-top:4px"></div></td></tr>
      <tr id="r-set-srt" style="display:none"><th>SRT to the Tx</th><td>
        <input type="text" id="set-srtUri" size="34" placeholder="srt://192.168.40.100:9101">
        <span class="muted">(the Tx's address and its input's port; the clip on air carries on)</span></td></tr>
      <tr id="r-set-srtaudio" style="display:none"><th>Sound to the Tx</th><td>
        <select id="set-srtAudio">
          <option value="auto">Follow the Tx (automatic)</option>
          <option value="stereo">Stereo (AAC)</option>
          <option value="5.1">5.1 surround (AC-3)</option>
          <option value="copy">As stored (the stream changes format between AAC and AC-3 clips)</option>
        </select>
        <span class="muted">(one sound format on the stream: clips in it go untouched, others are converted once)</span></td></tr>
      <tr><th>Default clip</th><td>
        <select id="set-defaultClip"></select></td></tr>
      <tr><th>Default behaviour</th><td>
        <select id="set-defaultBehaviour">
          <option value="auto">auto - move on to the next clip</option>
          <option value="once">once - same as auto</option>
          <option value="loop">loop - repeat this clip</option>
          <option value="hold">hold - stop on the last frame</option>
        </select></td></tr>
      <tr><th>Still duration</th><td>
        <input type="number" id="set-stillDuration" min="1" max="3600" step="1"> seconds
        <span class="muted">(only used by auto)</span></td></tr>
      <tr><th>Volume</th><td>
        <input type="number" id="set-volume" min="0" max="130" step="1"> %</td></tr>
      <tr><th>Sound held back by</th><td>
        <input type="number" id="set-audioDelay" min="-5" max="5" step="0.05"> seconds
        <span class="muted">(lip-sync: this Pi's picture runs behind its sound)</span></td></tr>
      <tr><th>Syslog server</th><td>
        <input type="text" id="set-syslogServer" size="22" placeholder="off">
        <span class="muted">(send the Deck's log to a syslog server, such as a Synology's Log Center: its address, or address:port if not 514; empty = off)</span></td></tr>
      <tr><th>Clock ahead by</th><td>
        <input type="number" id="set-clockOffset" min="-10" max="10" step="0.1"> seconds
        <span class="muted">(the delay to air; any still named ...clock.png shows the clock)</span></td></tr>
      <tr><th>Second hand</th><td>
        <select id="set-clockSecond">
          <option value="sweep">sweep</option>
          <option value="tick">tick once a second</option>
        </select></td></tr>
    </table>
    <div class="row" style="margin-top:12px">
      <button onclick="saveSettings()">Save settings</button>
      <span class="muted" id="setmsg"></span>
    </div>
  </div>

  <div class="panel">
    <strong>Station clock</strong>
    <table class="kv" style="margin-top:8px">
      <tr><th>Call sign</th><td><input id="ck-call" maxlength="40" placeholder="GB3OO"></td></tr>
      <tr><th>Town</th><td><input id="ck-town" maxlength="40" placeholder="FOLKESTONE"></td></tr>
      <tr><th>Web address</th><td><input id="ck-web" maxlength="40" placeholder="gb3oo.co.uk"></td></tr>
      <tr><th>Clip number</th><td><input type="number" id="ck-clip" min="1" max="99" step="1">
        <span class="muted">(starts the file name; the list is in file-name order)</span></td></tr>
    </table>
    <div class="row" style="margin-top:12px">
      <button onclick="makeFace()">Make clock face</button>
      <span class="muted" id="ckmsg"></span>
    </div>
    <div id="ckdrop" class="drop" style="margin-top:12px">
      Drop the twelve time announcements (names ending 1 to 12) and the music
      (a name with &quot;music&quot; in it) here, or <label class="link">choose files
      <input type="file" id="ckfile" multiple hidden accept="audio/*,.mp3,.wav,.aif,.aiff,.m4a,.aac,.flac,.ogg,.opus"></label>
    </div>
    <div class="muted" id="ckstatus" style="margin-top:8px"></div>
    <div class="muted">Pips from :55, the long pip on the hour, the announcement after it;
      music from 59:30 (20 s). The clock must be playing, not just cued.</div>
  </div>

  <div class="panel">
    <strong>Maintenance</strong>
    <div class="row" style="margin-top:10px">
      <button class="ghost" onclick="restartPlayer()">Restart player</button>
      <button class="ghost" onclick="checkUpdate()">Check for updates</button>
      <button id="updbtn" onclick="doUpdate()" style="display:none">Update &amp; restart</button>
      <button onclick="reboot()">Reboot deck</button>
      <button onclick="shutdown()">Shut down</button>
    </div>
    <div class="muted" id="updinfo" style="margin-top:8px">Reboot takes about 30 seconds. Always shut down before removing power.</div>

  </div>
</main>
<script>
let state = {loop:false, singleClip:false};

async function api(path, method='GET', body) {
  const r = await fetch(path, {
    method,
    headers: body ? {'Content-Type':'application/json'} : {},
    body: body ? JSON.stringify(body) : undefined
  });
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}

async function act(what) {
  const body = what === 'play' ? {loop: state.loop, singleClip: state.singleClip} : null;
  await api('/transports/0/' + what, 'PUT', body || {});
  refresh();
}
async function toggle(key) {
  state[key] = !state[key];
  paint(state);
  await api('/transports/0/settings', 'PUT',
            {loop: state.loop, singleClip: state.singleClip});
  refresh();
}
async function setTrim(name, t) {
  try {
    await api('/media/' + encodeURIComponent(name) + '/behaviour', 'PUT', t);
  } catch (e) { alert('Trim: ' + e.message); }
  loadClips();
}

async function setBehaviour(name, behaviour) {
  await api('/media/' + encodeURIComponent(name) + '/behaviour', 'PUT', {behaviour});
  loadClips();
}
async function setDog(name, on) {
  await api('/media/' + encodeURIComponent(name) + '/behaviour', 'PUT', {dog: on});
}
async function loadDog() {
  const d = await api('/dog');
  const el = document.getElementById('dogstatus');
  const prev = document.getElementById('dogprev');
  if (!d.present) {
    el.innerHTML = '<span class="pill bad">No DOG</span> <span class="muted">None uploaded: no DOG goes on air.</span>';
    prev.style.display = 'none';
    return;
  }
  const size = d.width ? ` ${d.width}&times;${d.height}` : '';
  const odd = d.width && (d.width !== 1920 || d.height !== 1080)
    ? ' <span class="warn">(not 1920&times;1080: it is scaled to fit the screen)</span>' : '';
  el.innerHTML = `<span class="pill ok">DOG loaded</span> <strong>${d.name}</strong>` +
    `<span class="muted">${size}${odd} &middot; on air over every ticked clip &middot; </span>` +
    `<a class="link" onclick="delDog()">remove</a>`;
  // Shown on black, as it will be on air. The time defeats any cache.
  prev.style.backgroundImage = `url(/dog/image?t=${Date.now()})`;
  prev.style.display = 'block';
}
async function delDog() {
  if (!(await askOnPage('Remove the DOG? Nothing will carry one until another is uploaded.'))) return;
  await api('/dog', 'DELETE');
  loadDog();
}
function uploadDog(file) {
  if (!file) return;
  const el = document.getElementById('dogstatus');
  el.textContent = 'Uploading ' + file.name + '...';
  const xhr = new XMLHttpRequest();
  xhr.open('PUT', '/dog?name=' + encodeURIComponent(file.name));
  xhr.onload = () => {
    if (xhr.status >= 300) {
      let why = xhr.responseText;
      try { why = JSON.parse(why).detail; } catch (e) {}
      alert(file.name + ' rejected: ' + why);
    }
    loadDog();
  };
  xhr.onerror = () => { alert(file.name + ': upload failed'); loadDog(); };
  xhr.send(file);
}
async function goto(i) { await api('/transports/0/clipIndex', 'PUT', {clipIndex:i}); refresh(); }
async function rescan() { await api('/media/rescan', 'POST'); loadClips(); }
async function restartPlayer() { await api('/system/restartPlayer', 'POST'); }

async function checkUpdate() {
  const info = document.getElementById('updinfo');
  const btn = document.getElementById('updbtn');
  info.textContent = 'Checking...';
  try {
    const u = await api('/system/update');
    if (!u.git) { info.textContent = 'v' + u.version + ' (not a git checkout)'; return; }
    let line = `v${u.version} \u00b7 ${u.branch} @ ${u.git} \u00b7 ${u.message}`;
    if (u.localChanges) line += ' \u00b7 local changes present, update blocked';
    else if (u.updateAvailable) line += ` \u00b7 ${u.commitsBehind} update(s) available`;
    else line += ' \u00b7 up to date';
    info.textContent = line;
    btn.style.display = (u.updateAvailable && !u.localChanges) ? '' : 'none';
  } catch (e) { info.textContent = 'Check failed: ' + e.message; }
}

async function doUpdate() {
  if (!(await askOnPage('Update and restart the deck? Playback stops briefly.'))) return;
  const info = document.getElementById('updinfo');
  info.textContent = 'Updating...';
  try {
    const r = await api('/system/update', 'POST');
    info.textContent = r.updated
      ? `Updated to ${r.git}, restarting...`
      : 'Already up to date.';
    document.getElementById('updbtn').style.display = 'none';
  } catch (e) { info.textContent = 'Update failed: ' + e.message; }
}

async function loadStatus() {
  try {
    const [o, n, c, h] = await Promise.all([
      api('/system/output'), api('/system/network'),
      api('/system/controllers'), api('/player/health')]);

    let out = o.connected ? (o.mode || '?') : 'no display connected';
    if (o.refresh) out += ` @ ${o.refresh.toFixed(2)} Hz`;
    if (o.source) out += ` <span class="muted">(${o.source})</span>`;
    if (o.configured) {
      // does what we tell controllers match what we are actually sending?
      const m = String(o.configured).match(/(\d+)p(\d+)/);
      const mismatch = m && o.refresh && Math.abs(Number(m[2]) - o.refresh) > 1;
      out += ` \u00b7 reported as <span class="${mismatch ? 'warn' : ''}">${o.configured}</span>`;
      if (mismatch) out += ' <span class="warn">- does not match the output</span>';
    }
    if (o.srt) {
      // The SRT output: the link, since when, and what is going out
      const x = o.srt, ago = x.since ? Math.max(0, Math.round(Date.now() / 1000 - x.since)) : null;
      const age = ago === null ? '' : ago < 120 ? ` ${ago} s` : ago < 7200
        ? ` ${Math.round(ago / 60)} min` : ` ${Math.round(ago / 3600)} h`;
      const link = x.connected ? `<span class="ok">up</span>${age ? ' for' + age : ''}`
                               : `<span class="warn">down${age ? ' for' + age : ''}: redialling</span>`;
      const air = {clip: 'the clip', black: 'black (nothing playing)', nothing: 'nothing (between clips)'}[x.onAir] || x.onAir;
      const snd = x.sound || {};
      const name = {stereo: 'AAC stereo', surround: 'AC-3 (2.0 / 5.1)', copy: 'as stored'}[snd.house] || snd.house;
      const from = snd.setting === 'auto'
        ? (snd.txReached ? ' \u00b7 follows the Tx' : ' \u00b7 <span class="warn">Tx not reached: stereo</span>')
        : ' \u00b7 set here';
      const badge = `<span class="pill ok" title="The sound the Deck sends">${name}</span>${from}` +
        (snd.txLive ? ` <span class="muted">(Tx sending ${snd.txLive})</span>` : '');
      document.getElementById('s-srt').innerHTML =
        `${x.uri} \u00b7 link ${link} \u00b7 sending ${air}<br>Sound: ${badge}` +
        ` <span class="muted">\u00b7 stills and black ${String(x.codec).toUpperCase()} ${x.size}</span>`;
      document.getElementById('r-srt').style.display = '';
      out = 'SRT (no HDMI picture)';
    }
    document.getElementById('s-output').innerHTML =
      (o.connected || o.srt) ? out : `<span class="warn">${out}</span>`;

    document.getElementById('s-clip').textContent = o.clip
      ? `${o.clip.name} \u00b7 ${o.clip.kind} ${o.clip.codec} \u00b7 at end: ${o.clip.behaviour}`
      : 'nothing cued';

    const ctrl = c.controllers || [];
    document.getElementById('s-ctrl').innerHTML = ctrl.length
      ? ctrl.map(x => `${x.address} \u00b7 last: ${x.lastCommand || '-'} ` +
          `(${x.secondsSinceLastCommand}s ago)`).join('<br>')
      : '<span class="warn">none connected</span>';

    document.getElementById('s-net').innerHTML =
      (n.interfaces || []).map(i =>
        `${i.name} ${i.address} <span class="muted">(${i.state})</span>`).join('<br>')
      + (n.wifiBlocked === true ? '<br><span class="muted">Wi-Fi blocked</span>' : '');
    const wb = document.getElementById('wifibtn');
    wb.textContent = n.wifiBlocked ? 'Enable Wi-Fi' : 'Disable Wi-Fi';
    wb.dataset.enable = n.wifiBlocked ? '1' : '0';

    const bad = (h.decoderDrops || h.lateFrames);
    document.getElementById('s-health').innerHTML =
      `<span class="${bad ? 'warn' : ''}">decoder drops ${h.decoderDrops} \u00b7 ` +
      `late frames ${h.lateFrames}</span>`;
    document.getElementById('statusline').textContent = '';
  } catch (e) {
    document.getElementById('statusline').textContent = 'status unavailable';
  }
}

async function toggleWifi() {
  const on = document.getElementById('wifibtn').dataset.enable === '1';
  if (!on && !(await askOnPage('Disable Wi-Fi? Only do this if the deck is on Ethernet.'))) return;
  try { await api('/system/wifi', 'POST', {enabled: on}); }
  catch (e) { alert(e.message); }
  loadStatus();
}

async function loadSettings() {
  const s = await api('/settings');
  const clips = await api('/media/workingset');
  const sel = document.getElementById('set-defaultClip');
  sel.innerHTML = '<option value="">(none - cue clip 1 and stop)</option>' +
    clips.workingset.map(c =>
      `<option value="${c.name}" ${c.name === s.defaultClip ? 'selected' : ''}>${c.name}</option>`).join('');
  document.getElementById('set-defaultBehaviour').value = s.defaultBehaviour;
  document.getElementById('set-stillDuration').value = s.stillDuration;
  document.getElementById('set-volume').value = s.volume;
  document.getElementById('set-audioDelay').value = s.audioDelay;
  document.getElementById('set-clockOffset').value = s.clockOffset;
  document.getElementById('set-clockSecond').value = s.clockSecond;
  document.getElementById('set-output').value = s.output === 'srt' ? 'srt' : 'hdmi';
  document.getElementById('set-output').dataset.was = s.output;
  document.getElementById('set-hdmiSound').value = s.hdmiSound === '5.1' ? '5.1' : 'stereo';
  document.getElementById('set-hdmiSound').dataset.was = s.hdmiSound;
  document.getElementById('set-txSignal').value = s.txSignal || '';
  document.getElementById('set-syslogServer').value = s.syslogServer || '';
  document.getElementById('set-srtUri').value = s.srtUri || '';
  const au = String(s.srtAudio || 'auto').toLowerCase();
  document.getElementById('set-srtAudio').value =
    ['5.1', 'surround', 'ac3', 'ac-3'].includes(au) ? '5.1'
      : (['copy', 'stereo', 'auto'].includes(au) ? au : 'auto');
  showSrtRows();
}

function showSrtRows() {
  // the SRT rows go with SRT output; the address is kept while on HDMI
  const srt = document.getElementById('set-output').value === 'srt';
  document.getElementById('r-set-srt').style.display = srt ? '' : 'none';
  document.getElementById('r-set-srtaudio').style.display = srt ? '' : 'none';
  document.getElementById('r-set-hdmisound').style.display = srt ? 'none' : '';
  document.getElementById('r-set-txsignal').style.display = srt ? 'none' : '';
}

// A question on the page itself, not a browser pop-up: a browser can block
// pop-ups after a few from one page, and a blocked one counted as No, so a
// change to Automatic was quietly not saved (G8YTZ, 18 Dec 2026). Every
// question on this page asks this way.
function askOnPage(q) {
  return new Promise(resolve => {
    const box = document.getElementById('askbox');
    document.getElementById('askbox-q').textContent = q;
    box.style.display = '';
    const done = v => { box.style.display = 'none'; resolve(v); };
    document.getElementById('askbox-yes').onclick = () => done(true);
    document.getElementById('askbox-no').onclick = () => done(false);
  });
}

async function saveSettings() {
  const msg = document.getElementById('setmsg');
  msg.textContent = 'Saving...';
  const output = document.getElementById('set-output').value;
  const was = document.getElementById('set-output').dataset.was;
  if (output !== was && !(await askOnPage(`Switch the Deck to ${output.toUpperCase()} output? ` +
      'It restarts, so the picture goes for a few seconds.'))) {
    msg.textContent = ''; return;
  }
  // HDMI sound restarts the Deck: ask, and if the answer is no, save the
  // rest and keep HDMI sound as it was (a no here used to drop the whole
  // save without a word, the sound delay with it: 17 Dec 2026).
  const hs = document.getElementById('set-hdmiSound');
  let keptHdmi = false;
  if (output === was && hs.dataset.was && hs.value !== hs.dataset.was && !(await askOnPage(
      `HDMI sound to ${hs.value === '5.1' ? 'Automatic (5.1 when the device takes it)' : '2.0 always'}? ` +
      'The Deck restarts, so the picture goes for a few seconds.'))) {
    hs.value = hs.dataset.was === '5.1' ? '5.1' : 'stereo';
    keptHdmi = true;
  }
  try {
    const r = await api('/settings', 'PUT', {
      output,
      hdmiSound: document.getElementById('set-hdmiSound').value,
      txSignal: document.getElementById('set-txSignal').value.trim(),
      syslogServer: document.getElementById('set-syslogServer').value.trim(),
      defaultClip: document.getElementById('set-defaultClip').value,
      defaultBehaviour: document.getElementById('set-defaultBehaviour').value,
      stillDuration: Number(document.getElementById('set-stillDuration').value),
      volume: Number(document.getElementById('set-volume').value),
      audioDelay: Number(document.getElementById('set-audioDelay').value),
      clockOffset: Number(document.getElementById('set-clockOffset').value),
      clockSecond: document.getElementById('set-clockSecond').value,
      ...(document.getElementById('set-srtUri').value.trim()
          ? {srtUri: document.getElementById('set-srtUri').value.trim(),
             srtAudio: document.getElementById('set-srtAudio').value} : {}),
    });
    if (r && r.restarting) {
      msg.textContent = 'Saved. Restarting...';
      setTimeout(() => location.reload(), 8000);
      return;
    }
    msg.textContent = keptHdmi ? 'Saved (HDMI sound left as it was).' : 'Saved.';
    hs.dataset.was = r && r.hdmiSound ? r.hdmiSound : hs.dataset.was;
    setTimeout(() => msg.textContent = '', 4000);
  } catch (e) { msg.textContent = 'Failed: ' + e.message; }
}


async function loadClock() {
  const c = await api('/clock');
  document.getElementById('ck-call').value = c.call;
  document.getElementById('ck-town').value = c.town;
  document.getElementById('ck-web').value = c.web;
  document.getElementById('ck-clip').value = c.clip;
  const hours = c.hours.length === 12 ? 'all twelve hours'
    : c.hours.length ? 'hours ' + c.hours.join(', ') : 'none yet';
  document.getElementById('ckstatus').innerHTML =
    `Announcements: ${hours}. Music: ${c.music ? c.music + (c.surround ? ' (5.1)' : '') +
      ' <a class="link" onclick="delClockSound(\'music\')">remove</a>' : 'none'}.` +
    ` Sounds in use: ${c.using}${c.built ? ' (built ' + c.built + ')' : ''}.`;
}

async function makeFace() {
  const msg = document.getElementById('ckmsg');
  msg.textContent = 'Drawing the face...';
  try {
    await api('/settings', 'PUT', {
      clockCall: document.getElementById('ck-call').value.trim(),
      clockTown: document.getElementById('ck-town').value.trim(),
      clockWeb: document.getElementById('ck-web').value.trim(),
      clockClip: Number(document.getElementById('ck-clip').value),
    });
    const r = await api('/clock/face', 'POST');
    msg.textContent = 'Made ' + r.name + '. Set it to hold in the clip list.';
    loadClips(); loadClock();
  } catch (e) { msg.textContent = 'Failed: ' + e.message; }
}

async function delClockSound(slot) {
  if (!(await askOnPage('Remove the ' + slot + '?'))) return;
  await api('/clock/sound/' + slot, 'DELETE');
  loadClock();
}

function uploadClockSound(file) {
  return new Promise(resolve => {
    const st = document.getElementById('ckstatus');
    st.textContent = 'Uploading ' + file.name + '...';
    const xhr = new XMLHttpRequest();
    xhr.open('PUT', '/clock/sound/' + encodeURIComponent(file.name) + '?rebuild=0');
    xhr.onload = () => {
      if (xhr.status >= 300) alert(file.name + ' rejected: ' + xhr.responseText);
      resolve();
    };
    xhr.onerror = () => { alert(file.name + ': upload failed'); resolve(); };
    xhr.send(file);
  });
}

async function uploadClockSounds(files) {
  for (const f of files) await uploadClockSound(f);
  document.getElementById('ckstatus').textContent = 'Building the top-of-the-hour sounds (a minute or so)...';
  try { await api('/clock/rebuild', 'POST'); } catch (e) { alert('Could not build the sounds: ' + e.message); }
  loadClock();
}

async function reboot() {
  if (await askOnPage('Reboot the deck now?')) await api('/system/reboot', 'POST');
}

async function shutdown() {
  if (!(await askOnPage('Shut the deck down? It will need the power cycling to start again.'))) return;
  await api('/system/shutdown', 'POST');
  document.getElementById('updinfo').textContent =
    'Shutting down. Wait for the activity light to stop before removing power.';
}

let badgeClip = null;
async function loadBadges() {
  try {
    const o = await api('/system/output');
    const b = o.badges || {};
    const t = o.tx || {}, clean = v => String(v || '').replace(/[^A-Za-z0-9.:\/ ()'-]/g, '');
    const host = clean((t.url || '').replace(/^https?:\/\//, '').replace(/:8090$/, ''));
    // What the box on the HDMI cable takes: 5.1 greyed out if stereo only
    if (o.sink) {
      const k = o.sink, nm = clean(k.name) || 'the device on the HDMI cable';
      const stereoOnly = k.valid && k.max_ch < 6;
      const opt = document.getElementById('opt-51'), sel = document.getElementById('set-hdmiSound');
      opt.textContent = 'Automatic - 5.1 when the device takes it, otherwise 2.0';
      document.getElementById('sinkinfo').innerHTML =
        !k.valid ? 'Nothing on the HDMI cable has said what sound it takes.'
        : stereoOnly ? (sel.dataset.was === '5.1'
            ? `Sending 2.0: ${nm} takes stereo only (5.1 by itself when a device that takes it is plugged in)`
            : `${nm} takes stereo only.`)
        : `<span style="color:#4caf50">&#10003; ${nm} takes up to ${k.max_ch} channels${o.hdmi51 ? ': sending 5.1' : ''}</span>`;
    }
    document.getElementById('txfound').innerHTML =
      !t.active ? (document.getElementById('set-hdmiSound').dataset.was === 'stereo'
          ? 'Off: HDMI sound is set to 2.0 always, so there is nothing to tell the Tx. Choose Automatic to find it.'
          : 'Off: the Deck is sending stereo, as the device on the cable takes stereo only.')
      : t.how === 'found' ? `<span style="color:#4caf50">&#10003; Found <b>${clean(t.name)}</b> on the HDMI cable, at ${host}</span>`
      : t.how === 'typed' ? (t.state === 'unreachable' ? `<span style="color:#e57373">&#10007; No answer from ${host}</span>`
                            : `<span style="color:#4caf50">&#10003; Telling the Tx at ${host}</span>`)
      : t.how === 'notfound' ? `<span style="color:#e57373">&#10007; ${clean(t.why)}</span>`
      : (t.why ? clean(t.why) : 'Looking for the Tx...');
    document.getElementById('badges').innerHTML =
      (b.video ? `<span class="badge vid" title="The picture going out">${b.video}</span>` : '') +
      (b.sound ? `<span class="badge snd" title="The clip's own sound (in)">IN ${b.sound}</span>` : '') +
      (b.out ? `<span class="badge out" title="The sound going down the HDMI cable (out)">OUT ${b.out}</span>` : '') +
      (b.tx ? ((b.tx === 'unreachable' || b.tx === 'notfound')
        ? `<span class="badge txbad" title="${b.tx === 'notfound'
            ? 'The Tx on the HDMI cable did not answer on the network: is it on the same network, with avahi installed? Or type its address in Settings'
            : 'The Deck cannot reach the Tx: the Tx is not being told this clip\'s sound'}">${b.txname ? b.txname.replace(/[^A-Za-z0-9\/ -]/g,'') : 'TX'} NOT TOLD</span>`
        : `<span class="badge tx" title="What the Deck last told the Tx this clip is (${b.txhow === 'found' ? 'Tx found on the HDMI cable' : 'Tx address typed in Settings'})">TOLD ${b.txname ? b.txname.replace(/[^A-Za-z0-9\/ -]/g,'') : 'TX'} ${b.tx}${b.txhow === 'found' ? ' (found)' : ''}</span>`) : '');
  } catch (e) {}
}

// the Tx line and badges change without a clip change (a find, a lost Tx)
setInterval(loadBadges, 3000);

function paint(t) {
  if (t.clipIndex !== badgeClip) { badgeClip = t.clipIndex; loadBadges(); }
  document.getElementById('tc').textContent = t.timecode || '00:00:00:00';
  document.getElementById('status').textContent = t.status || '-';
  document.getElementById('clip').textContent = t.clipIndex ?? '-';
  document.getElementById('loop').textContent = state.loop ? 'on' : 'off';
  document.getElementById('single').textContent = state.singleClip ? 'on' : 'off';
  const h = document.getElementById('health');
  if (t.player) {
    h.textContent = t.player;
    h.className = 'pill ' + (t.player === 'ok' ? 'ok' : 'bad');
  }
  document.querySelectorAll('tr.clip').forEach(tr => {
    tr.classList.toggle('on', Number(tr.dataset.i) === t.clipIndex);
  });
}

async function refresh() {
  try {
    const t = await api('/transports/0');
    if (t.loop !== undefined) { state.loop = t.loop; state.singleClip = t.singleClip; }
    paint(t);
  } catch (e) { document.getElementById('health').textContent = 'offline'; }
}

async function loadClips() {
  const d = await api('/media/workingset');
  document.getElementById('clips').innerHTML = d.workingset.map(c =>
    `<tr class="clip" data-i="${c.clipIndex}" onclick="goto(${c.clipIndex})">
       <td>${c.clipIndex}</td><td>${c.name}</td><td>${c.kind} ${c.codec}</td>
       <td>${c.duration}</td>
       <td onclick="event.stopPropagation()">
         <select onchange="setBehaviour('${c.name}', this.value)">
           ${['auto','once','loop','hold'].map(b =>
             `<option value="${b}" ${b === c.behaviour ? 'selected' : ''}>${b}</option>`).join('')}
         </select>
       </td>
       <td onclick="event.stopPropagation()">
         <input type="checkbox" ${c.dog ? 'checked' : ''}
                title="Untick for clips that carry their own ident, such as test cards"
                onchange="setDog('${c.name}', this.checked)">
       </td>
       <td onclick="event.stopPropagation()" style="white-space:nowrap">${c.kind === 'video'
         ? `<input type="number" min="0" step="0.04" value="${c.trimIn || 0}" style="width:5.5em"
                   title="In: seconds into the file (starts at the keyframe at or before it)"
                   onchange="setTrim('${c.name}', {in: Number(this.value)})">
            <input type="number" min="0" step="0.04" value="${c.trimOut || 0}" style="width:5.5em"
                   title="Out: seconds into the file; 0 = its own end"
                   onchange="setTrim('${c.name}', {out: Number(this.value)})">`
         : ''}</td>
       <td class="del" onclick="event.stopPropagation(); del('${c.name}')">&times;</td>
     </tr>`).join('');
}

async function del(name) {
  if (!(await askOnPage('Delete ' + name + '?'))) return;
  await api('/media/' + encodeURIComponent(name), 'DELETE');
  loadClips();
}

function upload(file) {
  return new Promise((resolve, reject) => {
    const box = document.getElementById('progress');
    const line = document.createElement('div');
    line.innerHTML = `${file.name} <div class="bar"><i></i></div>`;
    box.appendChild(line);
    const bar = line.querySelector('i');
    const xhr = new XMLHttpRequest();
    xhr.open('PUT', '/media/upload/' + encodeURIComponent(file.name));
    xhr.upload.onprogress = e => {
      if (e.lengthComputable) bar.style.width = (e.loaded / e.total * 100) + '%';
    };
    xhr.onload = () => {
      if (xhr.status < 300) { bar.style.width = '100%'; resolve(); }
      else { line.innerHTML = `${file.name} &mdash; rejected: ${xhr.responseText}`; reject(); }
    };
    xhr.onerror = () => { line.innerHTML = `${file.name} &mdash; upload failed`; reject(); };
    xhr.send(file);
  });
}

async function uploadAll(files) {
  for (const f of files) { try { await upload(f); } catch (e) {} }
  loadClips();
}

const drop = () => document.getElementById('drop');
document.addEventListener('DOMContentLoaded', () => {
  const d = drop();
  ['dragenter','dragover'].forEach(ev => d.addEventListener(ev, e => {
    e.preventDefault(); d.classList.add('over'); }));
  ['dragleave','drop'].forEach(ev => d.addEventListener(ev, e => {
    e.preventDefault(); d.classList.remove('over'); }));
  d.addEventListener('drop', e => uploadAll(e.dataTransfer.files));
  const cd = document.getElementById('ckdrop');
  ['dragenter','dragover'].forEach(ev => cd.addEventListener(ev, e => {
    e.preventDefault(); cd.classList.add('over'); }));
  ['dragleave','drop'].forEach(ev => cd.addEventListener(ev, e => {
    e.preventDefault(); cd.classList.remove('over'); }));
  cd.addEventListener('drop', e => uploadClockSounds(e.dataTransfer.files));
  document.getElementById('ckfile').addEventListener('change', e => uploadClockSounds(e.target.files));
  document.getElementById('file').addEventListener('change', e => uploadAll(e.target.files));
  const dd = document.getElementById('dogdrop');
  ['dragenter','dragover'].forEach(ev => dd.addEventListener(ev, e => {
    e.preventDefault(); dd.classList.add('over'); }));
  ['dragleave','drop'].forEach(ev => dd.addEventListener(ev, e => {
    e.preventDefault(); dd.classList.remove('over'); }));
  dd.addEventListener('drop', e => uploadDog(e.dataTransfer.files[0]));
  document.getElementById('dogfile').addEventListener('change', e => uploadDog(e.target.files[0]));
});

(async () => {
  const s = await api('/system');
  document.getElementById('model').textContent = s.model + ' \\u00b7 v' + s.softwareVersion;
  document.getElementById('fmt').textContent = s.videoFormat;
  await loadClips();
  refresh();
  checkUpdate();
  loadStatus();
  loadSettings();
  loadClock();
  loadDog();
  setInterval(refresh, 1000);
  setInterval(loadStatus, 5000);
  setInterval(loadBadges, 5000);
})();
</script>
<div id="askbox" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:1000">
  <div style="max-width:460px;margin:20vh auto;background:#222;border:1px solid #555;border-radius:8px;padding:18px">
    <div id="askbox-q" style="margin-bottom:14px"></div>
    <button id="askbox-yes">Yes</button> <button id="askbox-no">No</button></div></div>
</body>
</html>
"""
