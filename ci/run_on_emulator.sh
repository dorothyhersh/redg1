#!/usr/bin/env bash
set -u
mkdir -p artifacts

adb wait-for-device
adb root || true
sleep 3
adb wait-for-device

# Match the screen size the script's fallback tap position was measured on
adb shell wm size 720x1600
adb shell wm density 320

# Skip Chrome first-run / default-browser prompts
adb shell "echo 'chrome --disable-fre --no-default-browser-check --no-first-run' > /data/local/tmp/chrome-command-line"
adb shell chmod 755 /data/local/tmp/chrome-command-line

# Wake and unlock
adb shell input keyevent KEYCODE_WAKEUP
adb shell wm dismiss-keyguard
sleep 2

adb devices
adb shell pm list packages | grep -E "chrome|googlequicksearchbox" || true

export MAX_ATTEMPTS=$(( ${TARGET_LINKS:-5} * 3 ))
echo "QUERY=$QUERY  TARGET_LINKS=$TARGET_LINKS  MAX_ATTEMPTS=$MAX_ATTEMPTS"
# Run the script; keep going on failure so logs are still saved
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
