// The program player shared by the control room (index.html) and /watch (watch.html), so the two can't drift apart.
// WebRTC first (WHEP from MediaMTX on :8889, ~0.3-0.5 s behind); HLS (/program/index.m3u8, 2-3 s) when there is no
// MediaMTX or WebRTC fails 3 times in a row (WebRTC is tried again 30 s later). Keeps trying forever: a page left open
// before the show starts picks the program up by itself, and a stalled picture (6 s without moving) starts over.
//   const p = ProgramPlayer(videoEl, {webrtc: () => bool | Promise<bool>, status: text => {}});  p.start(); p.stop();
// status(text) says what to show over the picture ("waiting for the show…", "connecting…"); status(null) = it's playing.
(function () {
  const HLS_SRC = "/program/index.m3u8";

  window.ProgramPlayer = function (v, opts) {
    const status = opts.status || (() => {});
    let hls = null, pc = null, retry = null, wanted = false, fails = 0, gen = 0;
    const self = {mode: null, delay: null};
    // Sound is on at full volume by default (the device's volume is the control). Browsers refuse unmuted autoplay until the page
    // has been touched (iPhone/iPad always), so a refused play() falls back to muted, says so (sound().blocked, for a "Tap for
    // sound" button), and the first tap, click or key anywhere un-mutes it. The viewer's own Mute (setMuted) is never undone by that.
    let userMuted = false, blocked = false;
    const tell = () => { if (opts.sound) opts.sound(self.sound()); };
    self.sound = () => ({muted: userMuted, blocked});
    function playLoud() {
      v.muted = userMuted; if (!userMuted) v.volume = 1;
      const pr = v.play();
      if (pr && pr.then) pr.then(() => { if (!v.muted) { blocked = false; tell(); } }, () => { v.muted = true; blocked = !userMuted; tell(); v.play().catch(() => {}); });
      tell();
    }
    function unmuteOnTouch() { if (v.muted && !userMuted) playLoud(); }
    self.setMuted = on => { userMuted = !!on; if (userMuted) { v.muted = true; blocked = false; tell(); } else playLoud(); };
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
      p.addTransceiver("audio", {direction: "recvonly"});      // the show's sound (MediaMTX sends Opus); without this line WebRTC was silent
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
      self.mode = "webrtc";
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
      if (rtc && window.RTCPeerConnection && fails < 3) {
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
      if (fails >= 3) setTimeout(() => { fails = 0; }, 30000);      // try WebRTC again on the next restart after 30 s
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
      if (v.currentTime === last) { if (++still >= 6) { still = 0; start(); } } else { still = 0; last = v.currentTime; }
    }, 1000);

    // How much picture the PLAYER itself holds back, in seconds (null = unknown). It cannot see the camera, the Pi's ffmpeg or MediaMTX,
    // so it is NOT how far behind live the picture is (2026-11-24: it said 0.6 s while the rig was 4 s late).
    setInterval(async () => {
      try {
        if (self.mode === "hls" && hls && hls.latency != null) self.delay = hls.latency;
        else if (self.mode === "hls" && v.buffered.length) self.delay = Math.max(0, v.buffered.end(v.buffered.length - 1) - v.currentTime);
        else if (self.mode === "webrtc" && pc) {
          const st = await pc.getStats();
          st.forEach(r => { if (r.type === "inbound-rtp" && r.kind === "video" && r.jitterBufferEmittedCount) self.delay = r.jitterBufferDelay / r.jitterBufferEmittedCount; });
        } else self.delay = null;
      } catch (e) { self.delay = null; }
      if (opts.readout) opts.readout((self.mode || "-").toUpperCase() + (self.delay != null ? " · player buffer " + self.delay.toFixed(1) + " s" : ""));
    }, 2000);

    self.start = () => { wanted = true; return start(); };
    self.stop = () => { wanted = false; gen++; clearTimeout(retry); teardown(); v.removeAttribute("src"); v.load(); };
    return self;
  };
})();
