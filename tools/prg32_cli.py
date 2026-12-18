#!/usr/bin/env python3
"""Run the PRG32 CLI, tolerating checkouts that predate --cart-ram-kib.

Current PRG32 (main, 2026-10) defaults to a 64 KiB executable cartridge RAM
window and accepts ``--cart-ram-kib``. Older checkouts checked portable
builds against a 32 KiB fallback and reject the flag. In that case this
adapter removes the flag and raises only the host-side fallback, exactly
like the Cockroaches_Cathisteria and SpaceBeltMadness adapters. It never
changes firmware or package-format behaviour.

Usage: PRG32_REPO=/path/to/PRG32 python3 tools/prg32_cli.py <prg32 args>
"""
import importlib
import os
import sys
from pathlib import Path

repo = Path(os.environ.get("PRG32_REPO", Path(__file__).resolve().parents[2] / "PRG32")).resolve()
sys.path.insert(0, str(repo))

args = sys.argv[1:]
cli_source = (repo / "prg32/prg32.py").read_text(encoding="utf-8")
if "--cart-ram-kib" not in cli_source:
    ram = 64 * 1024
    if "--cart-ram-kib" in args:
        i = args.index("--cart-ram-kib")
        ram = int(args[i + 1]) * 1024
        del args[i:i + 2]
    from prg32.utilities import env_variables  # noqa: E402
    env_variables.FALLBACK_CART_RAM_SIZE = ram
    for mod in ("prg32.cartridge.build_cartridge", "prg32.utilities.runtime_handler"):
        importlib.import_module(mod).FALLBACK_CART_RAM_SIZE = ram

# Declare the oldest ABI every host accepts. A portable cartridge names one
# ABI hash in its header and each host accepts its own hash plus a list of
# older, compatible ones. The PRG32 firmware (ABI 1.20, 2026-12) accepts every
# hash from 1.0 on, but PRG32-QT and PRG32-iOS stop at ABI 1.18 (0x09996dc8,
# 182 entries): a cartridge stamped with the SDK's current hash is refused
# there. Galleria 2007 calls nothing past entry 181, so it is stamped with the
# 1.18 hash, and the stubs offered to the linker are cut to that prefix: a call
# of a newer entry (the microSD files of ABI 1.19, for example) does not link
# instead of failing on a host. G2007_ABI=current keeps the SDK's own hash.
TARGET_ABI = {"1.18": (0x09996DC8, 182)}
target = os.environ.get("G2007_ABI", "1.18")
if target != "current" and args[:2] == ["cartridge", "build"]:
    from prg32.abi import abi_generated  # noqa: E402
    abi_hash, entries = TARGET_ABI[target]
    if abi_hash != abi_generated.ABI_HASH and abi_hash not in abi_generated.COMPATIBLE_ABI_HASHES:
        raise SystemExit(f"PRG32 checkout does not accept ABI {target} cartridges")
    build_mod = importlib.import_module("prg32.cartridge.build_cartridge")
    build_mod.ABI_HASH = abi_hash
    build_mod.IMPORT_NAMES = list(abi_generated.IMPORT_NAMES[:entries])

from prg32 import prg32  # noqa: E402

prg32.main(args)
