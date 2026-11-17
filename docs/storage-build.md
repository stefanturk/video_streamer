# Storage build ledger (plan: docs/plan-storage-webcam.md Rev 8/9)
Unit suite: `python3 -m pytest -q vsapp` (tools/*_test.py need a live sim, run them by hand).

- Step 1 done: no auto-purge on Stop show; /api/purge and /api/keep{on:false} need the PIN (cookie vs_pin or "pin" in the body);
  /api/pin/set|login|lock; PBKDF2 hash in settings; 5 wrong PINs lock guesses for 60 s; state.pin_set. Guest TLS door still 404s all of it.
  The iPad PIN prompt/Lock button come with step 6 (Storage sheet): the UI has no delete button today.
