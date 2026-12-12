#!/bin/bash
set -uo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${OUT:-spike-593}
SERVER=${SERVER:-127.0.0.1::5900}
ROUNDS=${ROUNDS:-3}
IDLE=${IDLE:-10}
mkdir -p "$OUT"

export VNCDOTOOL_USERNAME=$VNCDOTOOL_OS_SERVER_USERNAME
export VNCDOTOOL_PASSWORD=$VNCDOTOOL_OS_SERVER_PASSWORD

swiftc -O "$HERE/sampler.swift" -o "$OUT/sampler"
system_profiler SPDisplaysDataType >"$OUT/displays.txt" 2>&1

commands_for() {
    case $1 in
        close) echo "move 200 200 pause 0.5 move 600 400" ;;
        linger) echo "move 200 200 pause 0.5 move 600 400 pause 10" ;;
        capture) echo "move 200 200 capture $OUT/capture.png pause 0.5 move 600 400 pause 10" ;;
    esac
}

now() {
    python3 -c 'import time; print(f"{time.time():.3f}")'
}

run() {
    local name=$1 encodings=$2 log=$3
    local args=(-s "$SERVER" -v)
    if [ "$encodings" != default ]; then
        args+=(--encodings "$encodings")
    fi
    "$OUT/sampler" 30 >"$log.pointer" &
    local sampler=$!
    sleep 1
    uv run python "$HERE/probe.py" "${args[@]}" $(commands_for "$name") 2>"$log.probe"
    echo "$(now) vncdo exited $?" >>"$log.probe"
    sleep "$IDLE"
    kill "$sampler" 2>/dev/null
    wait "$sampler" 2>/dev/null
    sort -n "$log.probe" "$log.pointer" >"$log"
    {
        echo "### $name, encodings=$encodings"
        echo '```'
        grep -E "send |recv FramebufferUpdate|pointer |connection lost|vncdo exited| start$" "$log"
        echo '```'
    } >>"$OUT/summary.md"
}

for round in $(seq 1 "$ROUNDS"); do
    for name in close linger capture; do
        for encodings in default raw; do
            run "$name" "$encodings" "$OUT/$round-$name-$encodings.log"
        done
    done
done

cat "$OUT/summary.md"
