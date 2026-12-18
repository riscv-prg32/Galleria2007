#!/usr/bin/env python3
"""Run a Galleria 2007 cartridge in PRG32 QEMU with scripted input.

Saves framebuffer screenshots (PNG), the firmware audio stream (WAV) and,
with --video, an MP4 preview of actual QEMU gameplay and audio:

  scripts/qemu_preview.py --script smoke --out build/qemu-smoke
  scripts/qemu_preview.py --script preview --video --out build/qemu-preview
  scripts/qemu_preview.py --script preview60 --video --seconds 60 --out build/qemu-preview60

Requirements: the PRG32 QEMU firmware built in $PRG32_REPO/build-qemu
(`python3 -m prg32 qemu build`), Espressif's qemu-riscv32, Pillow, and ffmpeg
for --video. QEMU uses the SDL display with SDL's offscreen driver (the
firmware waits for display refreshes) so no window opens. Espressif QEMU has
no `screendump`, so frames are read from the firmware framebuffer through QMP
`pmemsave`: the indexed game area `g_game_fb` with `g_palette` (firmware of
2026-12 on), or `g_fb` (320x240 RGB565, older firmware).

Adapted from scripts/qemu_preview.py of Cockroaches_Cathisteria (PRG32
project family, MIT). The flash image is copied to a temporary directory, so
the PRG32 checkout is never modified.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
PRG32 = Path(os.environ.get("PRG32_REPO", ROOT.parent / "PRG32")).resolve()
CONSOLE_PORT, AUDIO_PORT, QMP_PORT = 4522, 4521, 4523
RATE = 22050

# PRG32 QEMU UART keyboard (firmware 1.8): w/s/a/d directions, z = A, x = B.
# (Firmware 1.7 used j = A, k = B; in 1.8 j is B and k is C.)
KEYS = {"left": "a", "right": "d", "up": "w", "down": "s", "a": "z", "b": "x"}

# (delay seconds, action, argument). Actions: key, hold, chord, shot.
SCRIPTS = {
    "smoke": [
        (7.0, "shot", "title"),
        (0.3, "key", "a"),
        (1.5, "shot", "intro"),
        (1.5, "key", "a"),
        (1.5, "shot", "start"),
        (0.2, "hold", ("up", 2.5)),
        (0.2, "shot", "walk"),
        (0.2, "key", "b"),
        (0.6, "shot", "torch_off"),
        (0.2, "key", "b"),
        (0.3, "chord", None),
        (0.8, "shot", "backpack"),
        (0.2, "key", "b"),
        (0.5, "hold", ("left", 0.8)),
        (0.4, "shot", "turn"),
    ],
    "preview": [
        (6.0, "shot", None),
        (0.3, "key", "a"),
        (2.5, "key", "a"),
        (1.0, "hold", ("up", 3.0)),
        (0.2, "hold", ("left", 0.5)),
        (0.2, "hold", ("right", 1.0)),
        (0.2, "hold", ("up", 3.5)),
        (0.3, "key", "b"),
        (1.5, "key", "b"),
        (0.5, "hold", ("right", 0.6)),
        (0.2, "hold", ("up", 3.0)),
        (0.3, "chord", None),
        (2.0, "key", "b"),
        (0.4, "hold", ("left", 1.2)),
        (0.2, "hold", ("up", 3.0)),
        (0.3, "hold", ("right", 0.7)),
        (0.2, "hold", ("up", 2.0)),
        (2.5, "shot", None),
    ],
}
# The 60-second Store preview (firmware 1.8 timing: turning is ~180 deg/s,
# so turns are short holds): title, intro, the notebook, the access stairs
# and tunnel_a, a glance around, the backpack with its archive and automap
# tabs, the torch, the locked gate, then back down the tunnel to a last look
# at the automap.
SCRIPTS["preview60"] = [
    (6.0, "shot", None),
    (0.1, "shot", None),                # recording starts here: the title
    (2.5, "key", "a"),
    (3.5, "key", "a"),                  # skip the intro page
    (1.0, "key", "a"),                  # take the notebook...
    (0.6, "key", "a"),                  # ...or the camera if it was already taken
    (1.0, "hold", ("up", 4.0)),
    (0.3, "hold", ("left", 0.15)),
    (0.4, "hold", ("right", 0.3)),
    (0.4, "hold", ("left", 0.15)),
    (0.3, "hold", ("up", 2.5)),
    (0.5, "chord", None),               # backpack
    (1.6, "key", "right"),              # archive tab
    (1.8, "key", "right"),              # automap tab
    (2.2, "key", "b"),
    (0.8, "key", "b"),                  # torch off...
    (2.0, "key", "b"),                  # ...and on
    (0.4, "hold", ("up", 9.0)),         # to the gate
    (0.3, "key", "a"),
    (2.0, "key", "a"),
    (0.5, "hold", ("right", 0.25)),     # about turn in four steps
    (0.6, "hold", ("right", 0.25)),
    (0.6, "hold", ("right", 0.25)),
    (0.6, "hold", ("right", 0.25)),
    (0.8, "hold", ("up", 6.0)),
    (0.4, "key", "a"),
    (1.8, "chord", None),
    (1.6, "key", "right"),
    (1.4, "key", "right"),
    (5.0, "shot", None),
]


def find_qemu() -> str:
    env = os.environ.get("QEMU_BIN")
    if env:
        return env
    found = sorted(Path.home().glob(".espressif/tools/qemu-riscv32/*/qemu/bin/qemu-system-riscv32"))
    return str(found[-1]) if found else "qemu-system-riscv32"


def connect(port: int, proc: subprocess.Popen, timeout: float = 25) -> socket.socket:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"QEMU exited early ({proc.returncode})")
        s = socket.socket()
        try:
            s.connect(("127.0.0.1", port))
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            return s
        except ConnectionRefusedError:
            s.close()
            time.sleep(0.1)
    raise TimeoutError(f"port {port}")


class Qmp:
    def __init__(self, sock: socket.socket):
        self.f = sock.makefile("rw")
        self.f.readline()
        self.execute("qmp_capabilities")

    def execute(self, name: str, **arguments):
        msg = {"execute": name}
        if arguments:
            msg["arguments"] = arguments
        self.f.write(json.dumps(msg) + "\n")
        self.f.flush()
        while True:
            reply = json.loads(self.f.readline())
            if "return" in reply:
                return reply["return"]
            if "error" in reply:
                raise RuntimeError(reply["error"])


def firmware_symbols(*names: str) -> dict[str, tuple[int, int]]:
    """Address and size of each named symbol of the QEMU firmware ELF."""
    elf = PRG32 / "build-qemu/PRG32.elf"
    nm = shutil.which("riscv32-esp-elf-nm")
    if not nm:
        found = sorted(Path.home().glob(".espressif/tools/riscv32-esp-elf/*/riscv32-esp-elf/bin/riscv32-esp-elf-nm"))
        nm = str(found[-1]) if found else "riscv32-esp-elf-nm"
    out = subprocess.run([nm, "-S", str(elf)], capture_output=True, text=True, check=True).stdout
    found_syms = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[3] in names:
            found_syms[parts[3]] = (int(parts[0], 16), int(parts[1], 16))
    return found_syms


def framebuffer_layout() -> tuple[str, dict[str, tuple[int, int]]]:
    """Where the firmware keeps the picture.

    - "indexed" (firmware of 2026-12 on): `g_game_fb`, the 320x200 game area
      as palette indices, and `g_palette`, 256 RGB565 colours (QEMU has no
      ILI9341, so they are in plain little-endian order). The status bands are
      rendered row by row while presenting and are not kept: they come out
      black, as the game draws its own HUD inside the 320x200 area.
    - "rgb565": `g_fb`, up to firmware 1.7 the 320x240 RGB565 array itself;
      from 1.8 a 4-byte pointer to the QEMU RGB panel's framebuffer.
    """
    syms = firmware_symbols("g_fb", "g_game_fb", "g_palette")
    if "g_game_fb" in syms and "g_palette" in syms:
        return "indexed", syms
    if "g_fb" in syms:
        return "rgb565", syms
    raise SystemExit("no framebuffer (g_game_fb or g_fb) in the QEMU firmware ELF")


def indexed_image(pixels: bytes, palette: bytes) -> Image.Image:
    """A 320x240 frame from the indexed game area, centred like the panel."""
    colours = []
    for i in range(256):
        v = palette[2 * i] | (palette[2 * i + 1] << 8)
        r, g, b = (v >> 11) & 31, (v >> 5) & 63, v & 31
        colours.append(((r * 527 + 23) >> 6, (g * 259 + 33) >> 6, (b * 527 + 23) >> 6))
    img = Image.new("RGB", (320, 240))
    game = Image.new("RGB", (320, 200))
    game.putdata([colours[i] for i in pixels[:320 * 200]])
    img.paste(game, (0, 20))
    return img


def rgb565_image(raw: bytes) -> Image.Image:
    img = Image.new("RGB", (320, 240))
    px = img.load()
    for i in range(320 * 240):
        v = raw[2 * i] | (raw[2 * i + 1] << 8)
        r, g, b = (v >> 11) & 31, (v >> 5) & 63, v & 31
        px[i % 320, i // 320] = ((r * 527 + 23) >> 6, (g * 259 + 33) >> 6, (b * 527 + 23) >> 6)
    return img


def audio_reader(sock: socket.socket, stop: threading.Event, pcm: bytearray):
    """Grant one 20 ms audio credit ('K') every 20 ms and collect the PCM."""
    sock.settimeout(0.005)
    next_credit = time.monotonic()
    while not stop.is_set():
        now = time.monotonic()
        if now >= next_credit:
            try:
                sock.sendall(b"K")
            except (TimeoutError, socket.timeout):
                pass                        # credit not sent this time; retry
            except OSError as exc:
                print(f"audio: credit failed ({exc})", file=sys.stderr)
                return
            next_credit += 0.02
            if next_credit < now - 0.2:
                next_credit = now
        try:
            data = sock.recv(8192)
        except (TimeoutError, socket.timeout):
            continue
        except OSError as exc:
            print(f"audio: receive failed ({exc})", file=sys.stderr)
            return
        if not data:
            print("audio: stream closed", file=sys.stderr)
            return
        pcm.extend(data)


def console_reader(sock: socket.socket, stop: threading.Event, log: bytearray):
    sock.settimeout(0.3)
    while not stop.is_set():
        try:
            data = sock.recv(4096)
        except (TimeoutError, socket.timeout):
            continue
        except OSError:
            return
        if not data:
            return
        log.extend(data)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cart", type=Path, default=ROOT / "dist/galleria2007-it-qemu.prg32")
    ap.add_argument("--script", choices=sorted(SCRIPTS), default="smoke")
    ap.add_argument("--out", type=Path, default=ROOT / "build/qemu-smoke")
    ap.add_argument("--video", action="store_true", help="record frames for an MP4 preview")
    ap.add_argument("--seconds", type=float, default=30.0, help="length of the MP4 preview")
    ap.add_argument("--fps", type=int, default=8, help="framebuffer grabs per wall-clock second")
    ap.add_argument("--time-scale", type=float, default=1.0,
                    help="stretch every script delay and hold (QEMU runs slower than real time)")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    flash_src, efuse_src = PRG32 / "build-qemu/qemu_flash.bin", PRG32 / "build-qemu/qemu_efuse.bin"
    for f in (flash_src, efuse_src, args.cart):
        if not f.exists():
            raise SystemExit(f"missing {f}")

    with tempfile.TemporaryDirectory(prefix="g2007-qemu-") as tmp_s:
        tmp = Path(tmp_s)
        flash, efuse = tmp / "flash.bin", tmp / "efuse.bin"
        shutil.copy2(flash_src, flash)
        shutil.copy2(efuse_src, efuse)
        subprocess.run([sys.executable, str(ROOT / "tools/prg32_cli.py"), "qemu", "upload",
                        str(args.cart.resolve()), "--flash", str(flash)], cwd=PRG32, check=True,
                       stdout=subprocess.DEVNULL, env=dict(os.environ, PRG32_REPO=str(PRG32)))
        cmd = [find_qemu(), "-M", "esp32c3", "-m", "4M",
               "-drive", f"file={flash},if=mtd,format=raw",
               "-drive", f"file={efuse},if=none,format=raw,id=efuse",
               "-global", "driver=nvram.esp32c3.efuse,property=drive,value=efuse",
               "-global", "driver=timer.esp32c3.timg,property=wdt_disable,value=true",
               "-nic", "user,model=open_eth,restrict=on", "-display", "sdl",
               "-qmp", f"tcp:127.0.0.1:{QMP_PORT},server=on,wait=off",
               "-serial", f"tcp::{CONSOLE_PORT},server=on,wait=off,nodelay=on",
               "-serial", f"tcp::{AUDIO_PORT},server=on,wait=on,nodelay=on"]
        log = open(tmp / "qemu.log", "wb")
        env = dict(os.environ, SDL_VIDEODRIVER=os.environ.get("SDL_VIDEODRIVER", "offscreen"))
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env)
        stop = threading.Event()
        pcm, transcript = bytearray(), bytearray()
        frames: list[Path] = []
        try:
            audio = connect(AUDIO_PORT, proc)
            threading.Thread(target=audio_reader, args=(audio, stop, pcm), daemon=True).start()
            console = connect(CONSOLE_PORT, proc)
            threading.Thread(target=console_reader, args=(console, stop, transcript), daemon=True).start()
            qmp = Qmp(connect(QMP_PORT, proc))
            fb_kind, fb_syms = framebuffer_layout()
            if fb_kind == "rgb565":
                fb_sym, fb_size = fb_syms["g_fb"]
                fb_addr = [None if fb_size == 4 else fb_sym]
            qmp_lock = threading.Lock()

            def grab(path: Path) -> None:
                dump = tmp / "fb.raw"
                with qmp_lock:
                    qmp.execute("stop")
                    if fb_kind == "indexed":
                        pal = tmp / "pal.raw"
                        addr, size = fb_syms["g_game_fb"]
                        qmp.execute("pmemsave", val=addr, size=size, filename=str(dump))
                        addr, size = fb_syms["g_palette"]
                        qmp.execute("pmemsave", val=addr, size=size, filename=str(pal))
                    else:
                        if fb_addr[0] is None:      # follow the pointer once the display is up
                            qmp.execute("pmemsave", val=fb_sym, size=4, filename=str(dump))
                            fb_addr[0] = int.from_bytes(dump.read_bytes()[:4], "little")
                        qmp.execute("pmemsave", val=fb_addr[0], size=320 * 240 * 2, filename=str(dump))
                    qmp.execute("cont")
                if fb_kind == "indexed":
                    indexed_image(dump.read_bytes(), pal.read_bytes()).save(path)
                else:
                    rgb565_image(dump.read_bytes()).save(path)

            video_stop = threading.Event()
            audio_mark = [0]

            def recorder():
                n = 0
                period = 1.0 / args.fps
                nxt = time.monotonic()
                while not video_stop.is_set():
                    p = tmp / f"frame{n:05d}.png"
                    grab(p)
                    frames.append(p)
                    n += 1
                    nxt += period
                    time.sleep(max(0.0, nxt - time.monotonic()))

            def tap(name: str, seconds: float = 0.12):
                end = time.monotonic() + seconds
                while True:
                    console.sendall(KEYS[name].encode())
                    time.sleep(0.03)
                    if time.monotonic() >= end:
                        break

            # Firmware 1.8 may open its setup menu at boot (no default slot,
            # Wi-Fi not configured). B leaves it and autoloads the only
            # stored cartridge; on the game's title B does nothing.
            time.sleep(4.0)
            tap("b")
            rec = None
            for i, (delay, action, arg) in enumerate(SCRIPTS[args.script]):
                time.sleep(delay * args.time_scale)
                if args.video and rec is None and i == 1:
                    audio_mark[0] = len(pcm)
                    rec = threading.Thread(target=recorder, daemon=True)
                    rec.start()
                if action == "key":
                    tap(arg)
                elif action == "hold":
                    tap(arg[0], arg[1] * args.time_scale)
                elif action == "chord":         # A+B held together (backpack)
                    end = time.monotonic() + 0.25
                    while time.monotonic() < end:
                        console.sendall(b"zx")  # both inside the 110 ms chord window
                        time.sleep(0.03)
                    time.sleep(0.15)
                elif action == "shot" and arg:
                    path = args.out / f"{arg}.png"
                    grab(path)
                    print(f"shot {path}")
            if rec is not None:
                video_stop.set()
                rec.join(timeout=5)
        finally:
            stop.set()
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            log.close()
            (args.out / "console.log").write_bytes(transcript)
            shutil.copy2(tmp / "qemu.log", args.out / "qemu.log")
        if pcm:
            start = audio_mark[0] if args.video else 0
            data = bytes(pcm[start:])
            data = data[:len(data) - len(data) % 2]
            with wave.open(str(args.out / "audio.wav"), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(data)
            print(f"audio {args.out / 'audio.wav'} ({len(data) / 2 / RATE:.1f} s)")
        if args.video and frames:
            ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
            for k, f in enumerate(frames):        # crop the firmware status bands
                Image.open(f).crop((0, 20, 320, 220)).resize((640, 400), Image.NEAREST).save(tmp / f"v{k:05d}.png")
            # Frames are grabbed in wall-clock time, the audio is produced in
            # emulated time. When QEMU runs slower than real time, play the
            # frames at the rate that spans the audio, so both stay in sync.
            wall = len(frames) / args.fps
            audio_s = len(data) / 2 / RATE if pcm else wall
            seconds = min(wall, audio_s)
            rate = len(frames) / seconds
            print(f"emulation speed {audio_s / wall:.2f}x real time, video {rate:.1f} fps")
            mp4 = args.out / "preview.mp4"
            subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-framerate", f"{rate:.4f}",
                            "-i", str(tmp / "v%05d.png"), "-i", str(args.out / "audio.wav"),
                            "-t", f"{min(args.seconds, seconds):.2f}", "-c:v", "libx264", "-r", "25", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-b:a", "96k", "-shortest", str(mp4)], check=True)
            if seconds < args.seconds:
                print(f"warning: script recorded only {seconds:.1f} s of {args.seconds:.0f}", file=sys.stderr)
            print(f"video {mp4} ({min(args.seconds, seconds):.1f} s, {len(frames)} frames)")
        if b"loaded cartridge" not in transcript.lower() and b"cartridge" not in transcript.lower():
            print("warning: no cartridge load message in console.log", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
