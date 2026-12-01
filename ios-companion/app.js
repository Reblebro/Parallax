(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const APP_VERSION = '0.7.3';
  const MODES = ['native', 'chat', 'explore', 'challenge'];
  const HISTORY_KEY = 'seth-ios-conversations-v2';
  const TOKEN_KEY = 'seth-ios-token';
  const MODE_KEY = 'seth-ios-selected-mode-v2';
  const TAB_KEY = 'seth-ios-selected-tab-v2';
  const PHONE_DIAG_KEY = 'seth-ios-phone-diagnostics-optin-v1';
  const DEV_PENDING_KEY = 'parallax-synapse-pending-v1';
  const NODE_TOKEN_KEY = 'parallax-synapse-token-v1';
  const NODE_ID_KEY = 'parallax-synapse-id-v1';
  let nodeToken = safeGet(NODE_TOKEN_KEY) || '';
  let nodeId = safeGet(NODE_ID_KEY) || '';
  let nodeLastProbe = 0;
  const PHONE_SECONDS = 5000;
  const MAX_ENTRIES = 48;
  const MAX_SAVED_BYTES = 85000;
  const MAX_CONTEXT_BYTES = 11000;
  let token = safeGet(TOKEN_KEY) || '';
  let ready = false;
  let pollInFlight = false;
  let pollTimer = null;
  let pollFailures = 0;
  let sending = false;
  let pendingReload = false;
  let lastVersionCheck = 0;
  let registration;
  let lastClientEvent = 0;
  let selectedHours = 1;
  let lastProbeMs = null;
  let currentTab = 'home';
  let conversations = readConversations();
  let phoneConsent = safeGet(PHONE_DIAG_KEY) === 'yes';
  let identityEpoch = 0; // Old HTTP results must never re-pair or repopulate erased chats.
  let conversationEpoch = 0; // Clearing a chat invalidates its in-flight response.
  let sharingEpoch = 0; // Cancel pending collection when consent changes.
  let hostPhoneReady = false;
  let hostPhoneEnabling = null;
  let phoneInFlight = false;
  let phoneLastSent = 0;
  let phoneErrors = 0;
  let fpsLatest = null;
  let motionSummary = {motion_rms:null, motion_samples:null};
  let lastPhone = null;
  let sampleFrameInProgress = false;
  let lastFpsAt = 0;
  const friendlyMode = mode => mode === 'native' ? 'Native Naroth' : `Ollama / ${mode}`;

  function safeGet(key) { try { return localStorage.getItem(key); } catch { return null; } }
  function safeSet(key, value) { try { localStorage.setItem(key, value); return true; } catch { return false; } }
  function safeRemove(key) { try { localStorage.removeItem(key); } catch {} }
  function emptySession() { return {entries: [], draft: ''}; }
  function readConversations() {
    const store = Object.fromEntries(MODES.map(m => [m, emptySession()]));
    try {
      const raw = safeGet(HISTORY_KEY);
      if (!raw || raw.length > MAX_SAVED_BYTES * MODES.length) return store;
      const saved = JSON.parse(raw);
      for (const mode of MODES) {
        const session = saved?.[mode];
        if (!session || !Array.isArray(session.entries)) continue;
        store[mode].entries = session.entries.slice(-MAX_ENTRIES).filter(e =>
          e && ['user','assistant','error'].includes(e.role) && typeof e.content === 'string'
          && e.content.length <= 32000 && typeof e.time === 'number'
        ).map(e => ({role:e.role, content:e.content, time:e.time,
                     metadata:typeof e.metadata === 'string' ? e.metadata.slice(0,120) : '', eligible:e.eligible === true}));
        if (typeof session.draft === 'string') store[mode].draft = session.draft.slice(0,4096);
      }
    } catch { /* Keep a usable empty app if stored data is corrupt or unavailable. */ }
    return store;
  }
  function saveConversations() {
    for (const mode of MODES) {
      const s = conversations[mode];
      if (s.entries.length > MAX_ENTRIES) s.entries = s.entries.slice(-MAX_ENTRIES);
      while (s.entries.length && new TextEncoder().encode(JSON.stringify(s)).length > MAX_SAVED_BYTES) s.entries.shift();
    }
    return safeSet(HISTORY_KEY, JSON.stringify(conversations));
  }
  async function api(path, options = {}) {
    if (!token) throw new Error('Not paired');
    const headers = {'Authorization': 'Bearer ' + token, ...(options.body ? {'Content-Type': 'application/json'} : {})};
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), options.method === 'POST' && path === '/api/chat' ? 110000 : 7000);
    const start = performance.now();
    try {
      const res = await fetch(path, {...options, headers, signal:controller.signal, credentials:'same-origin', cache:'no-store'});
      if(path==='/api/snapshot' || path==='/api/version') lastProbeMs = Math.round(performance.now()-start);
      if (!res.ok) throw new Error(res.status === 401 || res.status === 403 ? 'Incorrect pairing token' : `Bridge returned HTTP ${res.status}`);
      return res.json();
    } finally {clearTimeout(timeout);}
  }
  function clientEvent(event) {
    if (!token || !ready || document.visibilityState === 'hidden') return;
    const now = Date.now();
    if (event === 'visible' && now - lastClientEvent < 10000) return;
    lastClientEvent = now;
    // Fixed, non-identifying codes only: no locations, logs, prompts, sensor data or identifiers.
    api('/api/client-event',{method:'POST',body:JSON.stringify({event})}).catch(()=>{});
  }

  function sampleFrameRate() {
    if (sampleFrameInProgress || document.visibilityState !== 'visible' ||
        Date.now() - lastFpsAt < 30000 || !window.requestAnimationFrame) return;
    lastFpsAt=Date.now();sampleFrameInProgress=true;
    let first=null,frames=0;
    const tick=t=>{
      if (first===null) first=t;
      frames++;
      if (t-first >= 1000 || document.visibilityState!=='visible') {
        if (t-first >= 700) fpsLatest=Math.min(240,Math.round(frames*1000/(t-first)*10)/10);
        sampleFrameInProgress=false;
      } else requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }
  function safeMetric(x, lo, hi, places=1) {
    return Number.isFinite(x) && x>=lo && x<=hi ? Number(x.toFixed(places)) : null;
  }
  async function phoneMeasure() {
    let storageUsed=null,storageQuota=null;
    if(navigator.storage?.estimate) {
      try {
        const estimate = await navigator.storage.estimate();
        storageUsed=safeMetric(estimate.usage/1048576,0,131072);
        storageQuota=safeMetric(estimate.quota/1048576,0,131072);
      } catch { /* Unsupported or restricted: never fabricate data. */ }
    }
    return {
      schema:1, visible:document.visibilityState==='visible', online:navigator.onLine===true,
      standalone:window.matchMedia('(display-mode: standalone)').matches || navigator.standalone===true,
      viewport_w:Math.max(200,Math.min(8192,Math.round(window.innerWidth))),
      viewport_h:Math.max(200,Math.min(8192,Math.round(window.innerHeight))),
      pixel_ratio:safeMetric(window.devicePixelRatio,0.5,8),
      link_rtt_ms:safeMetric(lastProbeMs,0,60000),frame_rate_hz:safeMetric(fpsLatest,0,240),
      storage_used_mib:storageUsed,storage_quota_mib:storageQuota,
      service_worker:Boolean(navigator.serviceWorker?.controller),
      failures:Math.min(phoneErrors,1000000),
      motion_api:typeof DeviceMotionEvent !== 'undefined',
      battery_api:typeof navigator.getBattery === 'function',
      connection_api:!!navigator.connection,
      storage_api:typeof navigator.storage?.estimate==='function',
      camera_api:typeof navigator.mediaDevices?.getUserMedia==='function',
      location_api:typeof navigator.geolocation?.getCurrentPosition==='function',
      motion_rms:motionSummary.motion_rms,motion_samples:motionSummary.motion_samples
    };
  }
  function renderPhoneLocal(sample){
    if(!sample)return;
    $('phone-rtt').replaceChildren(document.createTextNode(sample.link_rtt_ms===null?'--':String(Math.round(sample.link_rtt_ms))),Object.assign(document.createElement('small'),{textContent:'ms'}));
    $('phone-viewport').textContent=sample.viewport_w+'×'+sample.viewport_h;
    $('phone-local').textContent = [
      `Viewport: ${sample.viewport_w} × ${sample.viewport_h} CSS pixels @ ${sample.pixel_ratio ?? '?'} DPR`,
      `Home Screen mode: ${sample.standalone ? 'yes':'no'} · Network: ${sample.online ? 'online':'offline'}`,
      `Observed API request time: ${sample.link_rtt_ms ?? 'unavailable'} ms`,
      `Frame callback estimate: ${sample.frame_rate_hz ?? 'unavailable'} Hz (not panel hardware refresh)`,
      `Site storage estimate: ${sample.storage_used_mib ?? '?'} / ${sample.storage_quota_mib ?? '?'} MiB`,
      `Service worker controlling page: ${sample.service_worker ? 'yes':'no'}`,
      `Available APIs: motion ${sample.motion_api?'yes':'no'}, battery ${sample.battery_api?'yes':'no'}, network info ${sample.connection_api?'yes':'no'}`,
      `Camera API ${sample.camera_api?'available (permission required)':'unavailable'}, location API ${sample.location_api?'available (permission required)':'unavailable'}`,
      `Motion test RMS: ${sample.motion_rms ?? 'not tested'} m/s² over ${sample.motion_samples ?? 0} events`,
      `Observed app/network failures: ${sample.failures} · No private sensor streams collected`
    ].join('\n');
  }
  function renderPhoneHost(phone){
    $('phone-state').textContent = !phoneConsent?'DISABLED':phone?.fresh?'REPORTING':phone?.present?'STALE':'AWAITING';
    $('phone-age').textContent = phone?.present?ageText(phone.age_seconds):'--';
    $('phone-diag-state').textContent = !phoneConsent?'LOCAL ONLY':phone?.fresh?'RECEIVED':phone?.present?'STALE':'AWAITING';
    $('phone-host').textContent = phone?.present
      ? `Last received on Naroth: ${ageText(phone.age_seconds)} · ${phone.fresh?'fresh':'stale'}\n`+
        `Browser link: ${phone.sample?.link_rtt_ms ?? 'unknown'} ms · Browser frame estimate: ${phone.sample?.frame_rate_hz ?? 'unknown'} Hz\n`+
        `Independent host sampling continues even if the phone is asleep.`
      : 'No opted-in phone observations received by Naroth.';
  }
  async function revokeHostConsent(pairedToken){
    if (!pairedToken) return true;
    // Distinguish a confirmed host revocation from an offline/unreachable host.
    // Keep the old token only within this request, never in an outgoing URL.
    const controller = new AbortController();
    const timeout = setTimeout(()=>controller.abort(),7000);
    try {
      const response = await fetch('/api/phone-consent', {
        method:'POST', cache:'no-store', credentials:'same-origin', signal:controller.signal,
        headers:{'Authorization':'Bearer '+pairedToken,'Content-Type':'application/json'},
        body:JSON.stringify({enabled:false})
      });
      return response.ok;
    } catch { return false; }
    finally {clearTimeout(timeout);}
  }
  async function ensureHostConsent(){
    if (hostPhoneReady) return true;
    if (hostPhoneEnabling) return hostPhoneEnabling;
    const identity = identityEpoch, sharing = sharingEpoch, pairedToken = token;
    hostPhoneEnabling = (async()=>{
      try {
        await api('/api/phone-consent',{method:'POST',body:JSON.stringify({enabled:true})});
        if (!phoneConsent || identity !== identityEpoch || sharing !== sharingEpoch) {
          await revokeHostConsent(pairedToken);
          return false;
        }
        hostPhoneReady = true;
        return true;
      } catch {return false;}
      finally {hostPhoneEnabling = null;}
    })();
    return hostPhoneEnabling;
  }
  async function phoneSend(force=false){
    if(!phoneConsent||!token||!ready||phoneInFlight||document.visibilityState!=='visible')return;
    if(!force && Date.now()-phoneLastSent<PHONE_SECONDS)return;
    phoneInFlight=true;phoneLastSent=Date.now();
    const identity=identityEpoch, sharing=sharingEpoch;
    try{
      const data=await phoneMeasure();
      if (identity!==identityEpoch || sharing!==sharingEpoch || !phoneConsent || !token || !ready) return;
      lastPhone=data;renderPhoneLocal(data);
      if (!await ensureHostConsent()) return;
      if (identity!==identityEpoch || sharing!==sharingEpoch || !phoneConsent || !token || !ready) return;
      await api('/api/phone-sample',{method:'POST',body:JSON.stringify(data)});
      if (identity===identityEpoch && sharing===sharingEpoch) $('phone-feedback').textContent='Limited, opted-in browser measurements shared while visible.';
    }catch{
      if (identity===identityEpoch && sharing===sharingEpoch) {
        phoneErrors++;$('phone-feedback').textContent='Phone diagnostics could not reach Naroth.';
      }
    }
    finally{phoneInFlight=false;}
  }
  async function motionTest(){
    if(!phoneConsent) {$('phone-feedback').textContent='Enable phone diagnostics sharing first.';return;}
    if(typeof DeviceMotionEvent==='undefined'){$('phone-feedback').textContent='Motion sensors unavailable in this browser.';return;}
    const button=$('motion-test');button.disabled=true;
    try{
      if(typeof DeviceMotionEvent.requestPermission==='function'){
        const permission=await DeviceMotionEvent.requestPermission();
        if(permission!=='granted')throw Error('Permission not granted');
      }
      let sum=0, count=0;
      await new Promise(resolve=>{
        const sample=e=>{
          if(document.visibilityState!=='visible')return;
          const a=e.acceleration;
          if(!a||!Number.isFinite(a.x)||!Number.isFinite(a.y)||!Number.isFinite(a.z))return;
          if(count>=1000)return;
          const m=a.x*a.x+a.y*a.y+a.z*a.z;
          if(m<=2500){sum+=m;count++;}
        };
        window.addEventListener('devicemotion',sample,{passive:true});
        setTimeout(()=>{window.removeEventListener('devicemotion',sample);resolve();},10000);
      });
      motionSummary={motion_rms:count?Math.round(Math.sqrt(sum/count)*10)/10:null,motion_samples:count};
      $('phone-feedback').textContent=count?`Motion test complete: ${count} aggregated samples, no raw motion stored.`:'No acceleration events exposed.';
      const data=await phoneMeasure();lastPhone=data;renderPhoneLocal(data);phoneSend(true);
    }catch{$('phone-feedback').textContent='Motion test unavailable or permission denied.';}
    finally{button.disabled=false;}
  }
  function connection(state, text) {
    $('connection').className = 'connection ' + state;
    $('connection-text').textContent = text;
    $('host-status').textContent = state === 'online' ? '● LIVE HOST LINK' : state === 'offline' ? 'HOST UNREACHABLE' : 'AWAITING PAIRING';
    $('host-status').classList.toggle('live', state === 'online');
    ready = state === 'online';
  }
  function clearPrivateView() {
    // When a user forgets pairing, old host readings must not remain on-screen.
    for (const key of ['cpu', 'ram', 'gpu']) usage(key, null);
    for (const key of ['cpu-spark', 'gpu-spark']) $(key).setAttribute('points','');
    $('ram-sub').textContent = 'Memory unavailable';
    $('gpu-sub').textContent = 'GPU unavailable';
    $('uptime-num').textContent = '--';
    $('uptime-fill').style.width = '0%';
    $('collector-state').textContent = 'NOT CONNECTED';
    $('link-latency').textContent = '--';
    $('sample-count').textContent = 'Host telemetry requires private pairing.';
    $('last-sync').textContent = 'Not synchronized';
    for (const name of ['native','ollama']) engine(name,null);
    for (const name of ['updater','verification','activation']) report(name,null);
    for (const name of ['anubis','scale','scale-build','mailbox']) renderProject(name,null);
    renderEvents([]);
    $('deployment-state').textContent = 'UNKNOWN';
    $('host-version').textContent = '--';
    $('pair-state').textContent = 'Not paired';
    $('home-hint').textContent = 'Pair in Settings to see live Naroth telemetry.';
    renderPhoneHost(null);
    // Development receipts also belong to the authenticated host view.
    // Clearing only CPU/project cards would leave prior host evidence visible.
    $('dev-link-state').textContent = 'UNPAIRED';
    $('dev-backend').textContent='Unknown';
    $('dev-phase').textContent='No verified activity';
    $('dev-target').textContent='None';
    $('dev-review').hidden=true;
    $('dev-controller').textContent = 'Not connected';
    $('dev-observed').textContent = 'Unavailable';
    $('dev-waypoint').textContent = 'Not configured';
    $('dev-task-state').textContent = 'None';
    $('dev-last').textContent = 'No verified development result received.';
    $('dev-feedback').textContent = 'Only authenticated, allowlisted requests are accepted.';
    devLastPoll = 0;
    lastProbeMs = null;
  }
  function usage(id, value) {
    const num = $(id + '-num'), bar = $(id + '-fill');
    if (Number.isFinite(value)) {
      num.replaceChildren(document.createTextNode(String(Math.round(value))), Object.assign(document.createElement('small'), {textContent: '%'}));
      bar.style.width = Math.max(0, Math.min(100, value)) + '%';
    } else { num.textContent = '--'; bar.style.width = '0%'; }
  }
  function engine(id, state) {
    $(id + '-state').textContent = state?.available ? 'AVAILABLE' : 'UNAVAILABLE';
    $(id + '-state').classList.toggle('good', Boolean(state?.available));
    $(id + '-description').textContent = state?.model ? String(state.model) : 'Not configured';
  }
  function report(id, data) {
    $(id + '-details').textContent = data ? JSON.stringify(data, null, 2) : 'No report available yet';
    $(id === 'updater' ? 'update-status' : id + '-status').textContent = data ? 'FOUND' : 'NOT FOUND';
  }
  function sparkline(id, points, key) {
    const valid = (points || []).filter(x => Number.isFinite(x?.[key])).slice(-48);
    if (valid.length < 2) { $(id).setAttribute('points',''); return; }
    const step = 140 / (valid.length - 1);
    $(id).setAttribute('points', valid.map((p,i) => `${(i*step).toFixed(1)},${(30-p[key]*0.28).toFixed(1)}`).join(' '));
  }
  function ageText(age) {
    if (!Number.isFinite(age)) return 'Age unknown';
    if (age < 60) return 'just now';
    if (age < 3600) return `${Math.floor(age/60)}m ago`;
    if (age < 86400) return `${Math.floor(age/3600)}h ago`;
    return `${Math.floor(age/86400)}d ago`;
  }
  function renderProject(key, data) {
    const s = data || {present:false, freshness:'unavailable'};
    const pill = $(key + '-health');
    pill.textContent = !s.present ? 'MISSING' : s.freshness === 'stale' ? 'STALE' : 'SNAPSHOT';
    pill.classList.toggle('live', Boolean(s.present && s.freshness === 'recent'));
    $(key + '-summary').textContent = s.present
      ? `Report last saved ${ageText(s.age_seconds)}. ${s.freshness === 'stale' ? 'This record may be outdated.' : 'A saved snapshot is available.'}`
      : 'No validated report available on this host.';
    const parent = $(key + '-metrics'); parent.replaceChildren();
    if (!s.present) return;
    const items = [];
    if (s.revision) items.push(['Revision', s.revision]);
    for (const [label, field] of [['Lines','lines'], ['Matched','matched_lines'], ['Faults','low_address_faults'],
      ['Frames','native_frame_count'], ['Exit','reported_exit_code']]) {
      const value = s.metrics?.[field]; if (Number.isInteger(value)) items.push([label,value]);
    }
    if (key === 'mailbox') {
      items.push(['Requests',s.requests ?? 0]);
      for (const [status,value] of Object.entries(s.statuses || {})) items.push([status,value]);
    }
    for (const [label, value] of items.slice(0,8)) {
      const badge = document.createElement('span'); badge.textContent = `${label}: ${value}`; parent.appendChild(badge);
    }
    if (!items.length) {const badge = document.createElement('span'); badge.textContent = 'No numerical evidence in report';parent.appendChild(badge);}
  }
  function renderEvents(events) {
    const list = $('event-list'); list.replaceChildren();
    if (!events?.length) {
      const empty = document.createElement('div');empty.className='empty-mini';empty.textContent='No changes observed yet.'; list.appendChild(empty); return;
    }
    for (const entry of events.slice(0,20)) {
      const row = document.createElement('div');row.className='event-row';
      const dot = document.createElement('span');dot.className='event-dot';
      const title = document.createElement('div');
      const heading=document.createElement('b');heading.textContent=String(entry.source).replace(/^project:|^system:/,'');
      const small=document.createElement('small');small.textContent=`${entry.kind} · ${entry.detail}`;
      title.append(heading,small);
      const time=document.createElement('time');time.textContent=new Date(entry.timestamp*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'});
      row.append(dot,title,time);list.appendChild(row);
    }
  }
  async function poll() {
    if (pollInFlight || !token || document.visibilityState === 'hidden') return;
    pollInFlight = true;
    const identity = identityEpoch;
    try {
      // One lightweight request. Host-side monitor performs costly probes independently.
      const snapshot = await api('/api/snapshot');
      if (identity !== identityEpoch || !token) return;
      const overview = snapshot.overview, diag = snapshot.diagnostics, projects = snapshot.projects;
      const telemetry = selectedHours === 1 ? snapshot.telemetry : await api(`/api/telemetry?hours=${selectedHours}`);
      if (identity !== identityEpoch || !token) return;
      connection('online','Connected');
      pollFailures = 0;
      $('last-sync').textContent = 'Synced ' + new Date().toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'});
      usage('cpu',overview.cpu_percent);usage('ram',overview.memory?.percent);usage('gpu',overview.gpu?.percent);
      $('ram-sub').textContent = overview.memory ? `${overview.memory.used_gib} / ${overview.memory.total_gib} GiB` : 'Memory unavailable';
      $('gpu-sub').textContent = overview.gpu ? `${overview.gpu.vram_used_mib} / ${overview.gpu.vram_total_mib} MiB VRAM · ${overview.gpu_age_seconds ?? '?'}s old` : 'GPU unavailable';
      const uptime = overview.uptime_seconds;
      $('uptime-num').replaceChildren(document.createTextNode(uptime < 3600 ? String(Math.floor(uptime/60)) : String(Math.floor(uptime/3600))),
        Object.assign(document.createElement('small'), {textContent:uptime < 3600 ? 'm' : 'h'}));
      $('uptime-fill').style.width = (Math.min(100, uptime/86400*100)) + '%';
      sparkline('cpu-spark',telemetry.points,'cpu');sparkline('gpu-spark',telemetry.points,'gpu');
      $('sample-count').textContent = `Host collects every ${overview.collection?.interval_seconds || '?'}s while Naroth runs · ${telemetry.points?.length || 0} chart buckets · 7-day local retention.`;
      $('link-latency').textContent = Number.isFinite(lastProbeMs) ? `${lastProbeMs} ms` : 'Unknown';
      const collector = overview.collection || {};
      $('collector-state').textContent = collector.healthy
        ? `ACTIVE · ${collector.sample_age_seconds ?? '?'}s since sample`
        : collector.last_sample_at ? `STALE · ${collector.sample_age_seconds ?? '?'}s since sample` : 'AWAITING SAMPLE';
      engine('native', overview.chat?.native);engine('ollama',overview.chat?.ollama);
      report('updater',diag.updater);report('verification',diag.verification);report('activation',diag.activation);
      for (const key of ['anubis','scale','scale-build','mailbox']) renderProject(key,projects.projects?.[key]);
      renderEvents(snapshot.events?.events || []);
      $('deployment-state').textContent = snapshot.update?.deployment?.status || 'NOT INSTALLED';
      const hostVersion = snapshot.update?.installed || 'unknown';
      $('host-version').textContent = `${hostVersion} · phone UI ${APP_VERSION}`;
      if (hostVersion !== 'unknown' && hostVersion !== APP_VERSION) {
        $('update-feedback').textContent = `Host ${hostVersion}, phone shell ${APP_VERSION}. Checking for an update…`;
        if (registration && Date.now() - lastVersionCheck > 30000) {
          lastVersionCheck = Date.now(); registration.update().catch(() => {});
        }
      }
      $('home-hint').textContent='Host telemetry runs while Naroth is on, even if the iPhone app is closed. iOS may suspend web-app background activity.';
      $('pair-state').textContent = 'Paired';
      renderPhoneHost(snapshot.phone);
      phoneSend();
      if (Number.isFinite(lastProbeMs) && lastProbeMs > 2000) clientEvent('slow-link');
    } catch (err) {
      if (identity !== identityEpoch || !token) return;
      pollFailures = Math.min(5, pollFailures + 1);
      connection('offline',err.message.includes('pairing token') ? 'Invalid token' : 'Offline');
      $('home-hint').textContent = err.message + '. The app shell and your saved chats remain available offline.';
      $('last-sync').textContent = 'Waiting for bridge';
    } finally {pollInFlight = false;}
  }

  function schedulePoll() {
    // One scheduled refresh at a time. Fast while viewing host metrics, slower
    // for background tabs and with capped backoff after a broken connection.
    if (pollTimer !== null) clearTimeout(pollTimer);
    const connected = Boolean(token && navigator.onLine && ready);
    const normal = currentTab === 'home' ? 2000 : currentTab === 'diag' ? 4000 : 8000;
    const delay = document.visibilityState === 'hidden' ? 15000
      : !token ? 15000 : !navigator.onLine ? 15000
      : connected ? normal : Math.min(60000, 2000 * (2 ** Math.min(5,pollFailures)));
    pollTimer = setTimeout(async () => { await poll(); if(currentTab==='projects')refreshDevelopment(); schedulePoll(); }, delay);
  }

  // The server owns task state. This device keeps only a single explicit,
  // bounded request ID so an interrupted delivery can safely be retried.
  // Node-scoped protocol. Never reuse a node token for chat or owner approvals.
  async function nodeApi(path, options={}) {
    const credential=nodeToken;
    if(!credential)throw new Error('node_not_enrolled');
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),7000);
    try {
      const response=await fetch(path,{
        method:options.method||'GET',
        body:options.body,
        headers:{Authorization:'Bearer '+credential,
                 ...(options.body?{'Content-Type':'application/json'}:{})},
        credentials:'same-origin',cache:'no-store',signal:controller.signal
      });
      const data=await response.json();
      if(!response.ok)throw new Error(data?.error||'node_http_'+response.status);
      return data;
    } finally {clearTimeout(timeout);}
  }
  function resetNodePanel(status='NOT ENROLLED') {
    $('synapse-link-state').textContent=status;
    $('synapse-node-id').textContent=nodeId?nodeId.slice(0,12)+'…':'Not enrolled';
    $('synapse-protocol').textContent='Unavailable';
    $('synapse-source').textContent='Not verified';
    $('synapse-controller').textContent='No live observation';
    $('synapse-scope').textContent='None';
    $('synapse-expiry').textContent='Not verified';
  }
  async function refreshNode(force=false) {
    if(!nodeToken){resetNodePanel();return;}
    if(document.visibilityState==='hidden')return;
    if(!force && Date.now()-nodeLastProbe<8000)return;
    const epoch=identityEpoch,credential=nodeToken;
    try {
      const result=await nodeApi('/api/node/handshake');
      if(epoch!==identityEpoch || credential!==nodeToken)return;
      if(result.format!=='parallax-naroth-node-v1'||result.protocol_version!==1)
        throw new Error('unsupported_protocol');
      nodeLastProbe=Date.now();
      $('synapse-link-state').textContent='AUTHENTICATED';
      $('synapse-node-id').textContent=result.node.node_id.slice(0,12)+'…';
      $('synapse-protocol').textContent='Bridge verified · v'+result.protocol_version;
      $('synapse-source').textContent=(result.naroth?.state||'unknown').replaceAll('_',' ');
      const sup=result.naroth?.supervisor||{};
      $('synapse-controller').textContent=sup.state==='recent_heartbeat'
        ? (sup.controller_running?'Recent bounded session':'Recent '+(sup.phase||'supervisor')+' status')
        : sup.state==='stale'?'STALE · not live'
        : (sup.state||'not configured').replaceAll('_',' ');
      $('synapse-scope').textContent=(result.node.scopes||[]).join(', ')||'None';
      $('synapse-expiry').textContent=result.node.expires_at
        ? new Date(result.node.expires_at*1000).toLocaleString():'Unknown';
      $('synapse-feedback').textContent='Authenticated bridge. Development execution: disabled. Owner controls production releases.';
    } catch(e) {
      if(epoch!==identityEpoch || credential!==nodeToken)return;
      resetNodePanel(navigator.onLine?'UNVERIFIED':'OFFLINE');
      $('synapse-feedback').textContent='No authenticated node observation. '+(e.message==='node_credential_required'?'Credential expired or revoked.':'Bridge unavailable or protocol incompatible.');
    }
  }
  $('synapse-enroll').addEventListener('click',async()=>{
    if(!token){$('synapse-feedback').textContent='Pair with the owner host before enrolling this browser.';return;}
    if(nodeToken){$('synapse-feedback').textContent='This browser already has a node identity. Revoke it before replacing.';return;}
    const epoch=identityEpoch;
    $('synapse-feedback').textContent='Requesting a scoped, expiring node identity…';
    try {
      const result=await api('/api/node/enroll',{method:'POST',body:JSON.stringify({
        label:'Parallax browser',scopes:['status:read','task:observe']})});
      if(epoch!==identityEpoch||!token)return;
      if(result.format!=='parallax-naroth-node-v1' ||
         !/^[0-9a-f]{32}$/.test(result.node_id) || !/^px1_[\w-]{36,}$/.test(result.token))
        throw new Error('invalid_enrollment_response');
      nodeToken=result.token;nodeId=result.node_id;
      safeSet(NODE_TOKEN_KEY,nodeToken);safeSet(NODE_ID_KEY,nodeId);
      $('synapse-feedback').textContent='Node enrolled. Confirming live protocol handshake…';
      refreshNode(true);
    } catch {if(epoch===identityEpoch)$('synapse-feedback').textContent='Enrollment failed. No new local node identity accepted.';}
  });
  $('synapse-refresh').addEventListener('click',()=>refreshNode(true));
  $('synapse-revoke').addEventListener('click',async()=>{
    if(!token||!nodeId){$('synapse-feedback').textContent='No paired owner host or registered node to revoke.';return;}
    const epoch=identityEpoch,revokedId=nodeId;
    try {
      const response=await api('/api/node/revoke',{method:'POST',body:JSON.stringify({node_id:revokedId})});
      if(epoch!==identityEpoch||revokedId!==nodeId)return;
      if(typeof response.revoked!=='boolean')throw new Error('invalid_revocation_response');
      nodeToken='';nodeId='';safeRemove(NODE_TOKEN_KEY);safeRemove(NODE_ID_KEY);safeRemove(DEV_PENDING_KEY);
      resetNodePanel();
      $('synapse-feedback').textContent='Host confirmed revocation; this browser has no node credential.';
    } catch {if(epoch===identityEpoch)$('synapse-feedback').textContent='Host revocation NOT confirmed. Credential retained for a later attempt.';}
  });
  let devInFlight = false;
  let devLastPoll = 0;
  function devPending() {
    try {
      const value=JSON.parse(safeGet(DEV_PENDING_KEY)||'null');
      if (!value || !/^[0-9a-f]{32}$/.test(value.id) ||
          !['inspect_mobile_source','observe_self_development','request_development_review'].includes(value.kind) ||
          !Number.isFinite(value.at) || Date.now()-value.at>=86400000 || value.at>Date.now()+60000) {
        safeRemove(DEV_PENDING_KEY);return null;
      }
      return value;
    } catch {safeRemove(DEV_PENDING_KEY);return null;}
  }
  function devStatusLine(task) {
    if (!task) return 'No task receipt';
    const when=task.finished_at||task.created_at;
    const date=when?new Date(when*1000).toLocaleString():'unknown time';
    const e=task.result?.evidence;
    const source=e?.integrity==='verified'?`Verified source ${e.version}`:
      e?.state==='historical_receipt'?`Historic ${e.controller||'Naroth'} ${e.status}`:
      task.result?.handoff==='awaiting_host_authorization'?'Review recorded. No experiment started.':
      e?.state||task.result?.reason||'No result yet';
    return `${task.kind} · ${task.state}
${date}
${source}`;
  }
  async function refreshDevelopment(force=false) {
    if(currentTab==='projects')refreshNode();
    if(!token || document.visibilityState==='hidden' || (currentTab!=='projects' && !force))return;
    if(devInFlight || (!force && Date.now()-devLastPoll<10000))return;
    devInFlight=true;const epoch=identityEpoch;
    try {
      const result=await api('/api/dev/status');
      if(epoch!==identityEpoch || !token)return;
      devLastPoll=Date.now();
      const integration=result.integration||{};
      $('dev-link-state').textContent='HTTP VERIFIED';
      const self=result.self_development||{};
      const historic=['historical_receipt','historical_summary'].includes(self.state);
      $('dev-controller').textContent=historic?`${self.controller||self.source||'Naroth'} · ${self.status||'saved result'}`:(self.state||'Unavailable').replaceAll('_',' ');
      $('dev-backend').textContent=self.engine_origin==='deterministic_mutation'?'Deterministic mutation':
        self.engine_origin==='external_ollama'?'External Ollama (not Seth.Native)':(self.backend||'Unknown');
      $('dev-target').textContent=self.target||'No reported target';
      $('dev-phase').textContent=self.active===true?`Confirmed ${self.phase||'activity'}`:
        self.activity==='stale_marker'?'Abandoned marker · historical':
        self.activity==='unverified_marker'?'Activity unverified · historic receipt':
        historic?`Historical · ${self.status||'summary'}`:(self.state||'Unavailable').replaceAll('_',' ');
      $('dev-observed').textContent=self.observed_at?new Date(self.observed_at*1000).toLocaleString():'Not available';
      $('dev-waypoint').textContent=self.waypoint_checkpoint?`Naroth #${self.waypoint_checkpoint}`:
        integration.waypoints==='configured'?'Configured on host':(integration.waypoints||'Not configured').replaceAll('_',' ');
      $('dev-review').hidden=result.capabilities?.development_review_request!==true;
      $('dev-scope').textContent=`Host: ${(integration.main||'unavailable').replaceAll('_',' ')} · `+
        `Controller: ${(integration.controller||'unconfigured').replaceAll('_',' ')} · `+
        'Only verified observations; no phone-triggered execution.';
      let pending=devPending();
      if(pending?.node_id && pending.node_id!==nodeId){
        safeRemove(DEV_PENDING_KEY);
        $('dev-feedback').textContent='Previous node identity changed. No request was replayed.';
        pending=null;
      }
      let active=pending ? result.tasks?.find(t=>t.request_id===pending.id && (!pending.node_id||t.node_id===pending.node_id))
                        : result.tasks?.find(t=>!t.node_id || t.node_id===nodeId);
      // If the response to an explicit request was lost, recover with the same
      // ID, never create a second task or replay arbitrary chat content.
      if(pending && !active && navigator.onLine) {
        const details={method:'POST',body:JSON.stringify({request_id:pending.id,kind:pending.kind})};
        const recovered=pending.node_id ? await nodeApi('/api/node/task',details) : await api('/api/dev/task',details);
        if(epoch!==identityEpoch || !token)return;
        active=recovered;
      }
      if(active){
        $('dev-task-state').textContent=active.state||'Unknown';
        $('dev-last').textContent=devStatusLine(active);
        if(active.result?.waypoint?.state==='recorded')$('dev-waypoint').textContent=`Checkpoint ${active.result.waypoint.checkpoint}`;
        if(['completed','failed','cancelled','expired','interrupted','awaiting_authorization'].includes(active.state))safeRemove(DEV_PENDING_KEY);
      } else {$('dev-task-state').textContent='None';$('dev-last').textContent='No verified development result received.';}
    } catch(err){
      if(epoch!==identityEpoch || !token)return;
      $('dev-link-state').textContent=navigator.onLine?'UNAVAILABLE':'OFFLINE';
      $('dev-feedback').textContent='Host observation unavailable. Pending requests retain their IDs for safe reconciliation.';
    } finally {devInFlight=false;}
  }
  async function requestDevelopment(kind) {
    if(!token){$('dev-feedback').textContent='Pair with Naroth before submitting a request.';return;}
    if(kind!=='request_development_review' && !nodeToken){
      $('dev-feedback').textContent='Enroll a scoped Parallax node above before requesting an observation.';return;
    }
    if(devPending()){$('dev-feedback').textContent='An earlier request is unresolved; checking the receipt first.';refreshDevelopment(true);return;}
    if(!globalThis.crypto?.getRandomValues){$('dev-feedback').textContent='Secure request IDs require HTTPS.';return;}
    const bytes=new Uint8Array(16);crypto.getRandomValues(bytes);
    const id=Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
    safeSet(DEV_PENDING_KEY,JSON.stringify({id,kind,at:Date.now(),
      ...(kind==='request_development_review'?{}:{node_id:nodeId})}));
    $('dev-task-state').textContent='Delivery unconfirmed';
    $('dev-feedback').textContent='Request stored locally. Contacting the host…';
    const epoch=identityEpoch;
    try {
      const opts={method:'POST',body:JSON.stringify({request_id:id,kind})};
      const response=kind==='request_development_review' ? await api('/api/dev/task',opts)
                                                        : await nodeApi('/api/node/task',opts);
      if(epoch!==identityEpoch || !token)return;
      $('dev-feedback').textContent=response.state==='queued'?'Host acknowledged the request.':'Host response: '+response.state;
    } catch {if(epoch===identityEpoch)$('dev-feedback').textContent='Delivery unconfirmed. Reconnection will retry this same request ID, not duplicate it.';}
    refreshDevelopment(true);
  }
  $('dev-inspect').addEventListener('click',()=>requestDevelopment('inspect_mobile_source'));
  $('dev-observe').addEventListener('click',()=>requestDevelopment('observe_self_development'));
  $('dev-review').addEventListener('click',()=>requestDevelopment('request_development_review'));
  $('dev-cancel').addEventListener('click',async()=>{
    const entry=devPending();if(!entry){$('dev-feedback').textContent='No pending request to cancel.';return;}
    try {
      if(entry.node_id && entry.node_id!==nodeId)throw new Error('node identity changed');
      const opts={method:'POST',body:JSON.stringify({request_id:entry.id})};
      const result=entry.node_id ? await nodeApi('/api/node/cancel',opts)
                                 : await api('/api/dev/cancel',opts);
      if(result.state==='cancelled'){safeRemove(DEV_PENDING_KEY);$('dev-feedback').textContent='Queued request cancelled.';}
      else $('dev-feedback').textContent=`Host reports ${result.state}; an active or finished request cannot be cancelled retroactively.`;
    } catch {$('dev-feedback').textContent='Cancellation unconfirmed. The host may still process the request.';}
    refreshDevelopment(true);
  });
  function tab(name) {
    if (!['home','chat','projects','diag','settings'].includes(name)) name='home';
    currentTab=name;safeSet(TAB_KEY,name);schedulePoll();
    if(name==='projects'){refreshNode(true);refreshDevelopment(true);}
    for(const t of ['home','chat','projects','diag','settings']) $('view-'+t).classList.toggle('active',t===name);
    document.querySelectorAll('[data-tab]').forEach(button=>button.classList.toggle('selected',button.dataset.tab===name));
  }
  function bubble(entry) {
    const stage = $('chat-stage');const empty=stage.querySelector('.chat-empty');if(empty) empty.remove();
    const node=document.createElement('div');node.className='bubble'+(entry.role==='user'?' mine':'');node.textContent=entry.content;
    if(entry.metadata){const meta=document.createElement('div');meta.className='meta';meta.textContent=entry.metadata;node.appendChild(meta);}
    stage.appendChild(node);stage.scrollTop=stage.scrollHeight;
  }
  function selectedMode() {return $('chat-mode').value;}
  function renderChat() {
    const mode=selectedMode();const stage=$('chat-stage');stage.replaceChildren();
    const entries=conversations[mode].entries;
    if (!entries.length) {
      const empty=document.createElement('div');empty.className='chat-empty';
      const icon=document.createElement('div');icon.className='chat-star';icon.textContent='✳';
      const title=document.createElement('b');title.textContent='The channel is quiet.';
      const p=document.createElement('p');p.textContent='Conversations are stored separately for each engine on this device.';
      empty.append(icon,title,p);stage.appendChild(empty);
    } else entries.forEach(bubble);
    $('chat-input').value=conversations[mode].draft;
    $('chat-note').textContent=`${friendlyMode(mode)} · ${entries.length} saved messages · no automatic command execution`;
  }
  function contextFor(mode) {
    if (mode === 'native') return []; // The native adapter has no multi-turn context.
    const entries = conversations[mode].entries;
    const pairs = [];
    for (let i=0; i<entries.length-1; i++) {
      if (entries[i].role === 'user' && entries[i].eligible &&
          entries[i+1].role === 'assistant' && entries[i+1].eligible) {
        pairs.push([entries[i],entries[i+1]]); i++;
      }
    }
    const selected=[];let total=0;
    for (let i=pairs.length-1; i>=0; i--) {
      const pair=pairs[i],bytes=pair.reduce((n,e)=>n+new TextEncoder().encode(e.content).length,0);
      if (bytes>MAX_CONTEXT_BYTES || total+bytes>MAX_CONTEXT_BYTES || selected.length>=10) break;
      selected.unshift(...pair.map(e=>({role:e.role,content:e.content})));total+=bytes;
    }
    return selected;
  }
  async function sendMessage(event) {
    event.preventDefault();if(sending) return;
    const mode=selectedMode(),input=$('chat-input'),message=input.value.trim();
    if (!message) return;
    if (!token){tab('settings');$('pair-feedback').textContent='Pair the phone before sending messages.';return;}
    if (!ready){$('chat-note').textContent='Naroth is offline. Your draft is preserved; nothing was sent.';return;}
    const history=contextFor(mode);
    const identity=identityEpoch, conversation=conversationEpoch;
    sending=true;$('chat-send').disabled=true;$('chat-mode').disabled=true;
    const me={role:'user',content:message,time:Date.now(),metadata:'You',eligible:false};
    conversations[mode].entries.push(me);conversations[mode].draft='';input.value='';saveConversations();bubble(me);
    try {
      const response=await api('/api/chat',{method:'POST',body:JSON.stringify({message,mode,history})});
      if (identity!==identityEpoch || conversation!==conversationEpoch) return;
      const answer=String(response.answer || 'No reply');
      const eligible=mode !== 'native' && response.status === 'ok';
      me.eligible=eligible;
      const reply={role:'assistant',content:answer,time:Date.now(),eligible,metadata:`${response.engine || 'unknown'} · ${response.model || response.status || 'unknown'} · ${response.status || 'result'}`};
      conversations[mode].entries.push(reply);bubble(reply);saveConversations();
      $('chat-note').textContent=`Last reply: ${friendlyMode(mode)}. Messages never execute automatically.`;
    } catch (err) {
      if (identity!==identityEpoch || conversation!==conversationEpoch) return;
      const error={role:'error',content:'Delivery failed: '+err.message,time:Date.now(),metadata:'Not delivered'};
      conversations[mode].entries.push(error);bubble(error);saveConversations();
      $('chat-note').textContent='The message was not confirmed as delivered. Review before retrying.';
    } finally {sending=false;$('chat-send').disabled=false;$('chat-mode').disabled=false;
      if(pendingReload){pendingReload=false;location.reload();}
    }
  }
  function exportChat() {
    const mode=selectedMode();
    const data=JSON.stringify({format:'seth-ios-conversation-v1',mode,exported_at:new Date().toISOString(),entries:conversations[mode].entries},null,2);
    const url=URL.createObjectURL(new Blob([data],{type:'application/json'}));
    const link=document.createElement('a');link.href=url;link.download=`seth-ios-${mode}-chat.json`;document.body.appendChild(link);link.click();link.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  function clearChat() {
    const mode=selectedMode();if(!window.confirm(`Erase the ${friendlyMode(mode)} conversation and draft from this device?`))return;
    conversationEpoch++;conversations[mode]=emptySession();saveConversations();renderChat();
  }
  document.querySelectorAll('[data-tab]').forEach(el=>el.addEventListener('click',()=>tab(el.dataset.tab)));
  $('chat-form').addEventListener('submit',sendMessage);
  $('chat-mode').addEventListener('change',()=>{safeSet(MODE_KEY,selectedMode());renderChat();});
  $('chat-input').addEventListener('input',()=>{conversations[selectedMode()].draft=$('chat-input').value;saveConversations();});
  $('export-chat').addEventListener('click',exportChat);$('clear-chat').addEventListener('click',clearChat);
  $('pair-form').addEventListener('submit',async event=>{
    event.preventDefault();const candidate=$('pair-token').value.trim();if(!candidate)return;
    const prior=token;const epoch=++identityEpoch;
    sharingEpoch++;hostPhoneReady=false;token=candidate;
    connection('', 'Pairing');clearPrivateView();
    try {
      await api('/api/version');
      // Requests can finish after an unpair or a second pairing attempt.
      if (epoch!==identityEpoch || token!==candidate) return;
      safeSet(TOKEN_KEY,candidate);$('pair-token').value='';$('pair-feedback').textContent='Paired. This device can reach the private Seth bridge.';
      poll();tab('home');clientEvent('online');
    } catch(err) {
      if (epoch!==identityEpoch || token!==candidate) return;
      token=prior;
      connection(prior?'offline':'',prior?'Previous connection restored':'Unpaired');
      $('pair-feedback').textContent='Pairing failed: '+err.message;
    }
  });
  async function revokeNodeOnHost(ownerToken, subjectId) {
    if(!subjectId)return true;
    if(!ownerToken)return false;
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),7000);
    try {
      const response=await fetch('/api/node/revoke',{
        method:'POST',
        headers:{Authorization:'Bearer '+ownerToken,'Content-Type':'application/json'},
        body:JSON.stringify({node_id:subjectId}),
        cache:'no-store',credentials:'same-origin',signal:controller.signal
      });
      const result=await response.json();
      return response.ok && typeof result.revoked==='boolean';
    } catch {return false;}
    finally {clearTimeout(timeout);}
  }
  $('unpair').addEventListener('click',()=>{
    if(!window.confirm('Forget pairing AND erase saved conversations on this device?'))return;
    const priorToken=token, priorNodeId=nodeId;
    identityEpoch++;sharingEpoch++;hostPhoneReady=false;
    const unpairEpoch=identityEpoch;
    const revoke=revokeHostConsent(priorToken);
    const revokeNode=revokeNodeOnHost(priorToken,priorNodeId);
    safeRemove(TOKEN_KEY);safeRemove(HISTORY_KEY);safeRemove(PHONE_DIAG_KEY);
    safeRemove(DEV_PENDING_KEY);safeRemove(NODE_TOKEN_KEY);safeRemove(NODE_ID_KEY);
    token='';nodeToken='';nodeId='';ready=false;
    phoneConsent=false;$('phone-optin').checked=false;renderPhoneHost(null);
    conversations=Object.fromEntries(MODES.map(m=>[m,emptySession()]));renderChat();
    connection('','Unpaired');clearPrivateView();
    $('pair-feedback').textContent='Local token and chats erased. Checking host sharing revocation…';
    Promise.all([revoke,revokeNode]).then(([sharingOk,nodeOk])=>{
      if(identityEpoch!==unpairEpoch||token)return;
      $('pair-feedback').textContent=(sharingOk && nodeOk)
        ? 'Local data erased; host phone sharing and node revocation confirmed.'
        : 'Local credentials erased. Host revocation was NOT confirmed for one or more permissions; owner review may be needed.';
    });
  });
  async function checkUpdates(){
    if(!registration){$('update-feedback').textContent='Service workers require HTTPS or localhost.';return;}
    try{await registration.update();$('update-feedback').textContent='Update checked. New interface files activate automatically when the host serves them.';}
    catch{$('update-feedback').textContent='Update check failed. It will retry later.';}
  }
  $('phone-optin').checked=phoneConsent;
  $('phone-optin').addEventListener('change',()=>{
    phoneConsent=$('phone-optin').checked;
    sharingEpoch++;hostPhoneReady=false;
    safeSet(PHONE_DIAG_KEY,phoneConsent?'yes':'no');
    if(phoneConsent){$('phone-feedback').textContent='Enabled. Samples send every 5s only while visible and paired.';phoneSend(true);}
    else{
      const revokedFor=sharingEpoch;
      const revoke=revokeHostConsent(token);
      $('phone-feedback').textContent='Stopped local sending. Confirming host revocation…';
      renderPhoneHost(null);
      revoke.then(ok=>{if(revokedFor===sharingEpoch && !phoneConsent)
        $('phone-feedback').textContent=ok
          ? 'Local sending stopped and host sharing disabled. Previous samples can be erased.'
          : 'Local sending stopped; host revocation NOT confirmed. Retry when connected.';});
    }
  });
  $('motion-test').addEventListener('click',motionTest);
  $('clear-phone').addEventListener('click',async()=>{
    if(!window.confirm('Erase all collected phone diagnostics from Naroth and stop sharing?'))return;
    phoneConsent=false;$('phone-optin').checked=false;safeSet(PHONE_DIAG_KEY,'no');
    sharingEpoch++;hostPhoneReady=false;
    if(!token){$('phone-feedback').textContent='Pair with Naroth to erase host records.';return;}
    try{await api('/api/phone-clear',{method:'POST',body:JSON.stringify({confirm:true})});$('phone-feedback').textContent='Phone telemetry erased from Naroth.';renderPhoneHost(null);}
    catch{$('phone-feedback').textContent='Unable to confirm erasure on Naroth.';}
  });
  $('check-updates').addEventListener('click',checkUpdates);
  $('run-self-audit').addEventListener('click',async()=>{
    const label=$('self-audit-status'), details=$('self-audit-details');
    if(!token){label.textContent='UNPAIRED';details.textContent='Pair with Naroth to inspect the release.';return;}
    const epoch=identityEpoch;
    label.textContent='CHECKING';details.textContent='Verifying release files and inspecting source structure…';
    try {
      const result=await api('/api/self-audit');
      if(epoch!==identityEpoch || !token)return;
      label.textContent=result.integrity==='verified'?'VERIFIED':'FAILED';
      const modules=(result.files||[]).filter(f=>f.file.endsWith('.py'));
      details.textContent=`Release ${result.version} · checkpoint ${result.sequence}\n`+
        `${result.files?.length||0} allowlisted files · ${result.total_bytes||0} bytes\n`+
        `${modules.length} Python modules · ${modules.reduce((n,m)=>n+(m.top_level_functions?.length||0),0)} top-level functions\n`+
        `Runtime collector: ${result.runtime?.collector||'unknown'}\n`+
        `Release integrity: ${result.runtime?.release_integrity||'unknown'}\n`+
        'Source inventory only. Candidate changes require independent tests and owner-approved activation.';
    } catch(e){if(epoch!==identityEpoch||!token)return;label.textContent='UNAVAILABLE';details.textContent='Source inspection failed or the host is offline.';}
  });
  if('serviceWorker' in navigator){
    navigator.serviceWorker.addEventListener('controllerchange',()=>{
      if(!navigator.serviceWorker.controller || sessionStorage.getItem('seth-reloading'))return;
      sessionStorage.setItem('seth-reloading','1');clientEvent('update-applied');if(sending){pendingReload=true;return;}location.reload();
    });
    navigator.serviceWorker.register('/sw.js',{updateViaCache:'none'}).then(reg=>{
      registration=reg;$('update-mode').textContent='ENABLED';
      $('update-feedback').textContent='Interface checks run while open and on reopen. Host deployment remains separate.';
      sessionStorage.removeItem('seth-reloading');reg.update().catch(()=>{});
      reg.addEventListener('updatefound',()=>{ $('update-feedback').textContent='New app shell detected. Applying when safe.';clientEvent('update-ready'); });
      setInterval(()=>{if(document.visibilityState==='visible' && navigator.onLine)reg.update().catch(()=>{});},60000);
    }).catch(()=>$('update-mode').textContent='UNAVAILABLE');
  } else $('update-mode').textContent='UNSUPPORTED';
  const lastMode=safeGet(MODE_KEY);if(MODES.includes(lastMode))$('chat-mode').value=lastMode;
  renderChat();tab(safeGet(TAB_KEY)||'home');
  if(token){connection('offline','Connecting');poll();}else connection('','Unpaired');
  // Fast foreground refresh; iOS suspends execution when this web app is backgrounded.
  schedulePoll();
  setInterval(()=>{if(document.visibilityState==='visible'){sampleFrameRate();phoneSend();}},5000);
  sampleFrameRate();phoneMeasure().then(data=>{lastPhone=data;renderPhoneLocal(data);}).catch(()=>{});
  $('telemetry-hours').addEventListener('change',()=>{selectedHours=Number($('telemetry-hours').value)||1;poll();});
  // localStorage is shared between tabs of the same app origin. An older tab
  // must not keep talking or re-enabling collection after another tab unpairs.
  window.addEventListener('storage',event=>{
    if(event.key===DEV_PENDING_KEY && currentTab==='projects')refreshDevelopment(true);
    if(event.key===NODE_TOKEN_KEY||event.key===NODE_ID_KEY){
      identityEpoch++;
      nodeToken=safeGet(NODE_TOKEN_KEY)||'';
      nodeId=safeGet(NODE_ID_KEY)||'';
      if(currentTab==='projects')refreshNode(true);
    }
    if(event.key===TOKEN_KEY){
      identityEpoch++;sharingEpoch++;hostPhoneReady=false;
      token=event.newValue||'';
      if(!token){
        safeRemove(NODE_TOKEN_KEY);safeRemove(NODE_ID_KEY);
        nodeToken='';nodeId='';resetNodePanel();
        safeRemove(DEV_PENDING_KEY);phoneConsent=false;$('phone-optin').checked=false;
        conversationEpoch++;
        conversations=Object.fromEntries(MODES.map(mode=>[mode,emptySession()]));
        renderChat();renderPhoneHost(null);clearPrivateView();
        connection('','Unpaired in another tab');
        $('pair-feedback').textContent='Pairing was removed from another tab.';
      }else{connection('offline','Pairing changed in another tab');poll();}
    }
    if(event.key===PHONE_DIAG_KEY){
      sharingEpoch++;hostPhoneReady=false;
      phoneConsent=event.newValue==='yes';
      $('phone-optin').checked=phoneConsent;
      if(!phoneConsent){renderPhoneHost(null);$('phone-feedback').textContent='Sharing disabled in another tab.';}
    }
    if(event.key===HISTORY_KEY){
      conversationEpoch++;
      conversations=readConversations();renderChat();
    }
  });
  window.addEventListener('online',()=>{poll();schedulePoll();clientEvent('online');refreshDevelopment(true);});
  window.addEventListener('offline',()=>{schedulePoll();clientEvent('offline');});
  window.addEventListener('error',()=>{phoneErrors++;clientEvent('app-error');});
  window.addEventListener('unhandledrejection',()=>{phoneErrors++;clientEvent('app-error');});
  document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible'){poll();schedulePoll();sampleFrameRate();phoneSend(true);clientEvent('visible');if(registration)registration.update().catch(()=>{});}});
})();
