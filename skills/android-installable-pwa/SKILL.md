---
name: android-installable-pwa
description: Make a web page installable as an Android app (Chrome "Install app", standalone window with no URL bar, home-screen icon, offline page). Use when asked to make a web app installable, a PWA, "add to home screen", app-like on the phone, or to fix an app that won't offer install or still shows a URL bar. Pairs with tailscale-deploy (which supplies the HTTPS it needs).
---

# Installable Android web app (PWA)

Distilled from little-workshop's Dashboard. Self-contained.

## What makes Chrome on Android offer "Install app"

1. **Secure context**: served over HTTPS (or localhost). Over Tailscale this is `tailscale serve --https` (skill `tailscale-deploy`). Plain `http://machine:port` will not install.
2. **Web app manifest** linked from every page, with `name`/`short_name`, `start_url`, `scope`, **`display: "standalone"`** (this is what removes the URL bar), colours, and icons: 192 and 512 px PNG, `purpose: any`, plus **maskable** 192/512.
3. **A service worker** registered, with a `fetch` handler, served **from the root path** (`/sw.js`) so its scope covers the whole app. Serve it with `Service-Worker-Allowed: /` and `Cache-Control: no-cache`.
4. A viewport meta tag for phones.

Templates for all of it are in `templates/`; copy and fill the `{{PLACEHOLDERS}}`:

| File | Goes to | Notes |
|---|---|---|
| `manifest.webmanifest` | `/static/manifest.webmanifest` | name, colours, icon paths |
| `sw.js` | **served at `/sw.js`** (a route, not under `/static/`) | bump `SHELL` version when icons/CSS shell change |
| `offline.html` | route `/offline` | shown when navigation fails; tell the user to check Tailscale is connected |
| `head-snippet.html` | inside `<head>` of every page | manifest link, theme colour, viewport, icons, SW registration |
| `install-button.html` | anywhere in the page | optional in-page "Install" button |
| `check_installable.py` | run | verifies a running URL against the list above |

## Steps

1. Make the icons: square PNGs `icon-192.png`, `icon-512.png`, `icon-192-maskable.png`, `icon-512-maskable.png`, `apple-touch-icon.png` (180), `favicon-64.png`. **The artwork must fill the whole canvas with the background colour**; a regression here left most icons white. For maskable icons keep the logo inside the central ~80% (the OS crops the edge).
2. Add the manifest, head snippet and offline page; add the service worker **route at the root** (e.g. FastAPI: return the file with media type `application/javascript` and the two headers above; Express: `res.set(...).sendFile`). A static dir mounted at `/static` cannot serve a worker with root scope without the `Service-Worker-Allowed` header, so a root route is simpler.
3. Make the layout phone-first: `viewport-fit=cover`; pad fixed bars with `env(safe-area-inset-bottom)`; tables collapse to labelled cards below ~680 px; a bottom tab bar on narrow screens. Check at **390x844**.
4. Deploy over HTTPS (`tailscale-deploy`).
5. Run `python3 check_installable.py https://<machine>.<tailnet>.ts.net`; fix anything it flags.
6. On the phone (Tailscale connected): open the URL in Chrome, menu → **Install app** (or **Add to Home screen**). It opens in its own window with no URL bar. The templates' optional install button triggers the same prompt from the page itself (`beforeinstallprompt`; Chrome only, hidden once installed).

## Service worker policy (keep this)

- Cache **only the static shell** (CSS, icon, `/offline`). **Never cache pages**: they are live state, and a stale copy is worse than an honest offline page.
- Navigations: `fetch(req)` and on failure `caches.match('/offline')`.
- Static assets are requested with a `?v=<hash>` cache-buster, so an exact cache hit only happens after that version was fetched. On a flaky network fall back to any cached copy of the same file with `ignoreSearch: true`, otherwise the page renders unstyled.
- Non-GET and cross-origin requests: pass through untouched.
- Bump the `SHELL` cache name whenever the icons or cached shell change; `activate` deletes other caches.

## Tests worth keeping

- Manifest parses, `display == "standalone"`, `start_url == "/"`, has 192/512 `any` and 512 `maskable` icons, and every icon URL returns 200.
- Pages contain `rel="manifest"` and `viewport-fit=cover`.
- `/sw.js` returns 200, a JavaScript content type, `service-worker-allowed: /`, and contains `fetch`.
- `/offline` renders.
- Each icon's four corners are the dark ground colour (Pillow), so none is left white/transparent.

## Gotchas

- No install offer: check HTTPS first, then DevTools → Application → Manifest (remote debugging over USB) for the unmet criterion; `check_installable.py` covers the common ones.
- Still has a URL bar: it was opened as a normal tab, or `display` is `browser`/`minimal-ui`. Install it and launch from the home-screen icon.
- Changed icon/name not showing on the phone: Android updates the installed app lazily; uninstall and reinstall to see it at once (general behaviour, not from the repo).
- iOS is separate: `apple-mobile-web-app-capable`, `apple-touch-icon` and Safari's "Add to Home Screen" (the head snippet includes them). Not the target here.
