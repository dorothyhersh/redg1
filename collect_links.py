import os
import re
import subprocess
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

OUTPUT_FILE = Path("links.txt")

QUERY = os.environ.get("QUERY", "fast.com")                  # the single site to share
TARGET_LINKS = int(os.environ.get("TARGET_LINKS", "5"))      # how many links to collect
MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS", "15"))     # give up after this many tries
MAX_DUPLICATE_STREAK = 3                                     # stop if Google keeps returning the same link

PACKAGE = "com.google.android.googlequicksearchbox"

WAIT_AFTER_SEARCH = 6    # results page load
WAIT_AFTER_OPEN = 6      # site page load
UI_RETRIES = 3
UI_RETRY_DELAY = 1.5

# Fallback position of the Share icon in a custom-tab toolbar, as a fraction
# of the screen (from your screenshot: x=464/720, y=135/1600).
SHARE_ICON_RATIO = (0.645, 0.084)

# English + Urdu labels
SHARE_PATTERNS = [r"^share$", r"^share link$", r"^share\b", r"اشتراک"]
MENU_PATTERNS = [r"^more options$", r"^more$", r"^menu$", r"^customize and control"]
COPY_PATTERNS = [r"^copy$", r"^copy link$", r"^copy url$", r"^copy to clipboard$",
                 r"^copy\b", r"کاپی"]

USE_PACKAGE = False  # set in main() after checking the phone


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


def open_url(url):
    """Open a URL in the Google app if present, otherwise the default browser."""
    cmd = ["shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", url]
    if USE_PACKAGE:
        cmd += ["-p", PACKAGE]
    result = adb(*cmd)
    output = (result.stdout or "") + (result.stderr or "")
    print(output.strip(), flush=True)
    if start_failed(output) and USE_PACKAGE:
        print("[!] Google app couldn't open it, using default browser...", flush=True)
        result = adb("shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", url)
        output = (result.stdout or "") + (result.stderr or "")
        print(output.strip(), flush=True)
    return not start_failed(output)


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


def find_result_node(root, query, min_y=300):
    """First on-screen node containing the query text, below the search bar."""
    q = query.lower()
    for label, desc, b in labelled_nodes(root):
        if b[1] >= min_y and (q in label.lower() or q in desc.lower()):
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


# --------------------------------------------------------------------------
# Steps
# --------------------------------------------------------------------------
def open_result(query):
    """From the results page, open the site."""
    for _ in range(UI_RETRIES):
        b = find_result_node(dump_ui(), query)
        if b:
            tap_bounds(b)
            print("[+] Tapped search result", flush=True)
            time.sleep(WAIT_AFTER_OPEN)
            return True
        time.sleep(UI_RETRY_DELAY)

    debug_screen("results page")

    # Fallback for domain-style queries: open the site directly
    if "." in query and " " not in query:
        print("[!] Result not found, opening the site directly...", flush=True)
        if open_url("https://" + query):
            time.sleep(WAIT_AFTER_OPEN)
            return True
    return False


def tap_share():
    root = dump_ui()

    # 1) Share icon found by its label
    b = find_node(root, SHARE_PATTERNS)
    if b:
        tap_bounds(b)
        print("[+] Tapped: Share icon", flush=True)
        return True

    # 2) Share inside the three-dot menu (normal browser)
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
def search_and_copy(query):
    print(f"\n[+] Searching: {query}", flush=True)

    search_url = "https://www.google.com/search?q=" + urllib.parse.quote_plus(query)

    if not open_url(search_url):
        print("[-] Search launch failed.", flush=True)
        return None
    time.sleep(WAIT_AFTER_SEARCH)

    # Step 1: open the site from the results, unless the page with the
    # Share icon is already showing (Chrome often opens the site directly)
    if find_node(dump_ui(), SHARE_PATTERNS):
        print("[+] Site page already open, Share icon visible.", flush=True)
    elif not open_result(query):
        print("[-] Could not open the search result.", flush=True)
        return None

    # Step 2: tap the Share icon
    tap_share()
    time.sleep(1.5)

    # Step 3: read the text shown in the share sheet
    preview = read_share_text()

    # Step 4: tap Copy in the share sheet
    if not tap_copy():
        print("[-] Could not find the Copy button.", flush=True)
        press_back()
        return clean_share_text(preview)

    time.sleep(1)

    # Prefer what is really on the clipboard; fall back to the sheet text
    clip = clean_share_text(get_clipboard())
    if clip:
        return clip
    return clean_share_text(preview)


def main():
    global USE_PACKAGE

    print("=" * 45)
    print(" GOOGLE SEARCH AUTOMATION (SHARE -> COPY)")
    print("=" * 45, flush=True)
    print(f"[+] QUERY={QUERY}  TARGET_LINKS={TARGET_LINKS}  MAX_ATTEMPTS={MAX_ATTEMPTS}", flush=True)

    check_device()

    USE_PACKAGE = package_installed(PACKAGE)
    print("[+] Google app found." if USE_PACKAGE
          else "[!] Google app not installed, using default browser.", flush=True)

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

        link = search_and_copy(QUERY)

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

        # close the site page and results page before the next attempt
        press_back(2)
        time.sleep(2)

    print(f"\n[+] Collected {new_links} new link(s) in {attempts} attempt(s).", flush=True)

    print("\n[+] COMPLETED!", flush=True)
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
