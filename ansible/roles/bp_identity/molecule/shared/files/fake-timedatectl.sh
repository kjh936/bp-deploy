#!/bin/sh
# Molecule stand-in for timedatectl. The real one asks systemd-timedated, which can reach
# settimeofday(); this stub only moves the /etc/localtime link and never touches the clock.
case "$1" in
  set-timezone)
    [ -e "/usr/share/zoneinfo/$2" ] || { echo "Failed to set time zone: Invalid time zone '$2'" >&2; exit 1; }
    ln -sf "/usr/share/zoneinfo/$2" /etc/localtime
    ;;
  set-local-rtc|set-ntp|set-time)
    exit 0
    ;;
  *)
    tz=$(readlink /etc/localtime 2>/dev/null | sed 's|.*/zoneinfo/||')
    [ -n "$tz" ] || tz=UTC
    echo "               Local time: stub"
    echo "                Time zone: $tz ($tz, +0000)"
    echo "System clock synchronized: yes"
    echo "              NTP service: active"
    echo "          RTC in local TZ: no"
    ;;
esac
