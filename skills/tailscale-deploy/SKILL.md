---
name: tailscale-deploy
description: Deploy a web app or small server on your own machine and reach it privately over Tailscale (HTTPS, tailnet-only, never public). Use when asked to deploy, host, expose, restart, roll back or stop a web app/server, or to make it reachable from a phone or another device. Pairs with android-installable-pwa.
---

# Deploy a web app over Tailscale

Distilled from little-workshop's Deployment pillar. Self-contained: no little-workshop needed.

## The model

- The app listens on **127.0.0.1:PORT only**, with **no built-in auth**. Tailscale network identity is the access control: only devices on your tailnet reach it.
- `tailscale serve` puts HTTPS in front of it: `https://<machine>.<tailnet>.ts.net`.
- **Never `tailscale funnel`** (public internet) and never bind `0.0.0.0` for this. If something must be public, that is a different design.
- HTTPS matters beyond privacy: browsers only offer "install app" and service workers on a secure context (see `android-installable-pwa`).
- The app itself holds no TLS or auth code. Keep it that way.

## One-time prerequisites

1. Tailscale installed and logged in on the host (`tailscale status`) and on every client device (phone included, connected).
2. In the Tailscale admin console: **MagicDNS on** and **HTTPS certificates enabled**. Without this `tailscale serve --https` fails or has no cert.
3. Optional but usual on a personal machine: `loginctl enable-linger $USER`, so `systemd --user` units keep running after logout/reboot. (General practice, not from the repo.)

## Commands

```bash
tailscale serve --bg --https=443 http://127.0.0.1:8765   # expose (persists across tailscaled restarts)
tailscale serve status                                   # what is mapped
tailscale serve --https=443 off                          # tear down
```

- Several apps on one host: give each its own HTTPS port (serve allows 443, 8443, 10000), or use a Tailscale Service: `tailscale serve --service=svc:NAME --bg --https=443 http://127.0.0.1:PORT` (off with the same flags plus `off`).
- "Is it exposed?" = `tailscale serve status` contains `127.0.0.1:PORT`. Report it as mapped / not mapped.
- If `tailscale` is not installed, say so; do not fail the deploy of the app itself. A failed `serve` is a warning, not a rollback reason.
- Tell the user the phone needs Tailscale connected; an unreachable app on a phone is almost always that. (Your offline page should say so too.)

## Running the server

Run it as a **transient `systemd --user` unit** so it restarts on crash and has a name to stop:

```bash
systemd-run --user --collect --unit=myapp \
  --property=Restart=on-failure --property=RestartSec=1 \
  --working-directory=/path/to/build --setenv=PATH="$HOME/.local/bin:$PATH" \
  -- bash -c "myapp serve --port 8765"
```

`--setenv=PATH` with `~/.local/bin` prepended is needed: a bare `systemd-run --user` does not inherit the shell PATH.

## Deploy sequence (build before stop)

A bad build must never take a healthy running version down.

1. **Build and install in a throwaway git worktree**, not the working checkout: `git worktree add --detach /tmp/myapp-deploy <commit>`, then run the project's install/build there. If install fails, stop here; the old version is untouched. Remove the worktree.
2. Only after success: **stop the old one** (below), then **launch the new one** (above) from the built location.
3. **Wait until the port listens** (poll, ~1 s interval, a ready timeout such as 60-180 s). If it never listens, report failure with the unit name.
4. **Health check** (optional but worth it): GET a URL, success is status < 400, or just a connectable port. Poll to a timeout (e.g. 60 s every 2 s).
5. **Expose** with `tailscale serve` (idempotent; fine to re-run).
6. **Rollback**: remember the last commit that passed the health check. If the new one fails its health check, redeploy that commit at once and report that the deploy failed and was rolled back. With no confirmed commit yet, leave the new version running and report failure.

## Stopping (defence in depth)

1. `systemctl --user stop myapp`, then `systemctl --user reset-failed myapp`.
2. Anything still matching the server's command line (`pgrep -f 'myapp serve'`): `pkill -TERM -f ...`, wait up to ~30 s, then `pkill -KILL -f ...`.
3. Confirm the **port is actually free** before starting the new one.
4. On a real stop (not a redeploy), also `tailscale serve --https=443 off`. During a redeploy leave the mapping in place.

## Pitfalls

- **Do not stop the thing you are connected through.** A server that publishes the tailnet route or hosts your session must not be stopped by its own deploy; redeploy it from an independent detached unit (`systemd-run --user` with its own unit name) or leave it to be restarted by hand.
- A server may be managed by something else (own unit): report status, never stop or redeploy it.
- Do not commit secrets, `.env`, tokens. The server needs none for Tailscale.
- Don't put the unit on a port in use by something else: check `ss -ltn` first.

## Helper

`deploy.sh` in this folder implements the sequence above for the common case. Read it before use; it is small.

```bash
APP=myapp PORT=8765 COMMAND="myapp serve --port 8765" \
INSTALL="pip install ." HTTPS_PORT=443 \
  ./deploy.sh deploy [commit]   # default HEAD
./deploy.sh status | stop
```
Run it from inside the project's git checkout. Install commands run in the worktree; `COMMAND` runs from that worktree too, so the install must put what it needs there (venv, build output) or install globally (e.g. `pip install`, `pipx`, `bazel run //:install`).
