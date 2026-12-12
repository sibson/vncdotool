#!/bin/bash
set -uo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${OUT:-spike-593}
SERVER=${SERVER:-127.0.0.1::5900}
ROUNDS=${ROUNDS:-3}
IDLE=${IDLE:-10}
CASES=${CASES:-"dtrace"}
mkdir -p "$OUT"

export VNCDOTOOL_USERNAME=$VNCDOTOOL_OS_SERVER_USERNAME
export VNCDOTOOL_PASSWORD=$VNCDOTOOL_OS_SERVER_PASSWORD

swiftc -O "$HERE/sampler.swift" -o "$OUT/sampler"
system_profiler SPDisplaysDataType >"$OUT/displays.txt" 2>&1

PREDICATE='process == "screensharingd" OR process == "ScreensharingAgent" OR process == "SSMenuAgent"
 OR process == "replayd" OR subsystem BEGINSWITH "com.apple.screensharing"
 OR subsystem BEGINSWITH "com.apple.ScreenCaptureKit"'
WIDE='process == "WindowServer" OR process == "tccd" OR process == "hidd" OR process == "screensharingd"
 OR process == "ScreensharingAgent" OR subsystem BEGINSWITH "com.apple.iohid"
 OR subsystem BEGINSWITH "com.apple.SkyLight" OR subsystem == "com.apple.TCC"'

run() {
    local name=$1 log=$2
    local since
    since=$(date '+%Y-%m-%d %H:%M:%S')
    "$OUT/sampler" 45 >"$log.pointer" &
    local sampler=$!
    sleep 1
    : >"$log.dtrace"
    uv run python "$HERE/window.py" "$name" "$SERVER" 2>"$log.probe" &
    local client=$!
    local tracers=()
    if [ "$name" = dtrace ]; then
        until grep -q ' t0$' "$log.probe" 2>/dev/null || ! kill -0 "$client" 2>/dev/null; do
            sleep 0.1
        done
        for pid in $(pgrep -x screensharingd) $(pgrep -x ScreensharingAgent); do
            sudo dtrace -Z -q -p "$pid" -s "$HERE/post.d" >>"$log.dtrace" 2>>"$log.dtrace-err" &
            tracers+=($!)
        done
        echo "$(python3 -c 'import time; print(f"{time.time():.3f}")') dtrace attached to $(pgrep -x screensharingd | tr '\n' ' ')$(pgrep -x ScreensharingAgent | tr '\n' ' ')" >>"$log.dtrace"
    fi
    wait "$client"
    local status=$?
    echo "$(python3 -c 'import time; print(f"{time.time():.3f}")') exited $status" >>"$log.probe"
    sleep "$IDLE"
    for tracer in ${tracers[@]+"${tracers[@]}"}; do
        sudo kill -INT "$tracer" 2>/dev/null
    done
    sudo pkill -INT -x dtrace 2>/dev/null
    kill "$sampler" 2>/dev/null
    wait "$sampler" 2>/dev/null
    log show --info --debug --style compact --start "$since" --predicate "$PREDICATE" >"$log.syslog" 2>&1
    if [ "$name" = dtrace ]; then
        log show --info --debug --style compact --start "$since" --predicate "$WIDE" >"$log.wide" 2>&1
    fi
    sort -n "$log.probe" "$log.pointer" "$log.dtrace" >"$log"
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
