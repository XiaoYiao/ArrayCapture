#!/bin/sh
# Run only after loading the matching board media modules.

(
    read pc port < /etc/arraycam.conf || exit 1
    id=$(cut -d: -f4-6 /sys/class/net/eth0/address | tr -d ':')
    [ "${#id}" = 6 ] || exit 1
    cd /run || exit 1
    rollback() {
        [ -f /etc/arraycam.pending ] || return 0
        [ -x /root/arraycam.rollback ] || return 1
        mv -f /root/arraycam.rollback /root/arraycam || return 1
        rm -f /etc/arraycam.pending
        sync
    }
    rollback || exit 1
    trial=0
    while :; do
        /root/arraycam "$pc" "$port" "cam_$id" >/run/arraycam.log 2>&1 &
        pid=$!
        if [ "$trial" = 1 ]; then
            (sleep 75
             if [ -f /etc/arraycam.pending ] && [ "$(cat /run/ac-trial 2>/dev/null)" = "$pid" ]; then
                 kill -TERM "$pid" 2>/dev/null
                 sleep 4
                 if [ "$(cat /run/ac-trial 2>/dev/null)" = "$pid" ]; then kill -KILL "$pid" 2>/dev/null; fi
             fi) &
        fi
        echo "$pid" >/run/ac-trial
        wait "$pid"
        rc=$?
        echo 0 >/run/ac-trial
        if [ "$rc" = 76 ] && [ -f /etc/arraycam.pending ]; then
            trial=1
            continue
        fi
        if [ -f /etc/arraycam.pending ]; then
            rollback || exit 1
        elif [ "$rc" = 0 ]; then
            break
        fi
        trial=0
        sleep 2
    done
) </dev/null >/dev/null 2>&1 &
exit 0
