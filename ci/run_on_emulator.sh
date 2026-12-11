#!/usr/bin/env bash
set -u
mkdir -p artifacts

adb wait-for-device
adb root || true
sleep 3
adb wait-for-device

# Wait until Android has fully booted
until [ "$(adb shell getprop sys.boot_completed | tr -d '\r')" = "1" ]; do
  sleep 2
done

# Suppress "app isn't responding" / crash dialogs that would block taps
adb shell settings put global hide_error_dialogs 1

# Match the screen size the script's fallback tap position was measured on
adb shell wm size 720x1600
adb shell wm density 320

# Skip Chrome first-run / default-browser prompts
adb shell "echo 'chrome --disable-fre --no-default-browser-check --no-first-run' > /data/local/tmp/chrome-command-line"
adb shell chmod 755 /data/local/tmp/chrome-command-line

# Let the launcher and system apps settle after boot
sleep 30

# If an "isn't responding" dialog is still showing, tap "Wait" (a few tries)
for i in 1 2 3 4; do
  adb shell uiautomator dump /sdcard/anr.xml > /dev/null 2>&1
  if adb shell cat /sdcard/anr.xml 2>/dev/null | grep -qi "responding"; then
    echo "ANR dialog detected, tapping Wait"
    adb shell input tap 360 968
    sleep 5
  else
    break
  fi
done

# Wake and unlock
adb shell input keyevent KEYCODE_WAKEUP
adb shell wm dismiss-keyguard
adb shell input keyevent KEYCODE_HOME
sleep 2

adb devices
adb shell pm list packages | grep -E "chrome|googlequicksearchbox" || true

export MAX_ATTEMPTS=$(( ${TARGET_LINKS:-5} * 3 ))
echo "QUERY=$QUERY  TARGET_LINKS=$TARGET_LINKS  MAX_ATTEMPTS=$MAX_ATTEMPTS"

echo "Files in repo:" | tee artifacts/run.log
ls -la | tee -a artifacts/run.log

SCRIPT=$(find . -maxdepth 3 -name "collect_links.py" | head -1)
if [ -z "$SCRIPT" ]; then
  echo "ERROR: collect_links.py not found in the repo" | tee -a artifacts/run.log
else
  echo "Running $SCRIPT" | tee -a artifacts/run.log
  python3 -u "$SCRIPT" 2>&1 | tee -a artifacts/run.log
fi

adb exec-out screencap -p > artifacts/final.png || true
adb logcat -d > artifacts/logcat.txt || true

exit 0
