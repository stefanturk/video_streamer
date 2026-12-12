// The program player shared by the control room (index.html) and /watch (watch.html), so the two can't drift apart.
// WebRTC first (WHEP from MediaMTX on :8889, ~0.3-0.5 s behind); HLS (/program/index.m3u8, 2-3 s) when there is no
// MediaMTX or WebRTC fails 3 times in a row, which includes connecting without ever showing a picture (WebRTC is tried again 30 s later). Keeps trying forever: a page left open
// before the show starts picks the program up by itself, and a stalled picture (6 s without moving) starts over.
//   const p = ProgramPlayer(videoEl, {webrtc: () => bool | Promise<bool>, status: text => {}});  p.start(); p.stop();
// status(text) says what to show over the picture ("waiting for the show…", "connecting…"); status(null) = it's playing.
(function () {
  const HLS_SRC = "/program/index.m3u8";
  const NTP_UNIX_MS = 2208988800000;          // NTP counts from 1900, Date from 1970

  // The viewer's own numbers for the Pi's health history (2026-11-24). buffer_s is what the player holds RIGHT NOW: the change in
  // jitterBufferDelay over the last few seconds, not its average since the start (that average said 0.6 s while the rig was 4 s late).
  // lag_s is how far behind the Pi's clock the picture being shown is: WebRTC from estimatedPlayoutTimestamp (MediaMTX's sender
  // reports say when it got each frame), HLS from the segment's program date. offMs = Pi clock minus this device's clock.
  function webrtcNumbers(prev, r, nowMs, offMs) {
    const n = r.jitterBufferEmittedCount || 0, d = r.jitterBufferDelay || 0;
    const buffer_s = prev && n > prev.n ? (d - prev.d) / (n - prev.n) : null;
    let lag_s = null;
    if (r.estimatedPlayoutTimestamp) { const x = (nowMs + offMs - (r.estimatedPlayoutTimestamp - NTP_UNIX_MS)) / 1000; if (x > -1 && x < 120) lag_s = Math.max(0, x); }
    return {buffer_s, lag_s, fps: r.framesPerSecond != null ? r.framesPerSecond : null, dropped: r.framesDropped != null ? r.framesDropped : null,
            freezes: r.freezeCount != null ? r.freezeCount : null, next: {n, d}};
  }
  function hlsLag(playingDate, nowMs, offMs) {
    if (!playingDate || isNaN(+playingDate)) return null;
    const x = (nowMs + offMs - (+playingDate)) / 1000;
    return x > -1 && x < 600 ? Math.max(0, x) : null;
  }
  // A player that holds more than a second of picture (a Wi-Fi hiccup makes Safari grow its jitter buffer and it never shrinks again) is
  // asked to start over: a fresh connection begins near 0. `recent` = the last buffer readings (s, one per 2 s), `ageMs` = how long
  // this connection has run. Three big readings in a row (6 s) and a connection at least 30 s old, so it never drops more often than that.
  const RESYNC_BUFFER_S = 1.0, RESYNC_SAMPLES = 3, RESYNC_MIN_AGE_MS = 30000;
  function needsResync(recent, ageMs) {
    if (ageMs < RESYNC_MIN_AGE_MS || recent.length < RESYNC_SAMPLES) return false;
    return recent.slice(-RESYNC_SAMPLES).every(x => x != null && x > RESYNC_BUFFER_S);
  }
  window.ProgramPlayerMath = {webrtcNumbers, hlsLag, needsResync};

  window.ProgramPlayer = function (v, opts) {
    const status = opts.status || (() => {});
    let hls = null, pc = null, retry = null, wanted = false, fails = 0, noPicture = 0, gen = 0;
    const self = {mode: null, delay: null, lag: null};
    let startedAt = 0, recent = [];           // when this WebRTC connection began, and its last buffer readings
    // Sound is OFF by default (2026-12-11): the viewer's button turns it on at full volume (the device's volume is the control). Browsers refuse unmuted autoplay until the page
    // has been touched (iPhone/iPad always), so a refused play() falls back to muted, says so (sound().blocked, for a "Tap for
    // sound" button), and the first tap, click or key anywhere un-mutes it. The viewer's own Mute (setMuted) is never undone by that.
    // opts.silent (the control panel, 2026-11-25 the owner: it must never have sound): always muted, no sound asked for at all.
    const silent = !!opts.silent;
    let userMuted = silent || opts.soundOn !== true, blocked = false;      // 2026-12-11 (the owner): sound is OFF until the viewer taps the button
    const tell = () => { if (opts.sound) opts.sound(self.sound()); };
    self.sound = () => ({muted: userMuted, blocked});
    function playLoud() {
      if (silent) { v.muted = true; v.play().catch(() => {}); return; }
      v.muted = userMuted; if (!userMuted) v.volume = 1;
      const pr = v.play();
      if (pr && pr.then) pr.then(() => { if (!v.muted) { blocked = false; tell(); } }, () => { v.muted = true; blocked = !userMuted; tell(); v.play().catch(() => {}); });
      tell();
    }
    function unmuteOnTouch() { if (v.muted && !userMuted) playLoud(); }
    self.setMuted = on => { userMuted = silent || !!on; if (userMuted) { v.muted = true; blocked = false; tell(); } else playLoud(); };
    ["pointerdown", "keydown", "touchend"].forEach(ev => document.addEventListener(ev, unmuteOnTouch, {passive: true}));

    function teardown() {
      if (hls) { hls.destroy(); hls = null; }
      if (pc) { const p = pc; pc = null; try { p.close(); } catch (e) {} }
      v.srcObject = null; self.mode = null;
    }
    function again(ms) { clearTimeout(retry); retry = setTimeout(start, ms); }

    async function whep(my) {
      const p = new RTCPeerConnection(); pc = p;
      p.addTransceiver("video", {direction: "recvonly"});
      if (!silent) p.addTransceiver("audio", {direction: "recvonly"});      // the show's sound (MediaMTX sends Opus); without this line WebRTC was silent
      try { p.getReceivers().forEach(r => { if ("jitterBufferTarget" in r) r.jitterBufferTarget = 100; }); } catch (e) {}      // ask for a short buffer where the browser lets us (ms)
      p.ontrack = e => { if (!v.srcObject) v.srcObject = e.streams[0] || new MediaStream([e.track]); playLoud(); };
      p.onconnectionstatechange = () => {
        if (pc !== p) return;
        if (["failed", "disconnected", "closed"].includes(p.connectionState)) { fails++; status("reconnecting…"); again(1500); }
        if (p.connectionState === "connected") fails = 0;
      };
      await p.setLocalDescription(await p.createOffer());
      // gather every candidate before the POST, so there are no PATCH requests (MediaMTX on a LAN: well under 800 ms)
      await new Promise(ok => { if (p.iceGatheringState === "complete") return ok(); p.onicegatheringstatechange = () => p.iceGatheringState === "complete" && ok(); setTimeout(ok, 800); });
      const r = await fetch(`http://${location.hostname}:8889/program/whep`, {method: "POST", headers: {"Content-Type": "application/sdp"}, body: p.localDescription.sdp});
      if (!r.ok) { const e = new Error("whep " + r.status); e.status = r.status; throw e; }
      const sdp = await r.text();
      if (my !== gen) return;
      await p.setRemoteDescription({type: "answer", sdp});
      self.mode = "webrtc"; startedAt = Date.now(); recent = [];
    }

    async function hlsReady() {
      try { const r = await fetch(HLS_SRC, {cache: "no-store"}); return r.ok && (await r.text()).includes(".ts"); } catch (e) { return false; }
    }

    async function start() {
      clearTimeout(retry);
      const my = ++gen;
      teardown();
      if (!wanted) return;
      let rtc = false;
      try { rtc = !!(await opts.webrtc()); } catch (e) {}
      if (my !== gen) return;
      if (rtc && window.RTCPeerConnection && fails < 3 && noPicture < 3) {
        status("connecting…");
        try { await whep(my); return; }
        catch (e) {
          if (my !== gen) return;
          teardown();
          if (e.status !== 404) fails++;          // 404: MediaMTX is up but the show isn't on yet; not WebRTC's fault
        }
      }
      if (!(await hlsReady())) { if (my === gen) { status("waiting for the show…"); again(2000); } return; }
      if (my !== gen) return;
      if (fails >= 3 || noPicture >= 3) setTimeout(() => { fails = 0; noPicture = 0; }, 30000);      // try WebRTC again on the next restart after 30 s
      status("connecting…");
      if (window.Hls && Hls.isSupported()) {
        hls = new Hls({liveSyncDurationCount: 2, liveMaxLatencyDurationCount: 5, maxLiveSyncPlaybackRate: 1.15,
                       backBufferLength: 10, lowLatencyMode: false, manifestLoadingMaxRetry: 2});
        hls.on(Hls.Events.ERROR, (e, d) => { if (d.fatal) { status("reconnecting…"); again(1500); } });
        hls.loadSource(HLS_SRC); hls.attachMedia(v);
      } else { v.src = HLS_SRC; }
      self.mode = "hls";
      playLoud();
    }

    v.addEventListener("playing", () => status(null));
    v.addEventListener("waiting", () => { if (wanted) status("buffering…"); });
    let last = 0, still = 0;
    setInterval(() => {
      if (!wanted || !self.mode) { still = 0; return; }   // nothing loaded yet: start() is already retrying
      if (v.paused && !v.ended && (v.srcObject || v.src)) v.play().catch(() => {});
      if (v.currentTime === last) { if (++still >= 6) { still = 0; if (self.mode === "webrtc") noPicture++; start(); } }      // WebRTC connected, no picture: a failure
      else { still = 0; last = v.currentTime; if (self.mode === "webrtc") noPicture = 0; }
    }, 1000);

    // self.delay: how much picture the PLAYER holds back right now (s, null = unknown). self.lag: how far behind the Pi's clock the
    // picture on screen is (s), which includes MediaMTX and the network but not the camera or the Pi's own stages. Both go to the
    // Pi's health history every 4 s (/api/viewer_stats; the answer carries the Pi's clock, so this device's clock may be wrong).
    const vid = "v" + Math.random().toString(36).slice(2, 10);
    let prevJb = null, offMs = 0, nums = {}, tick = 0;
    setInterval(async () => {
      nums = {};
      try {
        if (self.mode === "hls" && hls) {
          self.delay = hls.latency != null ? hls.latency : (v.buffered.length ? Math.max(0, v.buffered.end(v.buffered.length - 1) - v.currentTime) : null);
          self.lag = hlsLag(hls.playingDate, Date.now(), offMs);
        } else if (self.mode === "webrtc" && pc) {
          const st = await pc.getStats();
          st.forEach(r => { if (r.type === "inbound-rtp" && r.kind === "video") { nums = webrtcNumbers(prevJb, r, Date.now(), offMs); prevJb = nums.next; } });
          self.delay = nums.buffer_s != null ? nums.buffer_s : null; self.lag = nums.lag_s != null ? nums.lag_s : null;
        } else { self.delay = null; self.lag = null; prevJb = null; }
      } catch (e) { self.delay = null; self.lag = null; }
      if (self.mode === "webrtc") {              // a buffer that has grown and stays grown: start over (see needsResync)
        recent.push(self.delay); if (recent.length > 6) recent.shift();
        if (needsResync(recent, Date.now() - startedAt)) { recent = []; status("catching up…"); start(); }
      }
      if (opts.readout) opts.readout((self.mode || "-").toUpperCase() + (self.lag != null ? " · " + self.lag.toFixed(1) + " s behind the Pi" : "")
                                     + (self.delay != null ? " · player buffer " + self.delay.toFixed(1) + " s" : ""));
      if (self.mode && ++tick % 2 === 0) {
        const t0 = Date.now();
        fetch("/api/viewer_stats", {method: "POST", headers: {"Content-Type": "application/json"}, cache: "no-store",
          body: JSON.stringify({id: vid, page: opts.page || location.pathname, mode: self.mode, lag_s: self.lag, buffer_s: self.delay,
                                fps: nums.fps, dropped: nums.dropped, freezes: nums.freezes})})
          .then(r => r.json()).then(j => { if (j && j.t) offMs = j.t * 1000 - (t0 + Date.now()) / 2; }).catch(() => {});
      }
    }, 2000);

    self.start = () => { wanted = true; return start(); };
    self.stop = () => { wanted = false; gen++; clearTimeout(retry); teardown(); v.removeAttribute("src"); v.load(); };
    return self;
  };
})();
