import re
import shlex
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

OUTPUT_FILE = Path("links.txt")
DEBUG_DIR = Path("debug")

QUERY = "fast.com"
TARGET_LINKS = 15
MAX_ATTEMPTS = 18
MAX_FAIL_STREAK = 3
MAX_DUPLICATE_STREAK = 4

PACKAGE = "com.google.android.googlequicksearchbox"

SHARE_PATTERNS = [r"^share$", r"^share link$", r"^share\b", r"اشتراک"]
MENU_PATTERNS = [r"^more options$", r"^more$", r"^menu$"]


def adb(*args, timeout=60):
    return subprocess.run(["adb", *args], capture_output=True, text=True,
                          errors="replace", timeout=timeout)


def read_ui():
    try:
        out = adb("exec-out", "uiautomator", "dump", "/dev/tty").stdout or ""
        start, end = out.find("<?xml"), out.rfind("</hierarchy>")
        if start == -1 or end == -1:
            return None
        return ET.fromstring(out[start:end + len("</hierarchy>")])
    except (subprocess.TimeoutExpired, ET.ParseError):
        return None


def labelled_nodes(root):
    nodes = []
    if root is None:
        return nodes
    for node in root.iter("node"):
        text = (node.get("text") or "").strip()
        desc = (node.get("content-desc") or "").strip()
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds") or "")
        if (text or desc) and m:
            nodes.append((text, desc, tuple(map(int, m.groups()))))
    return nodes


def find_node(root, patterns):
    nodes = labelled_nodes(root)
    for pattern in patterns:
        rx = re.compile(pattern, re.IGNORECASE)
        for text, desc, bounds in nodes:
            if rx.search(text) or rx.search(desc):
                return bounds
    return None


def tap(bounds):
    x, y = (bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2
    adb("shell", "input", "tap", str(x), str(y))


def dump_ui():
    """Read the screen, dismissing any 'isn't responding' popup first."""
    for _ in range(6):
        root = read_ui()
        if not find_node(root, [r"isn't responding"]):
            return root
        print("[!] ANR popup, tapping Wait", flush=True)
        button = find_node(root, [r"^wait$"])
        if button:
            tap(button)
        time.sleep(5)
    return None


def wait_for(finder, tries=8, delay=2):
    for _ in range(tries):
        found = finder(dump_ui())
        if found:
            return found
        time.sleep(delay)
    return None


def save_debug(name):
    DEBUG_DIR.mkdir(exist_ok=True)
    png = subprocess.run(["adb", "exec-out", "screencap", "-p"],
                         capture_output=True, timeout=60).stdout
    (DEBUG_DIR / f"{name}.png").write_bytes(png)
    root = read_ui()
    if root is not None:
        ET.ElementTree(root).write(DEBUG_DIR / f"{name}.xml", encoding="utf-8")
    for text, desc, bounds in labelled_nodes(root)[:40]:
        print(f"[debug]   text={text[:60]!r} desc={desc[:60]!r} {bounds}", flush=True)


def search(query):
    # force-stop gives every attempt a clean start
    adb("shell", "am", "force-stop", PACKAGE)
    r = adb("shell", "am", "start", "-W",
            "-a", "android.intent.action.WEB_SEARCH",
            "-p", PACKAGE, "--es", "query", shlex.quote(query))
    output = (r.stdout or "") + (r.stderr or "")
    print(output.strip(), flush=True)
    return "Error" not in output and "Exception" not in output


def find_result(root):
    for text, desc, bounds in labelled_nodes(root):
        # y >= 300 skips the search box
        if bounds[1] >= 300 and QUERY in f"{text} {desc}".lower():
            return bounds
    return None


def open_share_sheet():
    button = wait_for(lambda root: find_node(root, SHARE_PATTERNS))
    if not button:
        menu = find_node(dump_ui(), MENU_PATTERNS)
        if menu:
            tap(menu)
            button = wait_for(lambda root: find_node(root, SHARE_PATTERNS), tries=3)
    if button:
        tap(button)
        return True
    return False


def find_url(root):
    for text, desc, _ in labelled_nodes(root):
        m = re.search(r"https?://\S+", f"{text} {desc}")
        if m and "…" not in m.group(0) and "..." not in m.group(0):
            return m.group(0)
    return None


def collect_one(attempt):
    if not search(QUERY):
        print("[-] Search did not launch", flush=True)
        return None
    time.sleep(8)

    result = wait_for(find_result)
    if not result:
        print("[-] Search result not found", flush=True)
        save_debug(f"{attempt}_results")
        return None
    tap(result)
    time.sleep(10)

    if not open_share_sheet():
        print("[-] Share button not found", flush=True)
        save_debug(f"{attempt}_page")
        return None

    # The Android share sheet previews the link, so no clipboard is needed
    url = wait_for(find_url, tries=5)
    if not url or "share.google/" not in url:
        print(f"[-] No share.google link in share sheet (saw: {url})", flush=True)
        save_debug(f"{attempt}_sheet")
        return None
    return url


def main():
    info = adb("shell", "dumpsys", "package", PACKAGE).stdout or ""
    version = re.search(r"versionName=(\S+)", info)
    if not version:
        sys.exit("[ERROR] Google app not found")
    print("[+] Google app version:", version.group(1), flush=True)

    saved = set(OUTPUT_FILE.read_text().splitlines()) if OUTPUT_FILE.exists() else set()
    new = fails = dups = 0

    for attempt in range(1, MAX_ATTEMPTS + 1):
        print(f"\n===== ATTEMPT {attempt} ({new}/{TARGET_LINKS}) =====", flush=True)
        try:
            link = collect_one(attempt)
        except subprocess.TimeoutExpired:
            print("[-] adb timed out", flush=True)
            link = None

        if not link:
            fails += 1
        elif link in saved:
            fails, dups = 0, dups + 1
            print("[!] Duplicate:", link, flush=True)
        else:
            fails = dups = 0
            new += 1
            saved.add(link)
            with OUTPUT_FILE.open("a") as f:
                f.write(link + "\n")
            print("[+] Saved:", link, flush=True)

        if new >= TARGET_LINKS or fails >= MAX_FAIL_STREAK or dups >= MAX_DUPLICATE_STREAK:
            break

    print(f"\n[+] Collected {new} new link(s)", flush=True)
    if not new:
        sys.exit(1)


if __name__ == "__main__":
    main()
