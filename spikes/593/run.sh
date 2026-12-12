#!/bin/bash
set -uo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${OUT:-spike-593}
SERVER=${SERVER:-127.0.0.1::5900}
ROUNDS=${ROUNDS:-3}
IDLE=${IDLE:-10}
CASES=${CASES:-"zrle-noreq raw-noreq raw-req zrle-req late-zrle settled"}
mkdir -p "$OUT"

export VNCDOTOOL_USERNAME=$VNCDOTOOL_OS_SERVER_USERNAME
export VNCDOTOOL_PASSWORD=$VNCDOTOOL_OS_SERVER_PASSWORD

swiftc -O "$HERE/sampler.swift" -o "$OUT/sampler"
system_profiler SPDisplaysDataType >"$OUT/displays.txt" 2>&1

PREDICATE='process == "screensharingd" OR process == "ScreensharingAgent" OR process == "SSMenuAgent"
 OR process == "replayd" OR subsystem BEGINSWITH "com.apple.screensharing"
 OR subsystem BEGINSWITH "com.apple.ScreenCaptureKit"'

run() {
    local name=$1 log=$2
    local since
    since=$(date '+%Y-%m-%d %H:%M:%S')
    "$OUT/sampler" 45 >"$log.pointer" &
    local sampler=$!
    sleep 1
    uv run python "$HERE/window.py" "$name" "$SERVER" 2>"$log.probe"
    local status=$?
    echo "$(python3 -c 'import time; print(f"{time.time():.3f}")') exited $status" >>"$log.probe"
    sleep "$IDLE"
    kill "$sampler" 2>/dev/null
    wait "$sampler" 2>/dev/null
    log show --info --debug --style compact --start "$since" --predicate "$PREDICATE" >"$log.syslog" 2>&1
    sort -n "$log.probe" "$log.pointer" >"$log"
    {
        echo "### $name ($(basename "$log"))"
        echo '```'
        uv run python "$HERE/analyze.py" "$log"
        echo "  syslog lines: $(wc -l <"$log.syslog")"
        echo '```'
    } >>"$OUT/summary.md"
}

for round in $(seq 1 "$ROUNDS"); do
    for name in $CASES; do
        run "$name" "$OUT/$round-$name.log"
    done
done

cat "$OUT/summary.md"
