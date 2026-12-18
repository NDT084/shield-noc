#!/bin/sh
/usr/local/bin/start-dnsmasq
trap 'pkill dnsmasq; exit 0' TERM INT
while :; do sleep 1 & wait $!; done
