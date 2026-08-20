#!/usr/bin/env python3
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def transform_rustc_args(
    args: list[str],
    override_crate: str | None,
    override_rlib: str | None,
) -> list[str]:
    """Rewrites --extern for override_crate to point to override_rlib."""
    if not override_crate or not override_rlib:
        return list(args)

    new_args: list[str] = []
    i = 0
    override_path = str(Path(override_rlib).resolve())
    replaced = False

    while i < len(args):
        arg = args[i]
        if arg == "--extern" and i + 1 < len(args):
            next_arg = args[i + 1]
            if next_arg == override_crate or next_arg.startswith(f"{override_crate}="):
                new_args.extend(["--extern", f"{override_crate}={override_path}"])
                replaced = True
            else:
                new_args.extend(["--extern", next_arg])
            i += 2
        elif arg.startswith(f"--extern={override_crate}=") or (
            arg == f"--extern={override_crate}"
        ):
            new_args.append(f"--extern={override_crate}={override_path}")
            replaced = True
            i += 1
        else:
            new_args.append(arg)
            i += 1

    if replaced:
        override_parent = str(Path(override_rlib).resolve().parent)
        dep_flag = f"dependency={override_parent}"
        has_dep = False
        for j, a in enumerate(new_args):
            if a == "-L" and j + 1 < len(new_args) and new_args[j + 1] == dep_flag:
                has_dep = True
                break
            if a in (f"-L {dep_flag}", f"-L{dep_flag}"):
                has_dep = True
                break
        if not has_dep:
            new_args.extend(["-L", dep_flag])

    return new_args


def main() -> int:
    if len(sys.argv) < 2:
        return 1

    rustc_bin = sys.argv[1]
    raw_args = sys.argv[2:]

    override_crate = os.environ.get("TEST_OVERRIDE_CRATE")
    override_rlib = os.environ.get("TEST_OVERRIDE_RLIB")

    final_args = transform_rustc_args(raw_args, override_crate, override_rlib)
    proc = subprocess.run([rustc_bin, *final_args], check=False)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
