"""Exercise the GNOME SDDM hook with isolated seat, DRM and user bus state."""

import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest


REPO = Path(__file__).resolve().parents[1]
OVERLAY = REPO / "postcopy/gnome"
HELPER = OVERLAY / "usr/lib/skorion-gnome-handoff"
DROPIN = OVERLAY / "usr/lib/systemd/system/sddm.service.d/40-skorion-gnome-handoff.conf"
DESKTOP = "[Autologin]\nSession=gnome-session-oneshot\n"
STEAM = "[Autologin]\nSession=gamescope-session-steam\n"


class GnomeSddmPackagingTests(unittest.TestCase):
    def test_only_gnome_images_ship_the_executable_dropin(self):
        for manifest in sorted((REPO / "branch").glob("manifest-*")):
            with self.subTest(manifest=manifest.name):
                overlays = re.search(r'export POSTCOPY="(.*?)"', manifest.read_text(), re.DOTALL)
                self.assertEqual("gnome" in overlays.group(1).split(), manifest.name.startswith("manifest-gnome"))
        self.assertIn("ExecStartPre=/usr/lib/skorion-gnome-handoff", DROPIN.read_text().splitlines())
        self.assertTrue(os.access(HELPER, os.X_OK))


@unittest.skipUnless(all(shutil.which(tool) for tool in ("bash", "timeout")), "Bash and timeout are required")
class GnomeSddmHandoffTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = self.root / "autologin.conf"
        self.config.write_text(DESKTOP)
        self.seat = self.root / "seat"
        self.seat.write_text("")
        self.events = self.root / "events"
        self.events.touch()
        (self.root / "card1").symlink_to("/dev/null")
        self.clients = self.root / "clients-1"
        self.clients.write_text("command tgid dev master\n")
        bus = socket.socket(socket.AF_UNIX)
        self.addCleanup(bus.close)
        bus.bind(str(self.root / "bus"))

        script = HELPER.read_text().replace("/etc/sddm.conf.d/zz-skorionos-autologin.conf", str(self.config))
        script = script.replace("/dev/dri/card", f"{self.root}/card")
        script = script.replace('/sys/kernel/debug/dri/${card##*/card}/clients', f'{self.root}/clients-${{card##*/card}}')
        script = script.replace('/run/user/$(id -u gamer)', str(self.root))
        self.script = self.root / "handoff"
        self.script.write_text(script)

        commands = {
            "loginctl": 'printf "seat\n" >> "$EVENTS"; cat "$SEAT"',
            "setpriv": 'printf "stop %s\n" "$*" >> "$EVENTS"',
        }
        for name, body in commands.items():
            shim = self.root / name
            shim.write_text(f"#!/bin/sh\n{body}\n")
            shim.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}",
                        EVENTS=str(self.events), SEAT=str(self.seat))

    def start_hook(self):
        process = subprocess.Popen(["bash", str(self.script)], env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def reap():
            if process.poll() is None:
                process.kill()
            process.communicate()

        self.addCleanup(reap)
        return process

    def wait_for_seat_checks(self, minimum):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if self.events.read_text().splitlines().count("seat") >= minimum:
                return
            time.sleep(0.03)
        self.fail("The hook stopped checking the previous seat")

    def test_steam_login_does_not_probe_the_seat_or_stop_user_units(self):
        self.config.write_text(STEAM)
        process = self.start_hook()
        output, errors = process.communicate(timeout=4)
        self.assertEqual(process.returncode, 0, errors)
        self.assertEqual(output + self.events.read_text(), "")
        self.assertEqual(self.config.read_text(), STEAM)

    def test_stops_old_graphical_units_only_after_seat_and_drm_clear(self):
        self.seat.write_text("7\n")
        self.clients.write_text("command tgid dev master\nlogind 42 1 y\n")
        process = self.start_hook()
        self.wait_for_seat_checks(2)
        self.assertNotIn("stop ", self.events.read_text())
        self.seat.write_text("")
        self.wait_for_seat_checks(4)
        self.assertNotIn("stop ", self.events.read_text())
        self.clients.write_text("command tgid dev master\n")
        output, errors = process.communicate(timeout=4)
        self.assertEqual(process.returncode, 0, errors)
        self.assertRegex(self.events.read_text(),
                         r"stop .*systemctl --user --no-ask-password stop graphical-session.target gamescope-session-plus@steam.service\n$")
        self.assertLess(output.index("DRM master released"), output.index("old user graphical session stopped"))
        self.assertEqual(self.config.read_text(), DESKTOP)

    def test_missing_drm_state_times_out_to_steam(self):
        self.clients.unlink()
        process = self.start_hook()
        output, errors = process.communicate(timeout=17)
        self.assertEqual(process.returncode, 0, errors)
        self.assertNotIn("DRM master released", output)
        self.assertIn("restoring Steam", errors)
        self.assertNotIn("stop ", self.events.read_text())
        self.assertEqual(self.config.read_text(), STEAM)
