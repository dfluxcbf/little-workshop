#!/usr/bin/env python3
"""Check a running URL against the Android PWA installability basics.
Usage: check_installable.py https://machine.tailnet.ts.net
Needs only the standard library. Exit code 1 if any check fails."""
import json, re, sys, urllib.error, urllib.parse, urllib.request

base = (sys.argv[1] if len(sys.argv) > 1 else "").rstrip("/")
if not base:
    sys.exit(__doc__)
failures = 0


def get(path):
    try:
        with urllib.request.urlopen(urllib.parse.urljoin(base + "/", path.lstrip("/") if not path.startswith("http") else path), timeout=10) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {}, b""
    except OSError as e:
        return 0, {}, str(e).encode()


def check(ok, what, hint=""):
    global failures
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  -> {hint}"))
    failures += not ok


check(base.startswith("https://") or "://localhost" in base or "://127.0.0.1" in base,
      "served over HTTPS (or localhost)", "use tailscale serve --https")
status, _, body = get("/")
html = body.decode("utf-8", "replace")
check(status == 200, "home page answers 200", f"got {status}")
check("viewport-fit=cover" in html and "width=device-width" in html, "mobile viewport meta", "see head-snippet.html")
m = re.search(r'<link[^>]+rel=["\']manifest["\'][^>]*href=["\']([^"\']+)', html)
check(bool(m), "page links a manifest", "add <link rel=manifest>")
if m:
    status, _, raw = get(m.group(1))
    try:
        man = json.loads(raw)
    except ValueError:
        man = {}
    check(status == 200 and bool(man), "manifest loads as JSON", f"{m.group(1)} -> {status}")
    check(man.get("display") in ("standalone", "fullscreen"), "display is standalone (no URL bar)", f"is {man.get('display')!r}")
    check(bool(man.get("start_url")) and bool(man.get("name") or man.get("short_name")), "start_url and name set")
    icons = man.get("icons", [])
    have = {(i.get("sizes"), i.get("purpose", "any")) for i in icons}
    check(("192x192", "any") in have and ("512x512", "any") in have, "192 and 512 'any' icons")
    check(("512x512", "maskable") in have or ("192x192", "maskable") in have, "a maskable icon")
    for i in icons:
        s, h, _ = get(urllib.parse.urljoin(base + "/", i["src"]))
        check(s == 200 and h.get("content-type", "").startswith("image/"), f"icon {i['src']}", f"-> {s}")
status, h, body = get("/sw.js")
check(status == 200 and "javascript" in h.get("content-type", ""), "/sw.js served as JavaScript at the root", f"-> {status}")
check(b"fetch" in body, "service worker has a fetch handler")
check(h.get("service-worker-allowed") == "/" or status == 200, "service worker scope", "send Service-Worker-Allowed: /")
check("serviceWorker" in html and "/sw.js" in html, "page registers the service worker")
status, _, _ = get("/offline")
check(status == 200, "/offline page exists", f"-> {status}")
sys.exit(1 if failures else 0)
