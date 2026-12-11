import os
import re
import shlex
import subprocess
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

OUTPUT_FILE = Path("links.txt")

_raw_query = os.environ.get("QUERY", "https://fast.com").strip()
URL = _raw_query if _raw_query.startswith("http") else "https://" + _raw_query
HOST = urllib.parse.urlparse(URL).netloc

TARGET_LINKS = int(os.environ.get("TARGET_LINKS", "5"))      # how many links to collect
MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS", "15"))     # give up after this many tries
MAX_DUPLICATE_STREAK = 3                                     # stop if Google keeps returning the same link

PACKAGE = "com.google.android.googlequicksearchbox"

WAIT_AFTER_OPEN = 8      # site page load
UI_RETRIES = 3
UI_RETRY_DELAY = 1.5

# Fallback position of the Share icon in a custom-tab toolbar, as a fraction
# of the screen (x=464/720, y=135/1600 on your phone).
SHARE_ICON_RATIO = (0.645, 0.084)

# English + Urdu labels
SHARE_PATTERNS = [r"^share$", r"^share link$", r"^share\b", r"اشتراک"]
MENU_PATTERNS = [r"^more options$", r"^more$", r"^menu$", r"^customize and control"]
COPY_PATTERNS = [r"^copy$", r"^copy link$", r"^copy url$", r"^copy to clipboard$",
                 r"^copy\b", r"کاپی"]
# First-run / permission prompts to dismiss (order matters: refusals first)
DISMISS_PATTERNS = [r"^no thanks$", r"^no, thanks$", r"^not now$", r"^skip$",
                    r"^got it$", r"^dismiss$", r"^i agree$", r"^accept all$"]


# --------------------------------------------------------------------------
# ADB helpers
# --------------------------------------------------------------------------
def adb(*args, timeout=25):
    return subprocess.run(
        ["adb", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def check_device():
    result = adb("devices")
    devices = [
        line.split()[0]
        for line in result.stdout.splitlines()
        if len(line.split()) >= 2 and line.split()[1] == "device"
    ]
    if not devices:
        raise RuntimeError("No connected Android device!")
    print("[+] Connected:", devices[0], flush=True)


def package_installed(package):
    result = adb("shell", "pm", "list", "packages", package)
    return f"package:{package}" in result.stdout


def screen_size():
    result = adb("shell", "wm", "size")
    m = re.search(r"(\d+)x(\d+)", result.stdout or "")
    return (int(m.group(1)), int(m.group(2))) if m else (720, 1600)


def start_failed(output):
    text = output.lower()
    return (
        "error" in text
        or "unable to resolve" in text
        or "exception" in text
        or "does not exist" in text
    )


def open_in_google_app(url):
    """Open the full URL inside the Google app only (never the browser)."""
    q = shlex.quote(url)
    attempts = [
        # Same as typing/pasting the URL into the Google app search bar
        f"am start -a android.intent.action.WEB_SEARCH -e query {q} -p {PACKAGE}",
        # Direct view intent handled by the Google app
        f"am start -a android.intent.action.VIEW -d {q} -p {PACKAGE}",
    ]
    for cmd in attempts:
        result = adb("shell", cmd)
        output = ((result.stdout or "") + (result.stderr or "")).strip()
        print(output, flush=True)
        if not start_failed(output):
            return True
    return False


def press_back(times=1):
    for _ in range(times):
        adb("shell", "input", "keyevent", "KEYCODE_BACK")
        time.sleep(0.8)


# --------------------------------------------------------------------------
# UI automation (uiautomator dump + input tap)
# --------------------------------------------------------------------------
def dump_ui():
    """Dump the screen as XML. Tries streaming to stdout first, then a file."""
    xml = ""
    try:
        r = adb("exec-out", "uiautomator", "dump", "/dev/tty")
        out = r.stdout or ""
        start, end = out.find("<?xml"), out.rfind("</hierarchy>")
        if start != -1 and end != -1:
            xml = out[start:end + len("</hierarchy>")]
    except subprocess.TimeoutExpired:
        pass

    if not xml:
        adb("shell", "uiautomator", "dump", "/sdcard/ui.xml")
        xml = (adb("shell", "cat", "/sdcard/ui.xml").stdout or "").strip()

    if not xml.startswith("<"):
        return None
    try:
        return ET.fromstring(xml)
    except ET.ParseError:
        return None


def parse_bounds(bounds):
    m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds or "")
    return tuple(map(int, m.groups())) if m else None


def labelled_nodes(root):
    nodes = []
    if root is None:
        return nodes
    for node in root.iter("node"):
        label = (node.get("text") or "").strip()
        desc = (node.get("content-desc") or "").strip()
        b = parse_bounds(node.get("bounds"))
        if (label or desc) and b:
            nodes.append((label, desc, b))
    return nodes


def debug_screen(where):
    """Print what is on screen so a failed step can be diagnosed."""
    root = dump_ui()
    nodes = labelled_nodes(root)
    print(f"[debug] {where}: {len(nodes)} labelled items on screen", flush=True)
    if root is None:
        print("[debug] uiautomator dump returned nothing (page busy or blocked)", flush=True)
    for label, desc, b in nodes[:40]:
        print(f"[debug]   text={label[:50]!r} desc={desc[:50]!r} bounds={b}", flush=True)


def find_node(root, patterns):
    nodes = labelled_nodes(root)
    for pattern in patterns:
        rx = re.compile(pattern, re.IGNORECASE)
        for label, desc, b in nodes:
            if rx.search(label) or rx.search(desc):
                return b
    return None


def tap_bounds(b):
    x, y = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
    adb("shell", "input", "tap", str(x), str(y))


def wait_and_tap(patterns, what):
    for _ in range(UI_RETRIES):
        b = find_node(dump_ui(), patterns)
        if b:
            tap_bounds(b)
            print(f"[+] Tapped: {what}", flush=True)
            return True
        time.sleep(UI_RETRY_DELAY)
    return False


def dismiss_prompts(rounds=3):
    """Tap away first-run / notification / consent prompts if present."""
    for _ in range(rounds):
        b = find_node(dump_ui(), DISMISS_PATTERNS)
        if not b:
            return
        tap_bounds(b)
        print("[+] Dismissed a prompt", flush=True)
        time.sleep(1.5)


# --------------------------------------------------------------------------
# Steps
# --------------------------------------------------------------------------
def tap_share():
    root = dump_ui()

    # 1) Share icon found by its label
    b = find_node(root, SHARE_PATTERNS)
    if b:
        tap_bounds(b)
        print("[+] Tapped: Share icon", flush=True)
        return True

    # 2) Share inside the three-dot menu
    menu = find_node(root, MENU_PATTERNS)
    if menu:
        tap_bounds(menu)
        print("[+] Opened menu", flush=True)
        time.sleep(1)
        if wait_and_tap(SHARE_PATTERNS, "Share (menu)"):
            return True
        debug_screen("menu")
        press_back()

    # 3) Fall back to the icon's screen position (custom-tab toolbar)
    debug_screen("page toolbar")
    w, h = screen_size()
    x, y = int(w * SHARE_ICON_RATIO[0]), int(h * SHARE_ICON_RATIO[1])
    adb("shell", "input", "tap", str(x), str(y))
    print(f"[+] Tapped Share icon by position ({x},{y})", flush=True)
    return True


def read_share_text():
    """Read the 'Title https://share.google/...' line from the open share sheet."""
    for _ in range(UI_RETRIES):
        for label, desc, _b in labelled_nodes(dump_ui()):
            for value in (label, desc):
                if "share.google/" in value:
                    print("[+] Share sheet text:", value, flush=True)
                    return value
        time.sleep(UI_RETRY_DELAY)
    return None


def clean_share_text(text):
    """Return only the https://share.google/... link (no title), or None."""
    if not text:
        return None
    m = re.search(r"https?://share\.google/\S+", text)
    if not m:
        return None
    link = m.group(0)
    if "…" in link or "..." in link:
        return None  # truncated by the share sheet, not usable
    return link


def tap_copy():
    if wait_and_tap(COPY_PATTERNS, "Copy"):
        return True
    debug_screen("share sheet")
    return False


# --------------------------------------------------------------------------
# Clipboard reading
# --------------------------------------------------------------------------
def clipboard_cmd():
    r = adb("shell", "cmd", "clipboard", "get-text")
    out = (r.stdout or "").strip()
    bad = ("unknown command", "no shell command", "exception", "error")
    if r.returncode == 0 and out and not any(w in out.lower() for w in bad):
        return out
    return None


def clipboard_clipper():
    """Needs the free 'Clipper' helper app (ca.zgrs.clipper)."""
    r = adb("shell", "am", "broadcast", "-a", "clipper.get")
    m = re.search(r'data="(.*)"', r.stdout or "")
    if m and m.group(1):
        return m.group(1).strip()
    return None


def get_clipboard():
    for name, fn in (("cmd clipboard", clipboard_cmd),
                     ("Clipper app", clipboard_clipper)):
        try:
            value = fn()
        except subprocess.TimeoutExpired:
            value = None
        if value:
            print(f"[+] Clipboard read via {name}", flush=True)
            return value
    return None


# --------------------------------------------------------------------------
# Main flow
# --------------------------------------------------------------------------
def share_once(url):
    print(f"\n[+] Opening in Google app: {url}", flush=True)

    # Start from a clean Google app each attempt
    adb("shell", "am", "force-stop", PACKAGE)
    time.sleep(1)

    # Step 1: open the full URL directly in the Google app
    if not open_in_google_app(url):
        print("[-] The Google app could not open the URL (no browser fallback).", flush=True)
        debug_screen("after failed launch")
        return None
    time.sleep(WAIT_AFTER_OPEN)

    # Step 2: clear any first-run / notification prompts
    dismiss_prompts()
    time.sleep(1)

    # Step 3: tap the Share icon
    tap_share()
    time.sleep(1.5)

    # Step 4: read the share-sheet text ("Title https://share.google/...")
    preview = read_share_text()

    # Step 5: tap Copy
    if not tap_copy():
        print("[-] Could not find the Copy button.", flush=True)
        press_back()
        return clean_share_text(preview)

    time.sleep(1)

    # Prefer the real clipboard; fall back to the share-sheet text
    clip = clean_share_text(get_clipboard())
    if clip:
        return clip
    return clean_share_text(preview)


def main():
    print("=" * 45)
    print(" GOOGLE APP SHARE -> COPY AUTOMATION")
    print("=" * 45, flush=True)
    print(f"[+] URL={URL}  TARGET_LINKS={TARGET_LINKS}  MAX_ATTEMPTS={MAX_ATTEMPTS}", flush=True)

    check_device()

    if not package_installed(PACKAGE):
        raise RuntimeError("Google app is not installed on this device.")
    print("[+] Google app found.", flush=True)

    saved = set()
    if OUTPUT_FILE.exists():
        saved.update(OUTPUT_FILE.read_text().splitlines())

    new_links = 0
    attempts = 0
    dup_streak = 0

    while new_links < TARGET_LINKS and attempts < MAX_ATTEMPTS:
        attempts += 1
        print(f"\n========== ATTEMPT {attempts} "
              f"({new_links}/{TARGET_LINKS} links saved) ==========", flush=True)

        link = share_once(URL)

        if not link:
            print("[!] No copied link captured.", flush=True)
        elif link in saved:
            dup_streak += 1
            print(f"[!] Same link as before, skipping: {link}", flush=True)
        else:
            with OUTPUT_FILE.open("a") as file:
                file.write(link + "\n")
            saved.add(link)
            new_links += 1
            dup_streak = 0
            print(f"[+] Link {new_links}/{TARGET_LINKS} saved: {link}", flush=True)

        if dup_streak >= MAX_DUPLICATE_STREAK:
            print("[!] Google keeps returning the same share link for this page, "
                  "stopping.", flush=True)
            break

        press_back(2)
        time.sleep(2)

    print(f"\n[+] Collected {new_links} new link(s) in {attempts} attempt(s).", flush=True)
    print("\n[+] COMPLETED!")
    print("[+] File:", OUTPUT_FILE.resolve())


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[!] Stopped.")
    except subprocess.TimeoutExpired:
        print("\n[ERROR] adb command timed out. Check the device connection.")
    except Exception as error:
        print("\n[ERROR]", repr(error))
