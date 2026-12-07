#!/bin/bash
# Prototyping only: every phone deletes its FINISHED video_streamer recordings (DCIM/VideoStreamer/VS_*.mp4).
# A recording in progress is never touched; a file still being saved (pending, empty, no duration) is kept.
# Not on the iPad on purpose: run it from the Mac after checking the files saved.   tools/purge_recordings.sh [server]
set -eu
S="${1:?usage: tools/purge_recordings.sh http://SERVER-ADDRESS}"
curl -sf -X POST "$S/api/purge" -H 'Content-Type: application/json' -d '{}' >/dev/null && echo "purge sent; each phone logs 'purge: deleted N recordings'"
