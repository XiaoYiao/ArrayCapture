#!/bin/sh
# Run only after loading the matching board media modules.

(
    read pc port < /etc/arraycam.conf || exit 1
    id=$(cut -d: -f4-6 /sys/class/net/eth0/address | tr -d ':')
    [ "${#id}" = 6 ] || exit 1
    cd /run || exit 1
    while :; do
        /root/arraycam "$pc" "$port" "cam_$id" >/run/arraycam.log 2>&1 && break
        sleep 2
    done
) </dev/null >/dev/null 2>&1 &
exit 0
