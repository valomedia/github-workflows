# Copyright (c) 2026.
# valo.media GmbH
# All rights reserved.

"""Test exact simulator selection without requiring Xcode or a macOS host."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import simulator


class SimulatorTests(unittest.TestCase):
    """Keep device selection explicit while selecting a compatible installed runtime."""

    def setUp(self):
        """Provide an isolated GITHUB_ENV file and fake simctl inventory."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "env"
        self.env = patch.dict(os.environ, {
            "IOS_CI_SIMULATOR_DEVICE": "iPhone 16",
            "IOS_CI_SIMULATOR_NAME": "App CI iPhone",
            "GITHUB_ENV": str(self.output),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.devices = [
            {"name": "iPhone 16", "identifier": "phone-16"},
            {"name": "iPhone 99 Pro Max", "identifier": "phone-99"},
            {"name": "iPad Pro", "identifier": "ipad"},
        ]
        self.runtimes = [self.runtime("26.9"), self.runtime("26.10")]
        self.calls = []
        self.fail_create = False

        def run(arguments, **kwargs):
            self.assertIs(kwargs.get("check"), True)
            self.calls.append(arguments)
            if arguments[2] == "list":
                kind = arguments[-1]
                data = self.devices if kind == "devicetypes" else self.runtimes
                return subprocess.CompletedProcess(arguments, 0, json.dumps({kind: data}))
            if arguments[2] == "create" and self.fail_create:
                raise subprocess.CalledProcessError(1, arguments, stderr="simulator creation failed")
            return subprocess.CompletedProcess(arguments, 0, "requested-device-udid\n")

        mock = patch.object(simulator.subprocess, "run", side_effect=run)
        mock.start()
        self.addCleanup(mock.stop)

    @staticmethod
    def runtime(version, *, available=True, supported=None):
        """Return a runtime with the fields supplied by simctl."""
        value = {
            "name": f"iOS {version}", "version": version, "isAvailable": available,
            "identifier": "com.apple.CoreSimulator.SimRuntime.iOS-" + version.replace(".", "-"),
        }
        if supported is not None:
            value["supportedDeviceTypes"] = [{"identifier": item} for item in supported]
        return value

    def test_exact_device_and_newest_numeric_runtime(self):
        """Use the requested model rather than the newest iPhone in the inventory."""
        simulator.create()
        self.assertEqual(self.calls[-1], [
            "xcrun", "simctl", "create", "App CI iPhone", "phone-16",
            "com.apple.CoreSimulator.SimRuntime.iOS-26-10",
        ])
        self.assertEqual(self.output.read_text(), "IOS_CI_SIMULATOR_UDID=requested-device-udid\n")

    def test_missing_or_blank_device_never_auto_selects(self):
        """Reject empty and whitespace inputs before invoking simctl."""
        for value in ("", " \t\n"):
            with self.subTest(value=value), patch.dict(os.environ, {"IOS_CI_SIMULATOR_DEVICE": value}):
                with self.assertRaisesRegex(ValueError, "simulator-device must be"):
                    simulator.create()
        self.assertEqual(self.calls, [])

    def test_unknown_device_lists_available_names_without_creating(self):
        """Expose a useful configuration error rather than choosing another model."""
        with patch.dict(os.environ, {"IOS_CI_SIMULATOR_DEVICE": "iPhone 999"}):
            with self.assertRaisesRegex(ValueError, "Available devices: iPhone 16"):
                simulator.create()
        self.assertFalse(any(call[2] == "create" for call in self.calls))
        self.assertFalse(self.output.exists())

    def test_only_available_ios_runtimes_are_considered(self):
        """Do not choose unavailable or non-iOS runtimes even when they are newer."""
        tv = self.runtime("99.0")
        tv["identifier"] = "com.apple.CoreSimulator.SimRuntime.tvOS-99-0"
        self.runtimes.extend([tv, self.runtime("100.0", available=False)])
        simulator.create()
        self.assertEqual(self.calls[-1][-1], "com.apple.CoreSimulator.SimRuntime.iOS-26-10")

    def test_compatible_runtime_is_selected_without_changing_device(self):
        """Respect supportedDeviceTypes when it excludes the caller's device."""
        self.runtimes = [
            self.runtime("26.0", supported=["phone-16"]),
            self.runtime("27.0", supported=["phone-99"]),
        ]
        simulator.create()
        self.assertEqual(self.calls[-1][-2:], ["phone-16", "com.apple.CoreSimulator.SimRuntime.iOS-26-0"])

    def test_no_compatible_or_installed_runtime_fails(self):
        """Fail before creation when no installed runtime can satisfy the request."""
        for runtimes in ([], [self.runtime("27.0", supported=["phone-99"])], [self.runtime("27.0", available=False)]):
            with self.subTest(runtimes=runtimes):
                self.runtimes = runtimes
                with self.assertRaisesRegex(ValueError, "No available iOS runtime supports"):
                    simulator.create()
        self.assertFalse(any(call[2] == "create" for call in self.calls))

    def test_ipad_is_allowed_when_explicitly_requested(self):
        """Avoid imposing iPhone-only defaults on other iOS applications."""
        with patch.dict(os.environ, {"IOS_CI_SIMULATOR_DEVICE": "iPad Pro"}):
            simulator.create()
        self.assertEqual(self.calls[-1][-2], "ipad")

    def test_creation_failure_does_not_publish_a_udid(self):
        """Let native creation errors fail the job rather than publishing stale state."""
        self.fail_create = True
        with patch("sys.stderr"):
            self.assertEqual(simulator.main(), 1)
        self.assertEqual(self.calls[-1], [
            "xcrun", "simctl", "create", "App CI iPhone", "phone-16",
            "com.apple.CoreSimulator.SimRuntime.iOS-26-10",
        ])
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
