# Storage build ledger (plan: docs/plan-storage-webcam.md Rev 8/9)
Unit suite: `python3 -m pytest -q vsapp` (tools/*_test.py need a live sim, run them by hand).

- Step 1 done: no auto-purge on Stop show; /api/purge and /api/keep{on:false} need the PIN (cookie vs_pin or "pin" in the body);
  /api/pin/set|login|lock; PBKDF2 hash in settings; 5 wrong PINs lock guesses for 60 s; state.pin_set. Guest TLS door still 404s all of it.
  The iPad PIN prompt/Lock button come with step 6 (Storage sheet): the UI has no delete button today.
- Step 2 done: registry.clean_report keeps `files` (<=200: id,name,size,t,sha?,pending?) and `uploads` (<=4: id,name,sent,size,state), typed, names reduced to a plain file name, dropped for guests. Registry.files_of(pid); view() carries only files_n/files_gb/uploads (not the list). Report body cap (64 KB) fits 200 files.
- Step 3 done: vsapp/collect.py Collector (queue per phone, one file at a time, 2 phones at once, token+url as reply state `collect`, copied marks persisted in copied.json, delete_check: verified-only unless force, never while the phone films a show). app.collect/delete_files; poll signature includes collect (a request wakes the poll); delete is a one-shot `{cmd:delete,id,name,size,force}` (strings). Routes /api/collect, /api/collect/cancel, /api/delete (PIN); guest door 404s them. A report without `files` keeps the last list.
  The Mac link (`app.mac`: ready(), base, announce(pid,file,token)) is None until step 4; `Collector.verified(...)` is what step 4's status poller calls.
