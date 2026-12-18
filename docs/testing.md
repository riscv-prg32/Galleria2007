# Testing

## Host tests (no ESP-IDF needed)

```bash
tests/run_tests.sh          # unit tests + gameplay tests for every language
tests/run_tests.sh shots    # also renders build/shots/<lang>/*.png
```

Everything compiles with `-std=c99 -Wall -Wextra -Werror` and runs under
AddressSanitizer and UndefinedBehaviorSanitizer. The PRG32 public headers come
from `$PRG32_REPO` (default `../PRG32`), so constants and structures match the
firmware.

| Test | Covers |
|---|---|
| `test_fixed` | sin/cos cardinal values, wrapping, Pythagoras, `fx_muldiv` fast/64-bit/saturating paths, `fx_udiv64` against the host, isqrt, projection boundaries |
| `test_world` | portal symmetry, sector containment, exit-wall query, walking down the access steps, wall radius, the gate (blocked, monotonic opening), cistern drop not walkable, grate passable only by the AI, item uniqueness, refused drops, hidden key |
| `test_inventory` | free slots, full backpack, swap, recovery by another player, refused swap keeps everything, critical-item flags, instance-pool conservation, reconcile |
| `test_ai` | every FSM transition, no stuck states, torch-dependent sight range, capture cooldown, walls block sight, chase and capture through portals, SEARCH → RETURN → PATROL |
| `test_protocol` | bit-exact packing, monotonic world flags, malformed records, duplicate pickup convergence in both orders, stale records after a drop, version wrap, stale/duplicate frames |
| `test_input` | single A/B taps, A+B chord in either order, no torch toggle when opening the backpack, chord needs release, hold A |
| `test_game` (per language) | display traffic (an unchanged frame sends nothing, a moving frame sends only the 20 view strips, HUD bands only when their content changes); host without multiplayer still plays solo; stereo pan direction; boot → title → intro → play; **complete solo playthrough** of the vertical slice using only player actions; both full-backpack swaps; torch/backpack chord; wall forcing; walking into the cavity and up the staircase; end, outro, info, replay; capture and checkpoint recovery with progress kept; multiplayer wall flag and lost simultaneous pickup |

`tests/host/host_prg32.h` implements the PRG32 calls the cartridge uses: the
indexed blit has the firmware's semantics, and all text is composed by the
cartridge itself with its embedded font, so host frames match every host.

## Other PRG32 hosts and relocatability

```bash
scripts/check_hosts.sh
```

1. `tools/check_relocatable.py`: only PC-relative relocations and none in
   data; images linked at two load addresses are byte-identical;
2. PRG32-QT: builds the Qt-free `prg32qt-headless` from `PRG32_QT_REPO` and
   runs every cartridge for 300 scripted frames with media verification;
3. PRG32-iOS: builds `tools/ios-headless` against the unmodified `PRG32Core`
   package of `PRG32_IOS_REPO` and runs every cartridge for 300 frames;
4. QEMU firmware smoke run for each QEMU cartridge.

Earlier run (release 0.1.0, 2026-10-01, clean clones of PRG32-QT `d2f139b` and PRG32-iOS
`f0c1cdb`): all four cartridges passed on every host. The earlier build that
*required* multiplayer was rejected by PRG32-iOS, which is why multiplayer is
now optional ([portability.md](portability.md)).

## Performance

`scripts/perf.sh` builds test-scene cartridges (`G2007_TEST_*` switches) and
measures instructions and modelled milliseconds per frame on the PRG32-QT
*Accurate ESP32-C6* profile; see [performance.md](performance.md).

## QEMU

```bash
scripts/qemu_preview.py --script smoke --out build/qemu-smoke
scripts/qemu_preview.py --script preview --video --out build/qemu-preview
scripts/qemu_preview.py --script preview60 --video --seconds 60 --out build/qemu-preview60
python3 ../PRG32/tools/validate_cartridge_media.py assets/store/screenshot-it.png build/qemu-preview/preview.mp4
```

The runner stages the cartridge into a *copy* of the QEMU flash image, drives
the PRG32 UART keyboard of firmware 1.8 (`w/a/s/d`, `z` = A, `x` = B, `zx`
held = A+B; 1.7 used `j`/`k`), presses B once at boot to leave the setup
menu (firmware 1.8 opens it when no default slot or Wi-Fi is configured;
that autoloads the only stored cartridge), reads the firmware's indexed
game framebuffer (`g_game_fb` + `g_palette`; `g_fb` on older firmware)
through QMP `pmemsave`, records the firmware PCM stream and, with `--video`, encodes an
MP4 of `--seconds` (default 30). QEMU's user network runs with
`restrict=on`, so the firmware's multiplayer and score clients never reach
the host's LAN.

Last run (2026-12-18, PRG32 QEMU firmware v1.9.1-36-g9f79293, PRG32
`5515f6e`, release 0.3.0): both editions loaded (`95076 bytes code, 118176
bytes memory, 16396 bytes audio` for Italian, `94872 / 117972 / 16396` for
English), emulation ran at 0.99x real time and the 60 s `preview60` takes of
both editions were kept as `assets/store/preview-*.mp4` (the first Italian
take lost the torch-on press to emulator timing and was redone).

Release 0.2.0 run (2026-11-11, PRG32 QEMU firmware v1.8.0-2-g503d1db): both
editions loaded (`91432 bytes code, 114180 bytes memory, 16396 bytes audio`
for Italian) at 0.99x real time.

Earlier run (release 0.1.0, 2026-10-01, PRG32 QEMU firmware built 2026-09-13, ABI hash
`0x260f6136`): the Italian cartridge loaded (`42304 bytes code, 57756 bytes memory,
2680 bytes audio`), the English one `42116 / 57568 / 2680`, title/intro/play, walking, torch toggle, A+B backpack and
turning all worked; the 30 s preview passed `validate_cartridge_media.py`.

Note: at PRG32 `main` 687251f the QEMU firmware build fails in
`prg32_store.c` (`esp_crt_bundle.h` not found) — an upstream issue unrelated
to this cartridge; the earlier firmware with the same ABI was used.

## Bundle validation

`scripts/pack-store-bundle.sh` runs `tools/validate_bundle.py`, which feeds
each bundle to CartridgeStore's own `_prepare_bundle()` (the code behind
`POST /api/publish/bundle`) when the Store repository and its Python
requirements are available (`CARTRIDGE_STORE_REPO`, `STORE_PYTHON`), then
checks the manifest ABI, images, architectures and the 128 KiB limit of the
rebuilt images. Without the Store's requirements it uses the Store's format
module, and without the repository only structural checks.
