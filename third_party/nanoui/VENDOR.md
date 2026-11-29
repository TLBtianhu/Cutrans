# Vendored NanoUI

- Official upstream: <https://github.com/justrach/nanoui>
- Base: official `v0.14.12` (annotated tag object `562b0da77f921ae7571f643c43d67c9e46d62c15`)
- Fixed source commit: `36a9f2114d96f4de7b45a8e7b8ae4c1c433de84a`
- Minimum Zig: `0.17.0`
- Alignment date: `2026-11-27` (previous base `v0.14.0` / `7b32272`, 2026-11-10)
- Source archive: <https://codeload.github.com/justrach/nanoui/tar.gz/36a9f2114d96f4de7b45a8e7b8ae4c1c433de84a>
- Source archive SHA-256: `60e9319b57a0a5cf10a52e26fee119ba9e1cd54e31763df985c72f292d19eed5`

This is Cutrans's independent physical source copy, not a submodule,
symlink, or checkout shared with OTTO. Builds never use `C:\src\nanoui`
or another application's checkout. No upstream `.git`, generated output,
compiler cache, or initialized application submodules were imported.

Cutrans passes `.webview2 = "none"` and its own target and optimization
settings. NanoUI's MIT license, `THIRD_PARTY_NOTICES.md`, and
`third_party/licenses/` remain part of distributed Shells.

## Base choice

The previous base was the `TLBtianhu/nanoui` fork at `00e5813` (`0.12.0`).
That fork inherited font indexing/mapping and other platform work which the
official `v0.14.0` now contains through the merged upstream work. The
official base also includes the app-drawn title bar implementation in
`src/windows/chrome.zig`: `decorations = true` + `title_bar = .hidden`
reclaims the caption band with `WM_NCCALCSIZE`, keeps the native resize
grips, Snap Layouts, system menu, DWM shadow and rounded corners, and maps
the view's `window_drag`/`window_maximize` boxes back to `HTCAPTION`/
`HTMAXBUTTON`.

Cutrans therefore no longer carries a borderless `WS_POPUP` window as its
main desktop. The experimental `border_resize.zig` hit test was not brought
forward; it only existed to make `WS_POPUP` resizable and is superseded by
`chrome.zig`.

`absorbed_pull_requests` records known upstream PRs whose changes are in this
base. It is provenance, not a count of any one contributor's merged PRs;
the v0.14 release also contains other merged work and release changes.

## Remaining local patches

Six source files differ from official `v0.14.12`; none of the four
patches is absorbed upstream as of that release:

1. **Public offscreen renderer.** `src/ui/ui.zig` exports
   `ui.d3d11` on Windows so Cutrans can verify its actual renderer against
   the CPU snapshots. Upstream keeps the renderer module private.
2. **Maximize-button hit code.** `src/ui/widgets.zig` adds
   `ButtonOptions.window_maximize`, passed into the button's style. It lets
   Cutrans's drawn maximize button answer `HTMAXBUTTON`, so Windows 11's
   Snap Layouts flyout still works under `title_bar = .hidden`.
3. **Successful GPU-present callback.** `src/window_types.zig`,
   `src/windows/window.zig`, and `src/windows/surface_gpu.zig` add
   `Options.on_present`, called after a successful GPU swap-chain present
   (not for GDI). Cutrans uses it for VM frame receipts. Since `v0.14.x`
   the first frame is the canvas's (GDI) and the GPU is made right behind
   it with that same frame; that trailing swap-chain present notifies too.
4. **Opt-in persistent values.** `src/windows/app.zig` adds `Options.kv`
   (default `true`). Cutrans passes `false`, keeping KV in memory and
   preventing implicit reads from another NanoUI app's data directory.

The former D3D11 per-frame texture upload patch is retired: `v0.14.0` has
the `ui.texture`/`d3d11_texture` path and its own GPU/CPU tests. The former
CPU stride patch is also retired; the upstream image/texture paths handle
the final row without trailing padding. The fork-only `trace`,
`frame_timing` and `fontindex_win` files were not carried forward unless a
current source reference or test proves they are still needed.

## v0.14.12 alignment (2026-11-27)

The four patches were re-derived as a diff of the 2026-11-10 vendored tree
against the official `v0.14.0` archive (only the six files above differed)
and reapplied to `v0.14.12`. Only the `paint()` hunk needed hand adaptation
(the three present sites above). Cutrans-side change: the offscreen parity
check calls `d3d11.Renderer.init(null)`, which now takes a shader-cache
directory; the parity check keeps none.

Known boundary carried into this base: a live window stores the D3D11
shader bytecode cache (`ui/d3d11_shader_cache.zig`) in
`%LOCALAPPDATA%\<app name>`, next to the font index `TextSystem` already
kept there in `v0.14.0`. Both are caches outside Cutrans's data root; this
alignment did not change that.

## Update and verification policy

- Keep Cutrans desktop, resource-library, Host and VM semantics outside
  NanoUI. Application layout policy belongs to the application too.
- Review official-to-Cutrans diffs, not just merge conflicts. Never replace
  the new base with an old copy of all locally modified files.
- Keep generally useful fixes with focused tests; batch mature changes into
  a small number of upstream PRs. Do not submit duplicate features already
  in the base (`chrome.zig` is one).
- Source alignment alone is not acceptance. Before release, run Cutrans's
  `test-nanoui`, `test-nanoui-library`, `verify-nanoui-library` and
  `verify-nanoui-portable`, plus the standard runtime checks and the
  isolated installer gate when packaging changes. Run heavy builds
  sequentially. Record actual results in the project implementation log.
- Recheck the 600-line rule and cross-target build boundaries. GUI
  appearance, IME, real drag/resize/Snap and installation require separate
  user acceptance; no synthetic desktop input or screen capture is used.
