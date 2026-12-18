# Changelog

## 0.3.0 — 2026-12-18 (PRG32 ABI 1.20 update)

- **Builds for every host again.** The PRG32 SDK now stamps ABI 1.20
  (`0x5aa3dfdd`), which PRG32-QT and PRG32-iOS (ABI 1.18) refuse.
  `tools/prg32_cli.py` stamps the ABI 1.18 hash (`0x09996dc8`), accepted by
  the firmware, QEMU, PRG32-QT and PRG32-iOS, and links only the 1.18 entries,
  so a newer call fails at build time instead of on a host
  (`G2007_ABI=current` keeps the SDK's hash).
- **Autosave and CONTINUE** on the PRG32 save store (ABI 1.9, `saves`,
  optional): progress is saved to slot 0 when it changes (at most once a
  second, never during a chase); the title offers CONTINUA/CONTINUE; Archive
  knowledge now survives power cycles. Hosts without saves play as before.
- **LampMan's lantern lights the tunnels**: walls, floors, ceilings and
  sprites in his sector and in sectors open to it, so his glow shows round
  corners before he does (also during the beat-3 sighting). Free when he is
  not in view; see [docs/performance.md](docs/performance.md) for the cost.
- **Audio on the engine services (all optional, with fallbacks):** music and
  effects on separate buses with ducking under rumbles, alerts, capture and
  finds; calm music changes fade in on the engine clock; two-tap echoes
  scheduled to the millisecond with per-bus channel mixes (ABI 1.10–1.14);
  echoes and drops on voices of their own where the firmware has 12+ voices
  (ESP32-P4).
- `scripts/qemu_preview.py` reads the firmware's indexed framebuffer
  (`g_game_fb` + `g_palette`, firmware of 2026-12); `scripts/perf.sh` builds
  with the 128 KiB profile again.
- Tests: autosave/continue, engine-service audio, lantern light
  (153 gameplay checks per language).

## 0.1.0 — 2026-10-01 (prototype, not yet published)

- Portable PRG32 cartridge (ABI table, 64 KiB profile), Italian and English
  editions for ESP32-C6 and QEMU, Store metadata, colophons, icon,
  screenshots, 30 s QEMU preview and validated bundles.
- Doom-like portal renderer: convex sectors, heights, textured walls and
  flats, billboards, torch beam, fog, system-cube colour ramps.
- Vertical slice of the 2007 discovery with Archive, five-slot backpack,
  persistent drops, the walled-passage puzzle and the 75-step ending.
- LampMan finite-state machine with sight, noise and portal-graph pathing.
- Up-to-four-player state-gossip protocol over the PRG32 multiplayer service.
- Original adaptive stereo soundtrack and positional stereo effects on SID-like
  procedural instruments.
- Host unit and gameplay tests (full solo walkthrough), QEMU runner.
- Portability: one unchanged `.prg32` runs on the ESP32-C6/QEMU firmware,
  PRG32-QT and PRG32-iOS — position independence proven on every build,
  only `sprites` required (multiplayer/audio optional, gated at run time),
  host-independent palette, UI composed with an embedded font.
- Frame rate: 320×160 view with HUD bands sent only when they change,
  unchanged frames not re-sent, dynamic half resolution while moving,
  pre-shaded lookup tables, cheaper walls/floors/sprites and sector
  traversal. Cartridge compute per moving frame ≈31 ms → ≈7 ms on the
  160 MHz model; ≈23 fps estimated on the board (was ≈13).
  `scripts/perf.sh` measures it.
- Store bundles in the format accepted by CartridgeStore (`prg32-metadata-1.0`
  manifest, `splash` screenshot), validated with its ingestion code and
  reproducible; reproduction, replication, portability and publishing guides.
