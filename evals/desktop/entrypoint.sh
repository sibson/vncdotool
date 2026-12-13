#!/bin/sh
set -e

trap 'kill -TERM "$XVNC_PID" 2>/dev/null; exit 0' TERM INT

rm -f /tmp/.X0-lock /tmp/.X11-unix/X0
rm -rf /tmp/profile
mkdir -p /tmp/profile
cp /etc/eval/user.js /tmp/profile/user.js

Xvnc :0 \
    -SecurityTypes None \
    -BlacklistThreshold=500 \
    -rfbport 5900 \
    -geometry "${VNC_GEOMETRY:-2560x1440}" \
    -depth 24 \
    -AlwaysShared \
    -localhost=0 &
XVNC_PID=$!

export DISPLAY=:0
until xdpyinfo >/dev/null 2>&1; do sleep 0.1; done

python3 /webapp/app.py 8000 &
openbox &
tint2 >/dev/null 2>&1 &

until python3 -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/state")' 2>/dev/null; do
    sleep 0.1
done

firefox-esr --no-remote --profile /tmp/profile http://127.0.0.1:8000/ >/dev/null 2>&1 &

wait "$XVNC_PID"
