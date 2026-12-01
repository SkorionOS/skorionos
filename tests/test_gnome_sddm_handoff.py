"""Exercise the GNOME SDDM hook with isolated seat, DRM and user bus state."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import unittest


REPO = Path(__file__).resolve().parents[1]
OVERLAY = REPO / "postcopy/gnome"
HELPER = OVERLAY / "usr/lib/skorion-gnome-handoff"
AUTOLOGIN = OVERLAY / "usr/lib/skorion-gnome-autologin"
PROBE = REPO / "rootfs/usr/lib/skorion-session-probe"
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
        self.assertTrue(os.access(AUTOLOGIN, os.X_OK))
        self.assertTrue(PROBE.is_file())
        for name in ("plasma", "hyprland", "cinnamon", "cosmic"):
            self.assertFalse((REPO / "postcopy" / name / "usr/lib/skorion-gnome-autologin").exists())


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
        (self.root / "drm/1").mkdir(parents=True)
        self.clients = self.root / "drm/1/clients"
        self.clients.write_text("command tgid dev master\n")
        # This fake bus is a flag. Only the predicate is changed; systemctl
        # stays behind the production setpriv/timeout path with a fake command.
        (self.root / "bus").touch()

        self.autologin = self.root / "autologin"
        self.lock = self.root / "autologin.lock"
        self.autologin.write_text(AUTOLOGIN.read_text()
            .replace("/etc/sddm.conf.d/zz-skorionos-autologin.conf", str(self.config))
            .replace("/run/skorion-gnome-autologin.lock", str(self.lock)))
        script = HELPER.read_text().replace("/usr/lib/skorion-gnome-autologin", str(self.autologin))
        script = script.replace("/usr/lib/skorion-session-probe", str(PROBE))
        script = script.replace("/sys/kernel/debug/dri", str(self.root / "drm")).replace("/dev/dri", str(self.root))
        script = script.replace('/run/user/$(id -u gamer)', str(self.root)).replace('[[ -S ', '[[ -f ')
        self.script = self.root / "handoff"
        self.script.write_text(script)

        self.set_shim("loginctl", """case "$1" in
            show-seat) printf 'seat\n' >> "$EVENTS"; cat "$SEAT" ;;
            show-session) case "$2" in
                7) echo wayland ;;
                11) echo tty ;;
                *) exit 1 ;;
            esac ;;
            *) exit 1 ;;
        esac""")
        self.set_shim("setpriv", 'printf "stop %s\n" "$*" >> "$EVENTS"')
        self.env = dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}",
                        EVENTS=str(self.events), SEAT=str(self.seat),
                        AUTOLOGIN=str(self.autologin), LOCK_EVENTS=str(self.root / "lock-events"))

    def set_shim(self, name, body):
        shim = self.root / name
        shim.write_text(f"#!/bin/sh\n{body}\n")
        shim.chmod(0o755)

    def select(self, session):
        subprocess.run(["bash", str(self.autologin), session], env=self.env, check=True, timeout=4)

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

    def test_tty_does_not_block_graphical_handoff(self):
        self.seat.write_text("11\n")
        process = self.start_hook()
        output, errors = process.communicate(timeout=4)
        self.assertEqual(process.returncode, 0, errors)
        self.assertIn("DRM master released", output)
        self.assertIn("stop ", self.events.read_text())
        self.assertEqual(self.config.read_text(), DESKTOP)

    def test_missing_drm_state_is_unknown_not_busy(self):
        self.clients.unlink()
        process = self.start_hook()
        output, errors = process.communicate(timeout=4)
        self.assertEqual(process.returncode, 0, errors)
        self.assertNotIn("DRM master released", output)
        self.assertIn("DRM ownership unavailable", errors)
        self.assertIn("stop ", self.events.read_text())
        self.assertEqual(self.config.read_text(), DESKTOP)

    def test_drm_busy_on_one_card_even_if_other_card_unknown(self):
        (self.root / "card0").symlink_to("/dev/null")
        self.clients.write_text("command tgid dev master\nlogind 42 1 y\n")
        self.assertEqual(self.probe("drm"), 1)
        self.clients.write_text("different debugfs header\n")
        self.assertEqual(self.probe("drm"), 2)

    def test_graphical_session_lookup_failure_is_unknown(self):
        self.seat.write_text("99\n")
        self.assertEqual(self.probe("seat"), 2)

    def probe(self, mode):
        if mode == "drm":
            args = ["skorion_probe_drm_master", str(self.root), str(self.root / "drm")]
        else:
            args = ["skorion_probe_graphical_seat", "seat0"]
        return subprocess.run(["bash", "-c", 'source "$1"; shift; "$@"', "_", str(PROBE), *args],
                              env=self.env, timeout=4).returncode

    def test_confirmed_busy_drm_times_out_to_steam(self):
        self.clients.write_text("command tgid dev master\nlogind 42 1 y\n")
        process = self.start_hook()
        output, errors = process.communicate(timeout=17)
        self.assertEqual(process.returncode, 0, errors)
        self.assertNotIn("DRM master released", output)
        self.assertIn("restoring Steam", errors)
        self.assertNotIn("stop ", self.events.read_text())
        self.assertTrue(self.config.read_text().startswith(STEAM))

    def test_new_selection_is_not_restored_even_when_the_mode_is_identical(self):
        self.select("gnome-session-oneshot")
        original = self.config.read_text()
        self.seat.write_text("7\n")
        process = self.start_hook()
        self.wait_for_seat_checks(2)
        self.select("gnome-session-oneshot")
        replacement = self.config.read_text()
        self.assertNotEqual(original, replacement)
        self.assertTrue(replacement.startswith(DESKTOP))
        _, errors = process.communicate(timeout=4)
        self.assertEqual(process.returncode, 0, errors)
        self.assertEqual(self.config.read_text(), replacement)
        self.assertNotIn("stop ", self.events.read_text())

    def test_fallback_revalidates_after_waiting_for_writer_lock(self):
        self.select("gnome-session-oneshot")
        self.seat.write_text("7\n")
        self.set_shim("flock", """if [ "${TEST_FALLBACK_WRITE:-0}" = 1 ]; then
            printf 'lock\n' >> "$LOCK_EVENTS"
            if [ "$(wc -l < "$LOCK_EVENTS")" = 2 ]; then
                TEST_FALLBACK_WRITE=0 bash "$AUTOLOGIN" gnome-session || exit 1
            fi
        fi
        exec /usr/bin/flock "$@"
        """)
        self.env["TEST_FALLBACK_WRITE"] = "1"
        process = self.start_hook()
        _, errors = process.communicate(timeout=17)
        self.assertEqual(process.returncode, 0, errors)
        self.assertNotIn("restoring Steam", errors)
        self.assertIn("Session=gnome-session\n", self.config.read_text())

    def test_shared_writers_choose_helper_only_when_installed(self):
        for script_name in ("skorion-session-only-update", "skorion-session-use-sddm"):
            p = self.root / script_name
            p.write_text((REPO / "rootfs/usr/bin" / script_name).read_text()
                .replace("/etc/sddm.conf.d/zz-skorionos-autologin.conf", str(self.config))
                .replace("/usr/lib/skorion-gnome-autologin", str(self.autologin)))
            self.set_shim("systemctl", 'printf "systemctl %s\n" "$*" >> "$EVENTS"')
            self.set_shim("setsid", 'printf "setsid\n" >> "$EVENTS"')
            for gnome in (False, True):
                with self.subTest(command=script_name, gnome=gnome):
                    self.autologin.chmod(0o755 if gnome else 0o644)
                    self.config.write_text(DESKTOP)
                    self.events.write_text("")
                    subprocess.run(["bash", str(p), "gamescope-session-steam"], env=self.env,
                                   check=True, timeout=4, capture_output=True, text=True)
                    if gnome:
                        self.assertTrue(self.config.read_text().startswith(STEAM + "; SkorionRequest="))
                    else:
                        self.assertEqual(self.config.read_text(), STEAM)
                    self.assertEqual(self.events.read_text(), "systemctl enable sddm\nsetsid\n"
                                     if script_name.endswith("use-sddm") else "")


if __name__ == "__main__":
    unittest.main()
