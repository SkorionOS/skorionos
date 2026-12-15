import fnmatch
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

import yaml


REPO = Path(__file__).resolve().parents[1]
INSTALL = REPO / 'rootfs/extra/rog-xbox-ally-x20/install.py'


class AllyX20Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.devices = self.root / 'usr/share/inputplumber/devices'
        self.manager = self.root / 'usr/share/steamos-manager/devices'
        self.hwdb = self.root / 'usr/lib/udev/hwdb.d/60-inputplumber-autostart.hwdb'
        self.speaker = self.root / 'usr/share/alsa/ucm2/sof-soundwire/tas2783.conf'
        self.setup = self.root / 'usr/bin/sk-first-setup'
        self.hue = self.root / 'usr/local/share/sk-pre/decky-plugins/HueSync/py_modules/huesync.py'
        for path in (self.devices, self.manager, self.hwdb.parent, self.setup.parent, self.hue.parent):
            path.mkdir(parents=True)
        self.ally = self.devices / '50-rog_xbox_ally.yaml'
        self.ally.write_text('version: 1\nmatches:\n' + ''.join(
            f'  - dmi_data:\n      board_name: {board}\n      sys_vendor: ASUSTeK COMPUTER INC.\n'
            for board in ('RC73XA', 'RC73YA')) + '\nsource_devices: []\ncapability_map_id: aly2\n')
        self.hwdb.write_text('dmi:*svnASUSTeKCOMPUTERINC.:*rnRC73XA:*\n USE_INPUTPLUMBER=1\n')
        self.setup.write_text('function led_support() {\n    [[ $VENDOR == "ASUSTeK COMPUTER INC." ]]\n}\n')
        self.hue.write_text('''class LedControl:
    def _get_device(self):
        if SYS_VENDOR == "ASUSTeK COMPUTER INC.":
            return AsusLEDDevice()
''')

    def install(self):
        subprocess.run([sys.executable, INSTALL, self.root], check=True)

    def test_image_installs_after_plugin_extraction(self):
        build = (REPO / 'all-install.sh').read_text()
        self.assertIn('python /extra/rog-xbox-ally-x20/install.py /', build.split('postinstall_download\n', 1)[1])

    def test_controller_power_and_audio(self):
        original = self.ally.read_bytes()
        self.install()
        self.assertEqual(original, self.ally.read_bytes())
        pad = (self.root / 'etc/inputplumber/devices.d/50-rog_xbox_ally_rc74xa.yaml').read_text()
        expected = yaml.safe_load(original)
        expected['matches'] = [{'dmi_data': {'board_name': 'RC74XA', 'sys_vendor': 'ASUS'}}]
        self.assertEqual(yaml.safe_load(pad), expected)
        pattern, flag = (self.root / 'etc/udev/hwdb.d/61-skorion-rc74xa.hwdb').read_text().splitlines()[-2:]
        self.assertEqual(flag, ' USE_INPUTPLUMBER=1')
        for vendor, board in [('ASUS', 'RC74XA'), ('ASUS', 'RC74XA2'), ('Other', 'RC74XA')]:
            self.assertEqual(fnmatch.fnmatchcase(f'dmi:bvnX:svn{vendor}:pnX:rn{board}:rvr1:', pattern),
                             (vendor, board) == ('ASUS', 'RC74XA'))
        power = tomllib.loads((self.manager / 'rog-xbox-ally-x-rc74xa.toml').read_text())
        self.assertEqual(power['device'][0]['dmi'], {'sys_vendor': 'ASUS', 'board_name': 'RC74XA'})
        self.assertEqual(power['tdp_limit']['firmware_attribute'],
                         {'attribute': 'asus-armoury', 'performance_profile': 'performance'})
        self.assertNotIn('gpu_power_profile', power)
        ucm = self.speaker.read_text()
        self.assertIn('"hw:${CardId},2"', ucm)
        for channel in ('Left Spk', 'Right Spk', 'Left Spk2', 'Right Spk2'):
            self.assertIn(f"name='{channel} Switch' on", ucm)
            self.assertIn(f"name='{channel} Switch' off", ucm)

    def test_fallback_uses_x20_imu_orientation(self):
        profile = yaml.safe_load(self.ally.read_text())
        profile['source_devices'] = [
            {'group': 'gamepad', 'hidraw': {'vendor_id': 0x0b05, 'product_id': 0x1b4c, 'interface_num': 2}},
            {'group': 'imu', 'iio': {'name': 'bmi323-imu'}, 'config': {'imu': {'mount_matrix': {
                'x': [1, 0, 0], 'y': [0, 0, 1], 'z': [0, 1, 0],
            }}}},
        ]
        self.ally.write_text(yaml.safe_dump(profile))
        self.install()
        pad = self.root / 'etc/inputplumber/devices.d/50-rog_xbox_ally_rc74xa.yaml'
        fallback = yaml.safe_load(pad.read_text())
        self.assertEqual(yaml.safe_load(self.ally.read_text()), profile)
        self.assertEqual(fallback['capability_map_id'], 'aly2')
        self.assertEqual(fallback['source_devices'][0], profile['source_devices'][0])
        self.assertEqual(fallback['source_devices'][1]['config']['imu']['mount_matrix'], {
            'x': [-1, 0, 0], 'y': [0, -1, 0], 'z': [0, 0, 1],
        })

    def test_setup_and_huesync_agree(self):
        self.setup.write_text(self.setup.read_text() + '\n# Other setup steps for RC74XA\n')
        self.install()
        patched = (self.setup.read_bytes(), self.hue.read_bytes())
        self.install()
        self.assertEqual(patched, (self.setup.read_bytes(), self.hue.read_bytes()))
        board_path = self.root / 'board_name'
        setup = self.setup.read_text().replace('/sys/class/dmi/id/board_name', str(board_path))
        hue = self.hue.read_text().replace('/sys/class/dmi/id/board_name', str(board_path))
        for vendor, board, expected in [('ASUS', 'RC74XA', 'ally'), ('ASUS', 'RC74XB', None),
                                        ('Other', 'RC74XA', None), ('ASUS', None, None),
                                        ('ASUSTeK COMPUTER INC.', 'RC73XA', 'asus'),
                                        ('ASUSTeK COMPUTER INC.', 'RC73YA', 'asus')]:
            with self.subTest(vendor=vendor, board=board):
                if board:
                    board_path.write_text(board + '\n')
                else:
                    board_path.unlink()
                result = subprocess.run(['bash', '-c', setup + '\nVENDOR=$1; led_support', 'test', vendor])
                self.assertEqual(result.returncode, 0 if expected else 1)
                scope = dict(os=os, SYS_VENDOR=vendor, AllyLEDDevice=lambda: 'ally', AsusLEDDevice=lambda: 'asus')
                exec(hue, scope)
                self.assertEqual(scope['LedControl']()._get_device(), expected)

    def test_other_vendor_and_comments_do_not_suppress_the_fallback(self):
        self.ally.write_text(self.ally.read_text().replace('RC73YA', 'RC74XA').replace('\n\nsource', '\nsource'))
        self.hwdb.write_text('dmi:*svnOther:*rnRC74XA:*\n USE_INPUTPLUMBER=1\n')
        (self.manager / 'other.toml').write_text('# RC74XA\n')
        self.install()
        self.assertTrue((self.root / 'etc/inputplumber/devices.d/50-rog_xbox_ally_rc74xa.yaml').exists())
        self.assertTrue((self.root / 'etc/udev/hwdb.d/61-skorion-rc74xa.hwdb').exists())
        self.assertTrue((self.manager / 'rog-xbox-ally-x-rc74xa.toml').exists())

    def test_unknown_plugin_layout_does_not_enable_partial_support(self):
        original = self.setup.read_bytes()
        self.hue.write_text('class NewController: pass\n')
        self.install()
        self.assertEqual(original, self.setup.read_bytes())

    def test_native_support_takes_precedence(self):
        native = self.devices / '50-rog_xbox_ally_x20.yaml'
        native.write_text('matches:\n  - dmi_data:\n      board_name: RC74XA\n      sys_vendor: ASUS\n')
        self.hwdb.write_text('dmi:*svnASUS:*rnRC74XA:*\n USE_INPUTPLUMBER=1\n')
        (self.manager / 'rog-ally-series.toml').write_text(
            '[[device]]\ndmi.sys_vendor = "ASUS"\ndmi.board_name = "RC74XA"\n')
        self.speaker.parent.mkdir(parents=True)
        self.speaker.write_text('native')
        self.hue.unlink()  # predownload allows missing optional plugins
        self.install()
        self.assertFalse((self.root / 'etc/inputplumber/devices.d/50-rog_xbox_ally_rc74xa.yaml').exists())
        self.assertFalse((self.root / 'etc/udev/hwdb.d/61-skorion-rc74xa.hwdb').exists())
        self.assertFalse((self.manager / 'rog-xbox-ally-x-rc74xa.toml').exists())
        self.assertEqual(self.speaker.read_text(), 'native')
