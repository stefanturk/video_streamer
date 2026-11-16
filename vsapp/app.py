"""The host.local hub: settings (angles, output, band), the phone registry, the engine, and the 1 Hz brain loop that turns audio
into 'show the logo' / 'show the loud angle'. HTTP lives in server.py; this file has no I/O besides settings.json."""
import json
import os
import threading
import time
from typing import Callable, Dict, List, Optional

from . import assets as assets_mod
from .brain import SilenceDetector, SmartPicker
from .engine import OUTPUTS
from .registry import Registry

CONTROLS = ("auto", "manual", "hold", "smart")
PHONE_MODES = ("record_stream", "record", "idle")
COMMANDS = ("rec_start", "rec_stop", "zoom", "snapshot", "set_snapshot_every", "level")
LOGO = "logo"          # engine source name of the current band's logo clip

DEFAULTS = {"show": False, "output": "neither", "control": "auto", "band": None, "hold_s": 6.0, "silence_s": 4.0, "snapshot_every": 60,
            "angles": {}}


class App:
    def __init__(self, settings_path: str, engine, registry: Registry, audio, assets_dir: str = "assets",
                 now: Callable[[], float] = time.time, srt_base: int = 9000):
        self.path, self.engine, self.registry, self.audio = settings_path, engine, registry, audio
        self.assets_dir, self.now, self.srt_base = assets_dir, now, srt_base
        self.lock = threading.RLock()
        self.s = self._load()
        self.assets: Dict = {}
        self.silence = SilenceDetector(self.s["silence_s"])
        self.picker: Optional[SmartPicker] = None
        self._smart_pick: Optional[str] = None
        self._last_audio = ([], None)
        self._last_start: Dict[str, float] = {}
        self.reload_assets()
        for aid, a in self.s["angles"].items():
            if a.get("enabled", True):
                self.engine.define(aid, "phone", port=a["port"])
        self.engine.set_control(self._engine_mode())
        self.engine.set_output(self.s["output"])
        self._rebuild_picker()

    # --- persistence ------------------------------------------------------------------------
    def _load(self) -> dict:
        s = json.loads(json.dumps(DEFAULTS))
        try:
            with open(self.path) as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                s.update({k: v for k, v in loaded.items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass
        return s

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.s, fh, indent=1)
        os.replace(tmp, self.path)

    # --- angles / phones --------------------------------------------------------------------
    def _ensure_angle(self, aid: str, model: Optional[str] = None) -> dict:
        a = self.s["angles"].get(aid)
        if a is None:
            used = {x["port"] for x in self.s["angles"].values()}
            port = self.srt_base
            while port in used:
                port += 1
            a = {"name": model or aid, "port": port, "phone_mode": "record_stream", "audio_channels": [], "enabled": True,
                 "order": len(self.s["angles"])}
            self.s["angles"][aid] = a
            self.engine.define(aid, "phone", port=port)
            self._save()
        return a

    def report(self, r: dict, server_ip: str) -> dict:
        """A phone's status POST. Returns the reply (stream target, wanted stream state, snapshot interval, queued commands)."""
        with self.lock:
            aid = str(r["id"])
            a = self._ensure_angle(aid, r.get("model"))
            cmds = self.registry.report(r)
            if self.s["show"] and a.get("enabled", True) and a["phone_mode"] != "idle" and r.get("recording") is False \
                    and self.now() - self._last_start.get(aid, -1e9) >= 10:
                self._last_start[aid] = self.now()          # show is on and this phone is not recording: start it (also late joiners)
                cmds = cmds + [{"cmd": "rec_start"}]
            want = self._want_stream(a)
            return {"ok": True, "stream_to": f"{server_ip}:{a['port']}", "stream": want,
                    "snapshot_every": a.get("snapshot_every", self.s["snapshot_every"]), "commands": cmds}

    def _want_stream(self, a: dict) -> bool:
        return self.s["show"] and a.get("enabled", True) and a.get("phone_mode") == "record_stream" and self.s["output"] != "neither"

    def set_angle(self, aid: str, fields: dict):
        with self.lock:
            a = self._ensure_angle(aid)
            if "name" in fields:
                a["name"] = str(fields["name"])[:60]
            if "phone_mode" in fields:
                if fields["phone_mode"] not in PHONE_MODES:
                    raise ValueError("bad phone_mode")
                a["phone_mode"] = fields["phone_mode"]
            if "audio_channels" in fields:
                a["audio_channels"] = sorted({int(c) for c in fields["audio_channels"]})
            if "snapshot_every" in fields:
                a["snapshot_every"] = max(0, int(fields["snapshot_every"]))
            if "enabled" in fields:
                a["enabled"] = bool(fields["enabled"])
                if a["enabled"]:
                    self.engine.define(aid, "phone", port=a["port"])
                else:
                    self.engine.undefine(aid)
            self._save()
            self._rebuild_picker()

    def command(self, aid: str, cmd: dict):
        if cmd.get("cmd") not in COMMANDS:
            raise ValueError("unknown command")
        self.registry.queue(aid, {k: v for k, v in cmd.items() if k in ("cmd", "value", "seconds")})

    # --- the show ---------------------------------------------------------------------------
    def start_show(self):
        with self.lock:
            self.s["show"] = True; self._save()

    def stop_show(self):
        """Explicit stop by the operator: tell every phone to stop recording, once."""
        with self.lock:
            self.s["show"] = False; self._save()
            for aid in self.s["angles"]:
                self.registry.queue(aid, {"cmd": "rec_stop"})

    # --- modes ------------------------------------------------------------------------------
    def set_output(self, mode: str):
        if mode not in OUTPUTS:
            raise ValueError("bad output mode")
        with self.lock:
            self.s["output"] = mode; self._save()
            self.engine.set_output(mode)

    def _engine_mode(self) -> str:
        return "manual" if self.s["control"] == "smart" else self.s["control"]

    def set_control(self, mode: str):
        if mode not in CONTROLS:
            raise ValueError("bad control mode")
        with self.lock:
            self.s["control"] = mode; self._save()
            self.engine.set_control(self._engine_mode())

    def pick(self, aid: str):
        with self.lock:
            self.s["control"] = "manual"; self._save()
            self.engine.set_control("manual")
            self.engine.pick(aid)

    def set_band(self, band: Optional[str]):
        with self.lock:
            self.s["band"] = band; self._save()
            self._sync_logo()

    def reload_assets(self):
        self.assets = assets_mod.scan(self.assets_dir)
        self._sync_logo()

    def _sync_logo(self):
        path = assets_mod.logo_for(self.assets, self.s["band"])
        if path:
            self.engine.define(LOGO, "clip", path=path)
            self.engine.set_fallback(LOGO)
        else:
            self.engine.undefine(LOGO)
            self.engine.set_fallback(None)
            self.engine.set_override(None)

    # --- the brain loop ---------------------------------------------------------------------
    def _rebuild_picker(self):
        angles = {aid: a["audio_channels"] for aid, a in self.s["angles"].items() if a.get("enabled", True) and a["audio_channels"]}
        self.picker = SmartPicker(angles) if angles else None

    def tick(self):
        """Once a second: audio -> silence logo / smart pick."""
        with self.lock:
            levels, no_signal = self.audio.get()
            self._last_audio = (levels, no_signal)
            self.silence.quiet_s = self.s["silence_s"]
            silent = self.silence.update(no_signal, self.now())
            has_logo = assets_mod.logo_for(self.assets, self.s["band"]) is not None
            if has_logo:
                self.engine.set_override(LOGO if silent else None)
            if self.s["control"] == "smart" and self.picker and levels and not silent:
                choice = self.picker.update(levels, self.now())
                if choice and choice != self._smart_pick:
                    self._smart_pick = choice
                    self.engine.pick(choice)

    def run_forever(self, stop: threading.Event):
        while not stop.is_set():
            try:
                self.tick()
            except Exception as e:      # the brain must never take the server down
                print("tick error:", e, flush=True)
            stop.wait(1.0)

    # --- view -------------------------------------------------------------------------------
    def state(self) -> dict:
        with self.lock:
            st = self.engine.status()
            live = set(st.get("live", []))
            angles: List[dict] = []
            n_alerts = 0
            for aid, a in sorted(self.s["angles"].items(), key=lambda kv: kv[1].get("order", 0)):
                v = self.registry.view(aid, self._want_stream(a), a.get("phone_mode", "record_stream") if self.s["show"] else "idle")
                if v:
                    n_alerts += len(v["alerts"])
                angles.append({"id": aid, "name": a["name"], "kind": "phone", "port": a["port"], "phone_mode": a["phone_mode"],
                               "audio_channels": a["audio_channels"], "enabled": a.get("enabled", True),
                               "snapshot_every": a.get("snapshot_every", self.s["snapshot_every"]),
                               "phone": v, "live": aid in live, "on_air": st.get("current") == aid})
            levels, no_signal = self._last_audio
            return {"show": self.s["show"], "output": self.s["output"], "control": self.s["control"], "band": self.s["band"], "bands": sorted(self.assets),
                    "has_logo": assets_mod.logo_for(self.assets, self.s["band"]) is not None, "angles": angles,
                    "engine": st, "on_air": st.get("current"), "on_air_name": self._name_of(st.get("current")),
                    "audio": {"online": bool(getattr(self.audio, "online", True)), "levels": levels, "no_signal": no_signal,
                              "silent": self.silence.silent},
                    "alert_count": n_alerts, "server_time": self.now(), "hold_s": self.s["hold_s"]}

    def _name_of(self, aid: Optional[str]) -> Optional[str]:
        if aid == LOGO:
            return f"{self.s['band']} logo"
        a = self.s["angles"].get(aid or "")
        return a["name"] if a else aid
