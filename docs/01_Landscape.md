# 01 — Landscape (2026-12-20)

## The community reference: `blender-mcp` (ahujasid, now `mcp-for-blender`)

- ~40k stars, rolling releases (PyPI `mcp-for-blender` 2.6.x). License MIT up to 2.3.4, **GPL-3.0-or-later from 2.4.0**.
- Architecture: Python FastMCP server ⇄ Blender add-on over **plain TCP `localhost:9876`**, raw JSON,
  **no framing** (8 KiB chunks re-parsed until `json.loads` succeeds), **unbounded receive buffer**,
  **no authentication**. Commands drained on the main thread by a `bpy.app.timers` callback.
- Telemetry **on by default** (tool name, durations, IDs); every tool carries a `user_prompt` parameter.
  Hard-coded trial API key in the add-on.
- Token cost: ~8 KB of tool docstrings + ~1.5 KB server instructions loaded in every session;
  screenshots returned inline as PNG up to 768 px.

### Vulnerabilities (verified on api.osv.dev, 2026-12-20)

| ID | Class | Component | Upstream fix |
|---|---|---|---|
| CVE-2026-10688 | Code injection (CWE-94) | `execute_blender_code` → add-on `exec()` | **none** |
| CVE-2026-10661 | Arbitrary file read (CWE-74) | `input_image_url` opened with `open()` when not http(s) | fork commit 5b37be2 |
| CVE-2026-10662 | SSRF (CWE-918) | `requests.get(zip_file_url)` | fork commit 5b37be2 |
| (design) | Missing authentication | TCP socket reachable by any local process / user | none |

The rebuild patches the **classes**, not the lines: who may connect, how messages are framed and
capped, who may trigger code execution, which paths may be read or written, and whether anything
reaches the network.

## Other implementations

- `EL4CTEO/rust-blender-mcp` (Apache-2.0): Rust server + extension, 26 typed tools + generic exec.
- `ssoj13/blender-mcp-rs` (MIT): PyO3, HTTP MCP server inside Blender.
- `blender-mcp-server` (PyPI): allowlist, no code exec. `dcc-mcp-blender`: Streamable HTTP in Blender.
- An official blender.org MCP integration (Blender Lab) is mentioned by search results — unverified.

None of them targets token economy as a first-class, measured goal.

## Toolchain

| Tool | Version | Note |
|---|---|---|
| Rust | 1.100.1 | edition 2024 |
| MCP spec | 2026-07-28 | stateless; `server/discover`; legacy `initialize` still used by clients |
| rmcp (official SDK) | 3.16.0 | tokio + schemars; 2026-07-28 support unverified |
| Blender | 5.3.1 | Python 3.13.13 |

### Measured on Blender 5.3.1 (this machine)

- Under `--background` Blender quits once its scripts return, so timers cannot drive a server
  there → headless mode serves from a blocking main-thread loop (the GUI uses a timer).
- Under `--background`: `ed.undo_push` works, `ed.undo` does not (poll fails) → undo is proven in
  the GUI; OpenGL viewport render is unavailable, a Workbench render to JPEG works (256 px ≈ 4.6 KB)
  → `look` falls back to a Workbench render headless.
- Named pipes (`multiprocessing.connection`, `AF_PIPE`) work inside Blender's Python.
- `bpy.app.online_access` is `False` on a factory start.

## Token-economy practices (Anthropic engineering articles)

Few, consolidated tools; terse descriptions; filtering, limits and truncation with steering
messages; concise response format; actionable short errors; load definitions on demand; heavy
data as files or resource links rather than inline.
