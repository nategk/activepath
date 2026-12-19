#!/bin/sh
# BRouter HTTP server, loopback only. Args: segments profiles customprofiles port maxthreads bindaddr
D=$(dirname "$0")
exec java -Xmx384M -Xms64M -Xmn16M -XX:+UseSerialGC -DmaxRunningTime=120 -DuseRFCMimeType=false \
  -cp "$D/dist/brouter-1.7.11/brouter-1.7.11-all.jar" btools.server.RouteServer \
  "$HOME/.local/share/activepath/segments" "$D/profiles" "$D/customprofiles" 17777 2 127.0.0.1
