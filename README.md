# Wire

A tiny end-to-end encrypted terminal messenger. Type `wire chat mira` and talk.

- **Anyone can pair**: one shared relay can serve thousands of independent two-person chats. No server SSH needed — run `wire pair mira` on your laptop, send Mira the `wire join wire2:...` code, and start chatting.
- **Multiple contacts**: chat with `wire chat mira`, `wire chat sam`, etc. Each contact gets isolated history and photos.
- **Private**: text and photos are end-to-end encrypted with libsodium (PyNaCl `Box`: X25519 + XSalsa20-Poly1305). The relay only ever sees ciphertext and stores **nothing** on disk.
- **Zero-DB relay**: rooms are derived cryptographically from the two participants' token hashes, so the relay needs no database and survives container restarts without breaking existing pairings.

```
mira  ● online   relay: connected   key: verified ✓
23:26  you   hello mira ✓
23:26  mira  hi arjun! (arrived while you were typing)
23:26  you   [photo] my test photo.png · 293.0 KB · delivered
 half-typed reply…
Enter send · Tab switch focus · ↑/↓ scroll transcript · /photo <path> · /verify · /help · /quit
```

## 1. Install (on any laptop)

Requires Python 3.11+.

**Option A — Global CLI via `pipx` or `uv` (recommended for everyday users):**
```bash
pipx install git+https://github.com/arjundileep672-blip/wire.git
# or with uv:
uv tool install git+https://github.com/arjundileep672-blip/wire.git
```

**Option B — From a local clone:**
```bat
cd wire
python -m venv .venv
.venv\Scripts\activate            :: PowerShell: .\wire ...  |  macOS/Linux: source .venv/bin/activate
pip install -e .                  :: use -e ".[dev]" to also install pytest
```

*(Note: on Windows with Smart App Control enabled, use the included `wire.cmd` shim or `python -m wire ...` if unsigned `.exe` shims are blocked.)*

---

## 2. Chat with anyone across different networks

### Step A — Deploy one shared relay once (free, ~2 minutes)

Anyone can host a shared Wire relay that serves all users:

- **Render.com (free tier with automatic `wss://` TLS)**: Push this repo to GitHub → **New + → Blueprint** on Render → select the repo. Render reads [`render.yaml`](render.yaml) and gives you `wss://wire-relay-xxxx.onrender.com`.
- **Fly.io**: Run `fly launch --copy-config` (uses [`fly.toml`](fly.toml) + [`Dockerfile`](Dockerfile)) → gives you `wss://<app>.fly.dev`.
- **Any VPS with Docker or Caddy**:
  ```bash
  docker build -t wire-relay . && docker run -d -p 127.0.0.1:8765:8765 wire-relay
  ```
  With a 3-line `Caddyfile` (`wire.example.com { reverse_proxy 127.0.0.1:8765 }`) for automatic HTTPS/`wss://`.

> **Tip for project maintainers:** If you want everyone who installs your fork to connect to your hosted relay automatically with zero flags, set `PUBLIC_RELAY_URL = "wss://your-relay..."` in [`wire/profile.py`](wire/profile.py).

### Step B — Pair from your own terminals (no server access needed)

**On your laptop:**
```bash
wire config --relay wss://your-relay.onrender.com --name arjun   # once
wire pair mira
```
Wire creates two separate 256-bit tokens (keeping only yours) and prints an invite command for Mira:
```text
wire join wire2:eyJyZWxheSI6...
```

**On Mira's laptop** (send her that line privately):
```bash
wire join wire2:eyJyZWxheSI6...
wire chat arjun
```

**On your laptop:**
```bash
wire chat mira
```

Want to chat with someone else too? Just run `wire pair sam`, send Sam his invite, and switch anytime with `wire chat sam` (`wire contacts` lists everyone).

### Step C — Verify keys once

Both of you type `/verify`, compare the 60-digit safety number on a quick phone call or in person, and type `/verify confirm`. If a verified contact's key ever changes, Wire **pauses sending** and shows the old and new fingerprints until you re-verify.

---

## 3. Local 3-command demo (one computer)

```bat
wire relay --dev                  :: terminal 1: local relay + demo profiles "arjun" and "mira"
wire --profile arjun chat mira    :: terminal 2 (PowerShell: .\wire --profile arjun chat mira)
wire --profile mira chat arjun    :: terminal 3 (PowerShell: .\wire --profile mira chat arjun)
```

---

## Using the app

| Key / command | What it does |
|---|---|
| `Enter` | send |
| `Tab` | move focus between the input and the transcript |
| `↑` / `↓`, `PgUp` / `PgDn`, `Home` / `End` | scroll the transcript (when it has focus) |
| `/photo <path>` | send a JPEG/PNG up to 5 MB (spaces in the path are fine; quotes optional) |
| `/open` | open the most recent photo in your default image viewer |
| `/verify`, `/verify confirm` | show and confirm safety numbers |
| `/help`, `/quit` (or `Ctrl+Q`) | help, exit |

- The header distinguishes **relay** (`connected` / `reconnecting…`) from **contact presence** (`● online` / `○ offline`).
- Outgoing messages show `pending` (waiting for contact), `sending…`, or `✓` / `delivered` (recipient saved it and returned an encrypted receipt).
- Incoming messages never disturb your draft text, cursor position, or input focus. When scrolled up, a `↓ N new messages` banner appears instead of yanking your scroll position.

---

## Where your data lives

| OS | Folder |
|---|---|
| Windows | `%LOCALAPPDATA%\wire\profiles\<profile>\` |
| macOS | `~/Library/Application Support/wire/profiles\<profile>\` |
| Linux | `~/.local/share/wire/profiles\<profile>\` |

The profile is `default` unless you pass `--profile NAME` (override root with `WIRE_HOME`).

```text
profiles/<profile>/
  config.json                 display name, default relay, paired contacts & public keys
  identity.key                your private key (unencrypted; readable by your OS user)
  contacts/<contact>/
    history.db                SQLite chat history with this contact
    photos/                   received photos (<id>-<cleaned-name>.jpg/png) + photos/sent/
```

The relay stores **no files at all** — rooms exist only in RAM while at least one participant is connected, and logs never contain message bodies, photos, tokens, hashes, names, or keys.

**Known limits**: no per-message forward secrecy (a stolen `identity.key` could decrypt previously captured traffic); `identity.key` and `history.db` are stored unencrypted on disk; photos transfer as a single encrypted frame (up to 5 MB, no percentage bar).

## Tests

```bash
pip install -e ".[dev]"
pytest                          # unit, multi-room relay, disconnect, security & UI tests
python scripts/demo_check.py    # runs `wire relay --dev` + two clients end to end
```
