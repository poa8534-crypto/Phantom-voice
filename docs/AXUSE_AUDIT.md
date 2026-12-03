# axuse audit (for Phantom Voice computer use)

- Source: https://github.com/ctoldigital/axuse, commit `c7f2fa4c5ef04fc899d0bdf91cf90f3ade8d8f52` (shallow clone).
- Installed: `~/.local/opt/axuse` (only `src/`, `package.json`, `LICENSE`, `README.md`, plus a `VERSION` file).
  Left out: `phone-use/` (it ships an unaudited Android APK), `bridge/extension`, `plugins/`, `bench/`, `examples/`, `test/`.
- License: PolyForm Noncommercial 1.0.0. Personal use is fine, commercial use is not.
- Verdict: **nothing malicious found. No telemetry and no install hooks.** In `mcp` mode it writes nothing outside a
  temporary Chrome profile. Some concerns, listed below, are handled by Phantom's gate (`phantom_voice/axuse_gate.py`).

## What was checked (file:line refer to `src/` at that commit)

| Area | Finding |
|---|---|
| Install hooks | `package.json` has no dependencies and no `preinstall`/`postinstall` scripts. It defines only `test` and `doctor`. |
| Startup (`axuse mcp`) | `cli.js:661-665` → `mcp/server.js:280` `runStdio`. At start: `createServer` resolves the desktop driver (`server.js:69`) and **imports every plugin** from `AXUSE_PLUGINS` dirs plus `<repo>/plugins` (`plugins/index.js:147-199`, `server.js:72-74`). That is in-process code execution, but `AXUSE_PLUGINS=""` disables it completely (`server.js:74`). Phantom sets it, and `plugins/` is not installed. Xvfb is booted only when no X display is usable (`server.js:66`, `core/vdisplay.js`). Phantom sets `AXUSE_SERVER_MODE=0`. |
| Network egress | No telemetry. Outbound fetches are limited to: `doctor` (`cli.js:339`, a Chrome-for-Testing version check), `install-browser` (`core/managed-browser.js:18-75`, downloads Chrome), `posture --verify-egress` (`workflows/posture.js:96,102`, ipify/ipapi), and attaching to `cdp_url` (`core/cdp.js:631`). None of these runs in `mcp` mode unless the model passes `cdp_url`. The gate refuses that argument and supplies its own localhost URL. Other connections are loopback only: the bridge hub (`bridge/hub.js:99`, `127.0.0.1`), D-Bus/AT-SPI (`desktop/dbus.js:280`), and the X11 socket (`desktop/x11.js:206`). |
| Writes | `mcp` mode writes temporary `axuse-profile-*` Chrome profiles in `$TMPDIR`. It deletes them on close and sweeps any older than 1 h (`core/cdp.js:399-401,795-816`). The bridge info file (`~/.cache/axuse` or `$XDG_RUNTIME_DIR/axuse`, `bridge/hub.js:35,94-104`) is written only when a native host is registered (`bridge/backend.js:221-246`). Phantom also sets `AXUSE_BACKEND=cdp`. `open-urls` writes its report to the current directory (`cli.js:226`). |
| Native messaging / browser config | Native hosts are written under `~/.config/<browser>/NativeMessagingHosts` (`bridge/install.js:86-160`), but **only** by `axuse setup` and `axuse bridge install`. Neither was run. `doctor` changes nothing on disk, but it fetches from the network and launches a headless Chrome smoke test (`cli.js:308-559`). It was not run. |
| eval / remote code | No `eval` or `new Function` in Node. Dynamic `import()` loads local modules and plugin dirs only. `ax_evaluate` and `ax_wait_for {expression}` run JavaScript **in the page** (`core/commands.js:240-260`). The gate refuses both. |
| Processes spawned | Chrome (`core/cdp.js:531`), `which` and `xclip` (`desktop/linux.js:350,362`), Xvfb in server mode (`core/vdisplay.js:340`), PowerShell (Windows only), and `sw_vers`/`security` (macOS doctor). |
| CI (`.github/workflows`) | Runs tests and doctor on GitHub runners. Nothing affects users. |
| Desktop on Linux | Pure-JS X11 client: XTEST input, GetImage capture, EWMH window list and activation (`desktop/x11.js`, `desktop/linux.js`). It reads `~/.Xauthority` (`x11.js:85`). AT-SPI goes over D-Bus and calls only read methods plus `DoAction` and `SetTextContents` (`desktop/atspi.js:117-219`). Long text is typed by pasting through **xclip, which overwrites the clipboard** (`linux.js:360`). |

## Concerns and how Phantom handles them

1. **Anti-detection features**: stealth flags (`--disable-blink-features=AutomationControlled`, `cdp.js:468`), personas,
   proxies, "human" mouse and typing, posture audits, and captcha solver plugins whose tool description says no
   confirmation is needed (`mcp/manifest.js:252-254`). Only plain browser and desktop tools are allowed. The gate refuses
   `ax_solve_captcha`, `ax_plugins`, `proxy`, persona options and `human`, and plugins are disabled.
2. **`ax_open` arguments go beyond a URL**: `executable_path` can run any binary as "the browser", `profile_dir` can open
   a real signed-in profile, `cdp_url` can attach anywhere, and `file:`/`data:` URLs can read local files
   (`core/commands.js:24-41`, `controller.js:521`). The gate refuses all of these and allows only http(s) and about:blank.
3. **Chrome runs with `--remote-allow-origins=*`** on an ephemeral debugging port (`cdp.js:419,425`). Phantom's own
   Chrome listens on 127.0.0.1:9339 with its own profile (`~/.local/state/phantom-voice/browser`). Any local process
   running as you can drive it, which is no more than such a process can already do.
4. **Bug: `ax_desktop_scroll` cannot work.** Its manifest op is `wheel` (`mcp/manifest.js:148`), but the dispatcher only
   handles `scroll` (`mcp/server.js:225`), so every call fails with "unroutable desktop op wheel". The system prompt tells
   the model to scroll with PageDown and the arrow keys instead.
5. **Desktop typing could run commands** if it lands in a terminal or a run box. The gate refuses
   `ax_desktop_type`/`press`/`ax_set` while such a window is focused (checked with `xdotool`). It fails closed when the
   focused window cannot be identified.
6. Third-party docs (`CLAUDE.md`, `AGENTS.md`, `SKILL.md`) contain agent instructions, including permission to solve
   captchas. They are not installed and were treated as data.

Not run at any point: `setup`, `bridge install`, `install-browser`, `doctor`, `posture`, the repo's test suite.
The only live run was a smoke test calling `ax_desktop_screen_info` and `ax_desktop_windows` through the gate. Both
returned results: 2560x1440, and a window list with only the panel showing.

## Local fixes (3 Dec 2026)
Two small bugs in the audited copy broke structure-first (accessibility) control. Both are fixed in `~/.local/opt/axuse`
and kept as patches in `docs/axuse-patches/` (apply with `patch -p1` inside `~/.local/opt/axuse` after any re-install):
5. **Bug: `ax_desktop_windows` listed only the first window and no process ids.** `x11.js` `getProperty` cut the value to
   `valueLen` bytes, but `valueLen` counts 1, 2 or 4-byte units, so a 32-bit list lost three quarters of itself.
   Without pids, `ax_desktop_ax_snapshot` by pid could not work either.
6. **Bug: pid to AT-SPI application matching only compared the window class.** "google-chrome" never matched
   "Google Chrome". It now asks the bus which application owns the pid first, then compares names ignoring case and punctuation.
No new capability and no new network or process use: the patches only fix lengths and matching.
