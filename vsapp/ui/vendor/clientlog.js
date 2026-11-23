// Errors on a guest's phone, where nobody can open a console: sent to the Pi's show log (a few per page, "client" lines), and with
// ?debug=1 in the address also printed in a box at the bottom of the page. Loaded first by every guest page (chooser, film, watch, send).
(function () {
  var dbg = /(?:^|[?&])debug=1(?:&|$)/.test(location.search);
  var page = location.pathname.replace(/^\/+/, "").replace(/\.html$/, "") || "video";
  var sent = 0, box = null, early = [];
  function show(line) {
    if (!dbg) return;
    if (!document.body) { early.push(line); return; }
    if (!box) {
      box = document.createElement("pre");
      box.id = "vsdebug";
      box.style.cssText = "position:fixed;left:0;right:0;bottom:0;max-height:38vh;overflow:auto;margin:0;padding:6px 8px;" +
        "background:rgba(0,0,0,.88);color:#ffc2c2;font:12px ui-monospace,Menlo,monospace;z-index:2147483647;white-space:pre-wrap;word-break:break-all";
      document.body.appendChild(box);
      while (early.length) box.textContent += early.shift() + "\n";
    }
    box.textContent += line + "\n";
    box.scrollTop = box.scrollHeight;
  }
  var realFetch = window.fetch ? window.fetch.bind(window) : null;
  function report(kind, msg) {
    msg = String(msg == null ? "" : msg).slice(0, 500);
    show(new Date().toTimeString().slice(0, 8) + " " + kind + ": " + msg);
    if (sent >= 20 || !realFetch) return;
    sent++;
    try {
      realFetch("/api/client_log", {method: "POST", keepalive: true, headers: {"Content-Type": "application/json"},
        body: JSON.stringify({page: page, kind: kind, msg: msg, ua: navigator.userAgent.slice(0, 200)})}).catch(function () {});
    } catch (e) {}
  }
  window.vsLog = report;        // a page can note something itself: vsLog("camera", err.name)
  window.addEventListener("error", function (e) {
    var t = e.target;
    if (t && t !== window && (t.src || t.href)) return report("load", "couldn't load " + String(t.src || t.href).split("?")[0]);
    report("error", (e.message || "error") + (e.filename ? " @" + e.filename.split("?")[0].split("/").pop() + ":" + e.lineno : ""));
  }, true);
  window.addEventListener("unhandledrejection", function (e) {
    var r = e.reason;
    report("promise", r && (r.name ? r.name + ": " : "") + (r && r.message || r));
  });
  if (realFetch) window.fetch = function (u, o) {
    var url = String(typeof u === "string" ? u : (u && u.url) || "").split("?")[0];
    return realFetch(u, o).then(function (r) {
      if (!r.ok && r.status !== 304) report("fetch", r.status + " " + url);
      return r;
    }, function (err) {
      report("fetch", "failed " + url + ": " + (err && err.message || err));
      throw err;
    });
  };
  if (dbg) {
    show("debug on · " + page + " · " + navigator.userAgent);
    show("secure: " + window.isSecureContext + " · camera api: " + !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia) +
         " · screen: " + screen.width + "x" + screen.height);
    document.addEventListener("DOMContentLoaded", function () { if (early.length) show(early.pop()); });   // the lines from before the page had a body
  }
})();
