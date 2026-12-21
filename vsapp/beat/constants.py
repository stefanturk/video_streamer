"""Beat-detector constants, copied verbatim (with their comments) from Stage Lighting's
parts/01_tap_tempo.py, only those the copied DSP actually reads. Do not retune here without
thinking about the original: these were tuned against real songs on the rig."""

                               # scratchpad/findings_2026-08-31_capture_rate_latency.md for the
                               # first attempt and its revert). The OSS driver hands out fixed-size
                               # BYTE fragments per read(), not fixed-TIME ones, so a higher rate
                               # genuinely shrinks the fragment-delivery floor (measured live:
                               # 0.512s -> 0.128s, onset detection itself 1.1-1.7s -> 0.664s). The
                               # first attempt broke Auto Dim's undim-exit debounce because
                               # AUDIO_DIM_QUIET_S=0.3s was implicitly relying on the OLD 0.512s
                               # chunk size to smooth over ordinary inter-hit gaps -- at finer
                               # granularity, real gaps (measured up to 0.48s p90 on sparse
                               # material) crossed QUIET_S and repeatedly reset loud_since. Fixed
                               # this time by raising QUIET_S above the measured gap distribution
                               # (see its own comment) and shrinking AUDIO_DIM_ENTER_S by the same
                               # amount so the total dim-IN latency is unchanged -- only the
                               # undim-exit path should get faster. SOUND_S/EXIT_S untouched: the
                               # flapping mechanism only involves QUIET_S (see state-machine
                               # comment at _beat_pulse_loop).
AUDIO_DECIMATED_RATE = 1000    # rate the onset/PLL chain actually runs at, after block-averaging
                               # the captured stream down (see _capture_loop). The router can't
                               # run that chain per-sample at the capture rate — measured at 0.23x
                               # real time before this — and the kick band is under 150Hz, so
                               # there's an order of magnitude of headroom here.
AUDIO_KICK_LP_HZ = 150.0
AUDIO_HIGH_HP_HZ = 150.0
AUDIO_ENV_FAST_S = 0.008
AUDIO_ENV_SLOW_S = 1.5
AUDIO_THRESH_RATIO = 1.8
AUDIO_THRESH_RATIO_LOW = 1.1     # re-arm floor: must be well BELOW THRESH_RATIO, not just under it
AUDIO_NOISE_FLOOR = 40.0
AUDIO_KICK_REFRACTORY_S = 0.16
# The kick trigger used to compare its fast envelope against a slow (1.5s) envelope of recent
# loudness (AUDIO_THRESH_RATIO above) — self-normalizing, so a set that gets louder over the night
# doesn't need retuning, but also means the bar a transient must clear never actually rises with
# the room, so any transient inside louder background music could keep clearing it just as easily
# as before. Kick now instead compares its fast envelope against a FIXED floor that never adapts:
AUDIO_KICK_ABS_THRESH = 1500.0      # fixed fast-envelope floor a kick must clear (of 32767).
                                     # The first cut (6000) was picked by reading code, not by
                                     # measuring the actual envelope this produces — offline replay
                                     # of the repo's own test WAVs through this exact LP+envelope
                                     # chain (150Hz 2-stage LP, 8ms fast EMA) tops out around
                                     # 5700-8800 in the BEST case (full-scale digital file audio);
                                     # the real path is a speaker into the dongle's mic, which this
                                     # codebase has separately confirmed reads substantially quieter
                                     # and lower-contrast than file audio (see AUDIO_SNARE_AGREE
                                     # comment above). 6000 left ~zero margin even on paper and
                                     # never fired for real (kick never onsets -> PLL never updates
                                     # -> confidence stuck at 0%). Use audio_kick_env in /state to
                                     # watch the live envelope against this floor next time it needs
                                     # tuning — don't pick blind again.
AUDIO_KICK_ABS_THRESH_LOW = 800.0   # re-arm floor: must settle well below ABS_THRESH first
AUDIO_PLL_LOCK_TOLERANCE = 0.20      # was 0.15 — tuned against 3 real songs, not just synthetic
                                      # drums: a touch more slack per onset keeps genuine beats
                                      # from tripping the reject-rate counter at all
AUDIO_PLL_PHASE_GAIN = 0.35
AUDIO_PLL_SNARE_PHASE_SCALE = 0.5    # snare-sourced accepts nudge phase at half kick's gain —
                                      # kick stays the primary phase authority; snare reinforces
                                      # without being able to swing the grid as hard on its own
                                      # noisier onsets (see update_kick's source param)
AUDIO_PLL_PERIOD_GAIN = 0.15         # starting weight of the 1st accepted period estimate
AUDIO_PLL_PERIOD_GAIN_MIN = 0.03     # floor once locked a while — still tracks real tempo drift
# TRIED AND REVERTED 2026-08-31: a "trend" gain boost (detect N consecutive bpm_hist entries
# drifting one direction, temporarily raise the period gain) to fix a measured 5-7 BPM lag behind
# a moving tempo (scratchpad/ramp_wav/*.wav, converted from "Speeding Up Beat 100 to 110.mp3" /
# "Slowing Down Beat 100 to 90.mp3"). It reduced the ramp lag only marginally, and REGRESSED
# accuracy on steady material — offline_regression-style scoring on the standard 3-file corpus
# dropped "Long Test Song at 139.618.wav" right% 70.5%->60.3% and added excursions on 2/3 files,
# because ordinary onset-timing noise on real material looks enough like a short trend to
# false-trigger the faster gain. The lag is real and still open; this particular fix isn't it —
# see [[bpm-snare-stability-improvements]] before trying again.
AUDIO_PLL_PERIOD_GAIN_VIRTUAL_N = 1.0 / AUDIO_PLL_PERIOD_GAIN - 1.0
AUDIO_PLL_GAIN_FULL_N = 1.0 / AUDIO_PLL_PERIOD_GAIN_MIN - AUDIO_PLL_PERIOD_GAIN_VIRTUAL_N
                                      # accept_count at which the period gain schedule above
                                      # bottoms out. This is a question about how fast to chase
                                      # tempo DRIFT, and nothing else — confidence used to reuse
                                      # it as "fully converged", which is why it needed ~28
                                      # accepted kicks to mean anything. See _BeatPLL.confidence.
AUDIO_PLL_CONF_WINDOW = 10       # accepted kicks of reported-BPM history behind the confidence
                                 # stability term. Roughly 5s of music at a typical accept rate:
                                 # long enough that onset jitter averages out, short enough that
                                 # confidence reacts within a phrase when the grid starts moving.
AUDIO_PLL_CONF_SPREAD_FULL = 0.10  # relative BPM spread (max-min over mean) across that window at
                                 # which the stability term hits 0. Swept over the repo's five
                                 # known-BPM WAVs (scratchpad/tempo_conf_bench.py): at this pair
                                 # of values the three files the detector genuinely nails settle
                                 # around 0.85 and clear AUDIO_CONF_HIGH within ~7s of locking,
                                 # while the two it does NOT (one hunting between octaves, one
                                 # re-bootstrapping five times in 40s) never exceed 0.23 — under
                                 # AUDIO_CONF_MID, so a bad grid neither earns the faster Beat
                                 # Light nor arms the auto song-change heuristic. Looser than it
                                 # sounds by design: it is a LINEAR ramp, so an ordinary ~3%
                                 # working wobble still costs ~30% of the score. Widening it
                                 # further buys a second or two of lock time but starts eroding
                                 # that margin; a shorter window than 10 erodes it much faster
                                 # (a bad grid can look still for 8 kicks, not for 10).
AUDIO_PLL_REJECT_WINDOW = 12         # attempts considered for the rolling reject rate
AUDIO_PLL_REJECT_RATE_LIMIT = 0.55   # above this fraction, distrust the lock (not just a streak —
                                      # a bad grid rejects every OTHER correct beat, which never
                                      # forms a long consecutive streak but is still clearly wrong).
                                      # Real mixed audio (bass, other percussion bleeding into the
                                      # kick band) throws more off-grid onsets than a clean drum
                                      # loop without the lock actually being wrong, so 0.4 was
                                      # re-bootstrapping far more than necessary on real material.
AUDIO_PLL_REJECT_MIN_SAMPLES = 8     # don't judge the rate until the window has enough data
AUDIO_PLL_TAP_BPM_MIN = 40.0     # a deliberate tap is allowed a WIDER range than the auto
AUDIO_PLL_TAP_BPM_MAX = 300.0    # bootstrap's [PLL_BPM_MIN, PLL_BPM_MAX]: those bounds exist to
                                 # reject nonsense the kick detector inferred on its own, and a
                                 # human tap is not that. Without the wider range, double-time on
                                 # anything above 110 BPM (256 on a 128 track) falls outside and
                                 # the tap is silently ignored — which is exactly the halve/double
                                 # control this is for. Period updates and quantum hints keep the
                                 # narrow bounds, so a tap out there simply freezes the period at
                                 # what was tapped and only the phase keeps tracking.
AUDIO_PLL_OFFBEAT_TOL = 0.05     # how close (as a fraction of the PERIOD) a kick must land to the
                                 # half-beat to read as an off-beat hit rather than a rejection, on
                                 # a tap-seeded grid only — see _on_offbeat_grid. Deliberately much
                                 # tighter than PLL_LOCK_TOLERANCE: measured over a range of
                                 # seed/real tempo pairs, this excuses ~100% of hits from a true
                                 # half/double-time relationship and only ~10% from an unrelated
                                 # tempo. Widening it (or adding a /4 subdivision) starts excusing
                                 # enough of an unrelated tempo's kicks to keep a stale grid alive.
AUDIO_PLL_OCTAVE_MIN_SAMPLES = 4     # rejections needed before calling a pattern an octave error
AUDIO_PLL_OCTAVE_FRACTION = 0.7      # ...and the fraction of them that must be on the half-beat
AUDIO_PLL_INERTIA_KICKS = 16         # accepted kicks before a grid earns full inertia (~8s)
AUDIO_PLL_REJECT_CONF_SCALE = 0.8    # how much of the gap to 100% rejection a fully-confident
                                     # grid earns before it may be abandoned. 0.8 turns the 0.55
                                     # base limit into 0.91 at confidence 1.0 — a settled tempo
                                     # survives a bad passage, a song change still overrides it.
AUDIO_PLL_REJECT_RATE_LIMIT_TAP = 0.50   # re-bootstrap threshold for a tap-seeded grid. LOWER than
                                 # the auto limit, not higher: with the off-beat grace above, a
                                 # correct half/double-time seed rejects almost nothing, while an
                                 # unrelated tempo still rejects ~55% — so tightening the limit is
                                 # what separates them, and a genuinely stale tap grid still gives
                                 # way to the music instead of being protected forever.
AUDIO_PLL_TAP_SEED_CONF = 0.5   # confidence a manual-tap seed starts at (see seed_from_tap) —
                                # well clear of the low/mid tiers, but below AUDIO_CONF_HIGH so
                                # the double-rate Beat Light still has to be earned by real kicks
                                # agreeing with the tapped grid
AUDIO_PLL_TAP_OCTAVE_TOL = 0.12  # how near an exact power of two a candidate tempo must sit before
                                # a manual tap is allowed to fold it. The point of tapping is to
                                # hand the rig the OCTAVE it cannot work out for itself, so while
                                # a tap is in force a candidate that is 2x or 0.5x the tapped
                                # tempo is adopted at the TAPPED octave (see
                                # _BeatPLL._fold_to_tap_octave) rather than rejected: an estimator
                                # insisting on 164 against a tapped 82 gets adopted AS 82, so its
                                # finer tempo tracking is kept and only the octave jump is
                                # forbidden. Rejecting instead would freeze the tempo, trading an
                                # octave error for a slow-motion phase error as the drummer drifts.
                                #
                                # Deliberately NOT a wide "stay near the tapped tempo" band. A
                                # sqrt(2) band would fold anything up to 41% away and so would
                                # pin the rig to the old tempo through a whole next song — it
                                # breaks the stale-tap-yields-to-the-music cases in
                                # tempo_pll_tests.py, which are real (tap 90, band actually
                                # playing 143). Only near-exact octave relationships are folded,
                                # because that is the specific error a human tap is qualified to
                                # settle. 0.12 is loose for what it has to catch — the estimator's
                                # octave errors are structurally exact 2x, not approximate — and
                                # tight enough that the nearest real case (140 tapped against 88
                                # playing, a ratio of 1.59) is 20% off an octave and passes
                                # through untouched.
AUDIO_PLL_TAP_OCTAVE_MAX = 2     # largest fold, in octaves. Beyond 4x/0.25x a disagreement is not
                                # an octave error, it is a different piece of music.
# Bootstrap: how many onsets to gather before proposing a period, and how the candidates are
# scored. MIN=8 costs ~3.5s at a typical onset rate before the first lock, and buys a window big
# enough that a wrong candidate cannot explain it by luck; the old 4-onset median could be
# satisfied by any two coincidental gaps.
AUDIO_PLL_BOOTSTRAP_MIN = 8
AUDIO_PLL_BOOTSTRAP_MAX = 16       # keep at most this many onsets in the bootstrap window
AUDIO_PLL_BOOTSTRAP_TOL_S = 0.05   # how near a grid line an onset must land to count, in SECONDS
                                   # (absolute on purpose — see _bootstrap: a period-relative
                                   # window silently rewards half tempo)
AUDIO_PLL_BOOTSTRAP_MIN_SCORE = 0.15   # ABOVE CHANCE, per onset, for a candidate to be trusted.
                                   # Swept against the ROUTER'S OWN CAPTURE as well as the clean
                                   # test files, because they disagree sharply: real wire audio
                                   # puts only ~24% of onsets on the true grid, and thresholds
                                   # that looked fine on files never locked at all off the mic.
AUDIO_PLL_BOOTSTRAP_CONTINUITY = 1.15  # bonus for re-locking onto the period we just lost
AUDIO_PLL_BPM_MIN = 50.0
AUDIO_PLL_BPM_MAX = 220.0
AUDIO_PLL_PREFER_BPM_MAX = 150.0   # absent a tap, most material this rig sees is under this — see
# ---- the tempo estimator (see _TempoEstimator) --------------------------------------------------
# Measured, and this is the whole reason it exists: scoring discrete onset TIMES against candidate
# grids cannot tell the two long test files apart. Onset precision against the true grid is 30% on
# the file that locks 88% of the time and 33% on the file that locks 20% of the time, and widening
# the bootstrap window from 16 onsets to 40 made no difference. The information separating them is
# not in the onset list at all — it is in the strength of the hits and in everything the threshold
# and refractory gate threw away. Autocorrelating the ENVELOPE instead recovers it: 100% of cold
# 8-second windows on all three long files, against 20/88/87% for the shipping bootstrap.
AUDIO_ODF_RATE = 64.0              # onset-detection-function rate. A beat envelope has nothing
                                   # above ~20Hz, so 100Hz is generous; it also sets the lag
                                   # resolution (2% of a beat at 140 BPM, refined by interpolation
                                   # and then by the PLL itself).
AUDIO_ODF_STRIDE = 2               # look at every Nth decimated sample. The ODF wants the rough
                                   # peak of a 10ms block; sampling half of them finds the same
                                   # peak and halves the only per-sample cost this change adds.
AUDIO_ODF_WINDOW_S = 8.0           # autocorrelation window. Shorter loses the slow lags; longer
                                   # costs linearly and smears real tempo changes.
AUDIO_ODF_MIN_S = 4.0              # ...but start estimating from a PARTIAL window this long, with
                                   # the lag range limited to what the data can support. Otherwise
                                   # the old onset bootstrap locks at ~2.3s, before the estimator
                                   # can say anything, and every one of its mistakes then has to be
                                   # corrected later — which is an excursion the operator sees.
AUDIO_ODF_INTERVAL_S = 1.0         # how often to re-estimate the tempo, locked or not. Used to
                                   # is active (see _capture_loop's warmup_active tracker): the
                                   # autocorrelation is the single most expensive op in this loop
                                   # and normally runs MOST OFTEN (every AUDIO_ODF_INTERVAL_S)
                                   # exactly while unlocked — i.e. exactly when there is the least
                                   # CPU/GIL margin to spare, which is what let a slow start feed
                                   # its own backlog (2026-08-24 root-cause session). Backing off
                                   # here only during a genuine warm-up (not merely "unlocked",
                                   # which is the ordinary ~1-2s lock-hunt with no backlog problem)
                                   # gives capture more room to actually catch up.
# The band is the complement of the kick low-pass — `s - kick_lp`, which is a high-pass for one
# subtraction and no new filter state, because the kick low-pass value is already computed every
# sample. That matters: a second _BandFilter cost 826ns per decimated sample (45% of the whole DSP
# budget) and is what broke real time last session. Measured against a proper 150Hz two-pole
# high-pass, the free complement is not worse — it is slightly BETTER (100/100/100% of cold windows
# vs 98/100/100%), because onset detection does not need a clean corner.
AUDIO_ODF_MIN_PEAK = 1.6           # peak-to-mean of the scored autocorrelation below which the
                                   # window is called featureless (silence, applause, noise) and
                                   # no tempo is reported at all
# Autocorrelation on its own is hopeless here — 37% of windows, because a two-beat kick/snare
# pattern correlates most strongly at TWO beats and the octave error is structural, not noise.
# Two corrections, and both are needed (prior alone 72%, midpoint test alone 55%, together 92%):
AUDIO_TEMPO_PRIOR_BPM = 155.0      # (1) a perceptual tempo prior. Deliberately FASTER than the
AUDIO_TEMPO_PRIOR_SIGMA = 0.65     # ~120 BPM people usually quote, precisely because it is there
                                   # to cancel autocorrelation's structural bias toward the
                                   # slower level; sigma is in octaves.
AUDIO_TEMPO_MID_RATIO = 0.45       # (2) the metrical test: if the lines a finer grid ADDS carry
AUDIO_TEMPO_OCTAVE_WALK = 2        # at least this fraction of the chosen grid's own envelope
                                   # energy, they are beats too and the finer grid is the real
                                   # one. Halving is checked first (a two-beat kick/snare bar is
                                   # the common case), then the 3:2 case. WALK bounds how many
                                   # levels it may descend. This is the snare doing the job the
                                   # plan wanted it to do — read off the envelope rather than off
                                   # a second onset detector the loop cannot afford to run.
# How far a LOCKED grid may drift from the estimator before the estimator wins. This is not just
# about octaves. Measured on the 118.797 file, the estimator is right in 170 of 170 windows while
# the PLL spends four minutes at 133, 148 and 194 BPM — ratios of 1.12, 1.25 and 1.63, none of them
# an octave — so an octave-only correction fires never and fixes nothing. The PLL still owns fine
# period tracking (its resolution beats a 100Hz autocorrelation); it no longer owns the CHOICE.
AUDIO_TEMPO_ADOPT_TOL = 0.04       # beyond this the two disagree about the tempo, not the decimal
AUDIO_TEMPO_ADOPT_AGREE = 2        # consecutive agreeing estimates before the grid is rebuilt
AUDIO_TEMPO_ADOPT_TAP_AGREE = 5    # ...and the tougher bar for a grid the operator TAPPED in:
                                   # deliberate human input outranks the estimator until the
                                   # estimator has insisted for a good while
# Live-drumming demo 2026-08-31 (two sessions, same night): a real groove around 117 BPM kept
# getting regridded away and back -- 20+ regrids over ~5 minutes of actual continuous playing,
# nowhere near the "at most 1 relock/min" target. First attempt fixed only clean small-integer
# ratios (half/double/2:3/3:2 -- the classic rhythmic-subdivision confusions, e.g. a strong
# backbeat reads as its own tempo) with a much tougher fixed bar. Tracing the SECOND session's full
# recorded log found that wasn't the real shape of the problem: only 8 of 23 regrids were clean
# ratios like that -- the other 15 were just ORDINARY-sized disagreements (6-14%) clearing the same
# low bar constantly. A real drummer's minute-to-minute variation is not a short list of confusable
# fractions, it is noise across the whole range, and a single fixed vote count can't fit both "this
# is definitely spurious" and "this is definitely real" at every distance from the current lock.
#
# So this is a continuous function of HOW FAR the candidate is from the current lock, not a step:
# smaller disagreements clear fast, larger ones need proportionally more sustained agreement before
# they're trusted -- conceptually the same shape as an Allan-deviation confidence curve. A 1% drift
# converges in ~2s; a clean 2:3 (50% away) needs the better part of a minute of the estimator
# insisting before the grid moves. An ordinary DJ ramp is not penalized much by this either way:
# AUDIO_PLL_HINT_PULL_GAIN's continuous pull already tracks it smoothly within
# AUDIO_PLL_HINT_PULL_BOUND=0.20 without ever routing through this vote at all (see its own
# comment) -- by the time a full regrid vote is even relevant, the gap it's voting on has usually
# already been narrowed by the pull, so its own "how far away" input shrinks call over call.
AUDIO_TEMPO_ADOPT_AGREE_PER_PCT = 2.0  # extra consecutive agreeing estimates needed per 1% the
                                   # candidate differs from the current lock (symmetric either
                                   # direction). Chosen so 1% ~= 2s and 10% ~= 20s, per the
                                   # operator's own calibration example.
AUDIO_TEMPO_ADOPT_AGREE_MAX = 30       # ceiling -- even a persistent, genuinely-real large change
                                   # (rare mid-song, common between songs where a fresh bootstrap
                                   # runs instead of this path) still wins eventually rather than
                                   # being stuck forever
AUDIO_TEMPO_CONFIRM_SOUND_S = 1.0  # the estimator may only hold the LOCK up while the level gate
                                   # has heard something this recently — its window is 8s long and
                                   # would otherwise keep confirming a song that already stopped
AUDIO_TEMPO_RECENT = 16            # kick onsets kept for re-deriving phase on a rebuild
AUDIO_PLL_HINT_PULL_GAIN = 0.3     # continuous nudge of the locked period toward the estimator's
                                   # hint, every time apply_tempo_estimate runs -- separate from
                                   # the all-or-nothing ADOPT_TOL regrid above it. That regrid only
                                   # fires on a >4% disagreement, so a moving tempo that's merely a
                                   # couple % behind (which the kick-onset gain schedule alone is
                                   # too slow to close, especially once accept_count is high) just
                                   # sits there "close enough" forever. This closes that gap
                                   # continuously instead, at a gain gentle enough not to fight the
                                   # kick-driven refinement on ordinary material (measured: same or
                                   # better accuracy on 5/5 steady-tempo corpus files, one file's
                                   # error dropped from +2.96 to +0.14 BPM) while cutting tempo-ramp
                                   # lag roughly in half (measured on 2 ramp files, see
                                   # scratchpad/findings_2026-08-31_ramp_tracking_fix.md).
AUDIO_PLL_HINT_PULL_BOUND = 0.20   # ...but only when the hint and the current period already
                                   # roughly agree (within this fraction) -- an octave error is at
                                   # least ~50% off by construction, so this can never pull the
                                   # period toward a wrong octave, only fine-tune it toward a hint
                                   # that's already in the right neighborhood.
AUDIO_PLL_HINT_MIN_SCORE = 0.05    # above chance, per onset, for the kicks to accept the
                                   # estimator's grid. Far lower than the from-scratch threshold
                                   # because the period is not in question here — only the phase.
AUDIO_QUANTUM_MIN_S = 60.0 / 400.0 / 4
AUDIO_QUANTUM_MAX_S = 60.0 / 50.0 / 2
AUDIO_QUANTUM_STEPS = 60
AUDIO_QUANTUM_WINDOW = 32
AUDIO_QUANTUM_BLEND = 0.08          # starting weight — early on, this is what catches octave errors
AUDIO_QUANTUM_BLEND_MIN = 0.01      # floor once the kick-only lock has plenty of evidence
AUDIO_QUANTUM_BLEND_VIRTUAL_N = 1.0 / AUDIO_QUANTUM_BLEND - 1.0
AUDIO_LOCK_DROP_BEATS = 6.0    # no confirmed kick for this many BEATS -> report lock lost (the grid
AUDIO_LOCK_DROP_MIN_S = 2.0    # still free-runs). Beat-relative, because a flat wall-clock timeout
AUDIO_LOCK_DROP_CONF_SCALE = 2.0  # a CONFIDENT lock that can still hear sound gets up to this
                               # much extra patience before the lock is called lost. Six beats is
                               # a drum fill, not a stopped song, and dropping the lock through
                               # one blanks the BPM readout for no reason. Gated on the level so
                               # a real stop is unaffected.
AUDIO_LOCK_DROP_MAX_S = 4.0    # means wildly different things at 60 vs 180 BPM: the old flat 4.0s
                               # free-running grid for the seconds LOCK_DROP/NO_SIGNAL take.
                               #
                               # Beat-relative, for the same reason the lock drop is — but here the
                               # reason is sharper. The input may well be an isolated kick+snare
                               # send off a mixer, which is MOSTLY SILENCE by construction: the
                               # level collapses between hits, and a half-time backbeat at 80 BPM
                               # puts them 1.5s apart. A flat sub-second hold strobes Beat Light on
                               # and off between drum hits on exactly the cleanest signal we can be
                               # given. Two beats sits through any normal gap; the MAX clamp keeps
                               # a very slow tempo from making "immediate" mean two seconds.
AUDIO_SOUND_FLOOR = 5000       # raw |sample| above this = "something is playing" (of 32767).
                               # realtime< 1.0x reading here is the single tell for "the detector
                               # is only hearing part of the audio", which silently stretches
                               # every timeout below and corrupts the tempo — see _capture_loop.
# ── Snare pattern (Beat Light fires on the snare, at the snare's own rate) ────────────────
# The kick band answers "where is the beat"; none of it answers "which beat is the interesting
# one". The snare does, and the 150-500Hz band that used to be called the snare band cannot see
# it: measured through this exact capture path, that band is 0.58x on a snare versus a kick, i.e.
# it is a quieter kick detector. The information lives above 500Hz, which the 8:1 decimation
# destroys before any Python touches the stream.
#
# The way back to it is that the first difference of the RAW 8kHz samples is a +6dB/octave
# high-pass, and audioop computes it entirely in C: two calls per chunk plus one peak per bin.
# Measured on the router, interleaved min-of-9 against the decimation alone: +10.1 ms per second
# of audio, inside the 15 ms/s budget. (The per-8-sample max/min alternative costs +82.7 ms/s and
# scores no better.) On the synthetic it is 14x snare-dominant where the shipping band is 0.67x.
#
# Verified against the real dongle, not just the simulation — the band this depends on is exactly
# where a resampler and a microphone differ most, so the usual "the file matches the wire"
# assumption from the tempo work does not carry over. Same passage, wire vs file: per-beat snare
# strength correlates 0.70 (the kick band itself manages only 0.75 through the same acoustic
# path), and both settle on the same period and slot.
AUDIO_SNARE_ENABLED = True     # kill switch. The snare work is the only thing in this loop that
                               # tempo change, not the ordinary phase re-anchor the accumulator's
                               # rotate() is built to absorb — it wipes the accumulator instead of
                               # rotating it. Found live 2026-09: without this, evidence from a
                               # completely different prior tempo survived an unlock/relock (only
                               # a genuine silence-triggered reset_on_silence ever cleared it) and
                               # produced a confident-looking (period, slot) within ~2s of a fresh
                               # lock — far sooner than AUDIO_SNARE_MIN_BEATS should ever allow.
                               # 5% is comfortably above the PLL's own continuous hint-pull jitter
                               # (a fraction of a percent per poll) and comfortably below even the
                               # smallest real tempo change worth caring about.
AUDIO_SNARE_DECAY = 0.99       # per-beat decay of the slot accumulator — ~50 beats of memory
AUDIO_SNARE_AGREE = 12         # consecutive agreeing estimates before the reported period or
                               # slot changes — about five seconds at 140 BPM. Same idea, and the
                               # same reason, as AUDIO_TEMPO_ADOPT_AGREE: a pattern that is right
                               # 90% of the time but visibly changes its mind is worse in the room
                               # than a slightly duller one that holds.
                               #
                               # Set from the RIG, not from the files. On file audio 4 was enough
                               # (flips already under 0.5/min); played through a speaker into the
                               # dongle the contrast falls to 1.2-1.4, close enough to the
                               # thresholds below that the answer hunted — three changes in the
                               # first minute. 12 costs one point of full-mix accuracy offline
                               # (77% -> 76%, still over the bar) and triples how long a new
                               # answer must persist before the light acts on it.
AUDIO_SNARE_FLOOR = 1.10       # accent ratio below which there is no pattern worth reporting.
                               # Then Beat Light falls back to its ordinary stride: declining is
                               # better than a confident wrong slot.
AUDIO_SNARE_SPLIT = 1.35       # a period may only DOUBLE if the beats it drops are this much
                               # weaker than the ones it keeps. A longer period always fits at
                               # least as well, so it has to earn the subdivision — same trap as
                               # the tempo octave, same shape of fix.
AUDIO_SNARE_MAX_N = 8          # longest reportable period, in beats
AUDIO_SNARE_MIN_BEATS = 16     # beats of accumulation before any pattern is reported
AUDIO_SNARE_ODF_WEIGHT = 1.0   # scales snare peak into the kick ODF envelope (see ts_buf.append)
AUDIO_SNARE_NORM_SLOW_S = 2.0  # decay for each channel's own recent-flux EMA, used only to decide
                               # kick device's silence gate — a wedged/dead snare thread must not
                               # hold that gate open on a stale reading forever
# Snare-hit beat confirmation. Only a kick onset used to call pll.update_kick() — snare content fed
# the tempo ESTIMATOR (AUDIO_SNARE_ODF_WEIGHT above) but never confirmed/strengthened the PLL lock
# itself, even though kick/snare drum patterns share the same quarter-note grid (kick on 1&3, snare
# on 2&4) and update_kick has no kick-specific semantics beyond "a beat happened at time t". These
# let a snare hit confirm the beat too — twice the confirming events per bar on a normal backbeat,
# so confidence builds faster and the lock survives kick-light passages (fills, kick-sparse
# choruses) better. Deliberately separate from AUDIO_KICK_ABS_THRESH/_LOW (different channel,
# different transient shape) and from AUDIO_SNARE_FLOOR/AUDIO_SNARE_SPLIT (_SnarePattern's ratio-
# based ACCENT classification for the beat-light rate feature — a different job; this is a raw
# "did a hit happen" trigger, not "how strong relative to its neighbors"). Start low/conservative —
# same reasoning as AUDIO_KICK_ABS_THRESH's own fix: better to over-trigger and tune down by
# watching audio_snare_onset_env live than ship silent again.
AUDIO_SNARE_ONSET_ABS_THRESH = 1500.0
AUDIO_SNARE_ONSET_ABS_THRESH_LOW = 800.0
AUDIO_SNARE_ONSET_REFRACTORY_S = 0.10   # snare transients are shorter than a kick's; the bin
                               # (see est_every below) — no longer used by Beat Light's stride,
                               # which is now fixed regardless of confidence.
                               #
                               # Raised from 0.7/0.6 when AUDIO_CONF_FLASH_MIN went to 0.6. These
                               # tiers are the FALLBACK stride, used only when the snare reports no
                               # pattern — and on the live kit that is 100% of the time, so this is
                               # what actually runs. With the floor at 0.6 and the drop also at
                               # 0.6, the every-4th tier was reachable only in [0.6, 0.7) before
                               # the fast tier first latched, after which it was every-2nd until
                               # flashing stopped outright: a two-tier design collapsed to one.
                               # 0.8/0.7 puts a real band back above the floor.
AUDIO_CONF_MID = 0.4           # at/above this: "solid enough" for the auto song-change heuristic
