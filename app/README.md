# Prose — a native front door for the prose editor

A small macOS app that opens a piece of prose in the measurement editor. Four
ways in, one of them with no window at all:

| door | how |
| --- | --- |
| Finder | right-click a `.md`/`.txt` → **Open With → Prose**, or double-click once the association is set |
| menu bar | the Prose icon in the menu bar: recent documents, New from clipboard, Open file… |
| shortcut | **⌃⌥⌘V** anywhere — copies the clipboard into a new document and opens it in the browser |
| command line | `prose path/to/file.md`, `prose --text "…"`, or `prose.py open file.md` as before |

The app is a client of `serve.py`, not a replacement for it. It starts the server
if nothing is answering, leaves it running when the app quits, and says so when
the server it found belongs to a different checkout or is older than the code on
disk.

## Build

```sh
cd app
cargo test                       # 107 tests, no network, no server needed
cargo build --release
cargo install cargo-packager --locked   # once
cargo packager -c packager.toml --release --formats app
```

The bundle lands at `target/release/Prose.app`. Built this way it runs the
server from the checkout it was built in.

### Release build

`scripts/release.sh` makes the self-contained build that goes on GitHub
Releases: it packages the app, copies the Python code into
`Contents/Resources/prose-quorum`, adds Python 3.12 with numpy in
`Contents/Resources/python` (from [uv](https://docs.astral.sh/uv/)), checks that
the bundled server answers `/api/health`, signs the bundle ad hoc and writes a
`.zip`, a `.dmg` and their checksums to `target/dist/`.

A downloaded app finds no checkout at its compile-time path, so it installs the
bundled code to `~/Library/Application Support/Prose/prose-quorum` on first
launch and runs the server from there with the bundled Python. An update with a
new version refreshes the code and leaves `data/docs/`, `out/` and
`agents.json` alone (`src/bundle.rs`).

Pushing a tag like `v0.1.0` runs `.github/workflows/release-app.yml` on an Apple
Silicon runner, which tests, builds and attaches the files to that release.
Pull requests that touch `app/` run the same build without releasing.

### Signing and notarization

The workflow signs with a Developer ID and notarizes when these repository
secrets exist (Settings → Secrets and variables → Actions); without them the
build is signed ad hoc and Gatekeeper asks for Open Anyway.

| secret | what |
| --- | --- |
| `MACOS_CERTIFICATE` | base64 of a `.p12` export of the **Developer ID Application** certificate with its private key (`base64 -i cert.p12 \| pbcopy`) |
| `MACOS_CERTIFICATE_PASSWORD` | the password set when exporting the `.p12` |
| `APPLE_API_KEY` | base64 of an App Store Connect API key `.p8` (Users and Access → Integrations → Team Keys, role Developer) |
| `APPLE_API_KEY_ID` | that key's ID |
| `APPLE_API_ISSUER` | the Issuer ID shown above the keys list |

Locally, `SIGN_IDENTITY="Developer ID Application: …" scripts/release.sh`
signs with a keychain identity, and `NOTARY_PROFILE` (a profile saved with
`xcrun notarytool store-credentials`) or `NOTARY_KEY_PATH`, `NOTARY_KEY_ID`,
`NOTARY_ISSUER` add notarization. The bundled Python gets the entitlements in
`scripts/python.entitlements`.

Configuration, all optional:

| variable | default | meaning |
| --- | --- | --- |
| `PROSE_REPO` | the checkout this was built from, else the bundled copy | the checkout; the server is `prose_quorum/serve.py` in it |
| `PROSE_PYTHON` | the bundled Python, else `/usr/bin/env python3` | interpreter that runs the server |
| `PROSE_HOTKEY` | `ctrl+alt+cmd+KeyV` | the clipboard shortcut |

## The window

Status line, three ways to make a document, and the recent list. Arrow keys move
the selection, Return opens the selected document in the browser, ⌘R refreshes,
⌘N is New from clipboard, ⌘O opens the file picker. A dropped file becomes a
document; a dropped PDF or directory is refused in one sentence rather than
silently ignored.

There is deliberately no document *text* in the window: the editor is the web
page. A native reading pane is a separate, later piece of work.

## Limits worth knowing

- **Closing the window quits the app**, and the menu-bar icon with it. CPUI 0.1.2
  has no way to hide a window, so the alternative was a red button that did
  nothing — worse than an honest quit. The shortcut and Open With still work from
  a cold launch; they just start the app first.
- **Signed and notarised only when the release workflow has the Developer ID
  secrets** (see above). An ad hoc build needs System Settings → Privacy &
  Security → Open Anyway on first launch, or `xattr -dr com.apple.quarantine Prose.app`.
- **Apple Silicon only** for the release build; build from source on Intel. `packager.toml` carries everything else
  (document types, icon, minimum system version).
- **The menu-bar extra has no "Show window"** for the same reason as the first
  point: there is no window to show once it is closed.
- The browser door asks Chrome-family browsers to focus an already-open tab. The
  first time it does, macOS asks for Automation permission; if that is denied,
  the app falls back to `/usr/bin/open`, which opens a second tab.

## How the pieces fit

```
main.rs ── argv ──┐
                  ├─→ WindowApp (ui_window.rs) ──Msg──→ worker.rs ──HTTP──→ serve.py :8765
tray.rs ──menu────┤         │                            │
hotkey.rs ─ ⌃⌥⌘V ─┤         └──status──┐                 └──lifecycle.rs (probe, spawn, judge)
open_with.rs ─────┘                    └──────── ServerState
```

Only `worker.rs` speaks HTTP, and only off the UI thread; the window renders
whatever state it is handed. `lifecycle.rs` decides up/starting/stale/failed and
never kills a server it did not start.

## Acceptance protocol

Run against the bundled `.app`, from a cold start (`killall prose` first).

| # | check | how | result |
| --- | --- | --- | --- |
| 1 | cold launch starts the server | `open -a Prose.app` with nothing on 8765 | **pass** 2026-12-01 — `/api/health` answered in <2s, `out/app-serve.log` records the start |
| 2 | Open With, warm | `open -a Prose.app note.md` while running | **pass** — new document, `path` preserved so the editor's Save writes back |
| 2b | Open With, **cold** | same, with the app not running | **pass** — verified twice from zero processes (`/tmp/cold2.md`, `/tmp/cold3.md`) |
| 3 | clipboard shortcut, no focus | copy a paragraph, press ⌃⌥⌘V from any app | **pass** — document created and opened in the browser in ~2s, window never focused |
| 4 | menu bar | click the icon | **pass** — status line, three actions, five recents, Quit |
| 5 | stale server is named | start `serve.py` from another checkout, then launch | **pass** — "stale — another checkout's server is answering, from /other/worktree", plus a sentence saying what to do |
| 6 | two starters, one server | launch two copies at once from cold | **pass** — one `serve.py` on the port; the second exits because the port is taken |
| 7 | a dropped PDF is refused | drag a `.pdf` onto the window | **pass** — one sentence naming the file, no document created |

macOS 27.0.1, arm64, 2026-12-01.
