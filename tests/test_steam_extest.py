#!/usr/bin/env python3
"""Exercise the Wayland preload decision without launching Steam."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "rootfs/usr/bin/skorion-steam"


class SteamExtestTest(unittest.TestCase):
    def launch(self, session, native, multilib):
        with tempfile.TemporaryDirectory() as scratch:
            tmp = Path(scratch)
            native_file = tmp / "extest64.so"
            multilib_file = tmp / "extest32.so"
            for present, path in ((native, native_file), (multilib, multilib_file)):
                if present:
                    path.touch()
            stub = r"""#!/usr/bin/env python3
import json
import pathlib
import sys
if pathlib.Path(sys.argv[0]).name == 'env':
    print(json.dumps(sys.argv[1:]))
else:
    print(json.dumps(['direct', *sys.argv[1:]]))
"""
            for name, contents in (("steam", stub), ("env", stub), ("switcherooctl", "#!/bin/sh\necho 'Device: 0'\n")):
                command = tmp / name
                command.write_text(contents)
                command.chmod(0o755)
            # Avoid dependencies on system Steam or root-owned paths. Keep the
            # literal loader token intact and inspect it at the exec boundary.
            script = tmp / "launcher"
            script.write_text(LAUNCHER.read_text()
                              .replace("/usr/lib/libextest.so", str(native_file))
                              .replace("/usr/lib32/libextest.so", str(multilib_file))
                              .replace("/usr/lib/steam/steam", str(tmp / "steam")))
            env = dict(os.environ, HOME=scratch, PATH=f"{scratch}:{os.environ['PATH']}",
                       XDG_SESSION_TYPE=session)
            env.pop("LD_PRELOAD", None)
            env.pop("LIB", None)
            result = json.loads(subprocess.check_output(
                ["bash", str(script), "steam://open/library", "an arg"], env=env, text=True
            ))
            return result, str(tmp / "steam")

    def test_wayland_passes_unexpanded_loader_token(self):
        result, steam = self.launch("wayland", True, True)
        self.assertEqual(result, ["LD_PRELOAD=/usr/$LIB/libextest.so", steam, "", "",
                                  "steam://open/library", "an arg"])

    def test_no_preload_without_complete_pair(self):
        for native, multilib in ((False, False), (True, False), (False, True)):
            with self.subTest(native=native, multilib=multilib):
                result, _ = self.launch("wayland", native, multilib)
                self.assertEqual(result, ["direct", "", "", "steam://open/library", "an arg"])

    def test_x11_does_not_preload(self):
        result, _ = self.launch("x11", True, True)
        self.assertEqual(result, ["direct", "", "", "steam://open/library", "an arg"])


if __name__ == "__main__":
    unittest.main()
