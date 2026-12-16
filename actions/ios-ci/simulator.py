#!/usr/bin/env python3
#
# Copyright (c) 2026.
# valo.media GmbH
# All rights reserved.
#

"""Create the caller's exact simulator device on an available iOS runtime."""

from __future__ import annotations

import json
import os
import subprocess
import sys


def _list(kind: str) -> list[dict]:
    result = subprocess.run(
        ["xcrun", "simctl", "list", "--json", kind],
        check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)[kind]


def _version(runtime: dict) -> tuple[int, ...]:
    return tuple(int(part) for part in runtime["version"].split("."))


def create() -> None:
    """Export IOS_CI_SIMULATOR_UDID without substituting another device type.

    Prefer the newest available iOS runtime supporting the requested device.
    When runtime compatibility metadata is absent, let simctl validate it.
    """
    device_name = os.environ.get("IOS_CI_SIMULATOR_DEVICE", "")
    simulator_name = os.environ.get("IOS_CI_SIMULATOR_NAME", "")
    if not device_name.strip():
        raise ValueError("simulator-device must be a nonempty device name.")
    if not simulator_name.strip():
        raise ValueError("simulator-name must be nonempty.")

    devices = _list("devicetypes")
    device = next((item for item in devices if item["name"] == device_name), None)
    if device is None:
        names = ", ".join(item["name"] for item in devices)
        raise ValueError(f"Unknown simulator-device {device_name!r}. Available devices: {names}")

    runtimes = [
        runtime for runtime in _list("runtimes")
        if runtime.get("isAvailable", False)
        and runtime["identifier"].startswith("com.apple.CoreSimulator.SimRuntime.iOS-")
    ]
    compatible = [
        runtime for runtime in runtimes
        if not runtime.get("supportedDeviceTypes")
        or any(item["identifier"] == device["identifier"] for item in runtime["supportedDeviceTypes"])
    ]
    if not compatible:
        names = ", ".join(runtime["name"] for runtime in runtimes) or "none"
        raise ValueError(f"No available iOS runtime supports {device_name!r}. Available iOS runtimes: {names}")

    runtime = max(compatible, key=_version)
    result = subprocess.run(
        ["xcrun", "simctl", "create", simulator_name, device["identifier"], runtime["identifier"]],
        check=True, capture_output=True, text=True,
    )
    udid = result.stdout.strip()
    if not udid or "\n" in udid or "\r" in udid:
        raise ValueError("simctl did not return a simulator UDID.")
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as output:
        output.write(f"IOS_CI_SIMULATOR_UDID={udid}\n")
    print(f"Created {simulator_name} ({udid}) using {device_name} on {runtime['name']}.")


def main() -> int:
    """Run simulator creation with actionable runner diagnostics on failure."""
    try:
        create()
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        print(f"::error::{error}", file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
