"""Fill gaps in the packaged ROG Xbox Ally X20 support at image build time."""

from pathlib import Path
import re
import shutil
import sys
import tomllib

import yaml


HERE = Path(__file__).parent
ROOT = Path(sys.argv[1])
DMI = {'board_name': 'RC74XA', 'sys_vendor': 'ASUS'}


def install(name, directory):
    directory.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(HERE / name, directory / name)


def has_x20(directory, pattern, parse, section, key):
    for path in directory.glob(pattern):
        text = path.read_text()
        if 'RC74XA' not in text:
            continue
        for entry in (parse(text) or {}).get(section, []):
            if DMI.items() <= entry.get(key, {}).items():
                return True
    return False


# Keep the package's Xbox Ally sources, capability map and targets until it ships an X20 profile.
devices = ROOT / 'usr/share/inputplumber/devices'
if not has_x20(devices, '*.yaml', yaml.safe_load, 'matches', 'dmi_data'):
    profile = yaml.safe_load((devices / '50-rog_xbox_ally.yaml').read_text())
    profile['matches'] = [{'dmi_data': DMI}]
    # The RC73 matrix swaps Y and Z. Use the measured X20 orientation (ShadowBlip/InputPlumber@043210ca).
    for source in profile['source_devices']:
        if source.get('iio', {}).get('name') == 'bmi323-imu':
            imu = source.setdefault('config', {}).setdefault('imu', {})
            imu['mount_matrix'] = {'x': [-1, 0, 0], 'y': [0, -1, 0], 'z': [0, 0, 1]}
    overrides = ROOT / 'etc/inputplumber/devices.d'
    overrides.mkdir(parents=True, exist_ok=True)
    (overrides / '50-rog_xbox_ally_rc74xa.yaml').write_text(yaml.safe_dump(profile, sort_keys=False))

hwdb = ROOT / 'usr/lib/udev/hwdb.d/60-inputplumber-autostart.hwdb'
if not re.search(r'^dmi:.*svnASUS:.*rnRC74XA:', hwdb.read_text(), re.MULTILINE):
    install('61-skorion-rc74xa.hwdb', ROOT / 'etc/udev/hwdb.d')

manager = ROOT / 'usr/share/steamos-manager/devices'
if not has_x20(manager, '*.toml', tomllib.loads, 'device', 'dmi'):
    install('rog-xbox-ally-x-rc74xa.toml', manager)

# alsa-project/alsa-ucm-conf@182d0122, ucm2/sof-soundwire/tas2783.conf
soundwire = ROOT / 'usr/share/alsa/ucm2/sof-soundwire'
if not (soundwire / 'tas2783.conf').exists():
    install('tas2783.conf', soundwire)
    install('ALSA-LICENSE', ROOT / 'usr/share/licenses/skorionos/tas2783')


# Keep the optional plugin and its first-boot selector in sync. The generic
# ROG list in sk-first-setup is also used by HHD, so only extend led_support.
setup = ROOT / 'usr/bin/sk-first-setup'
hue = ROOT / 'usr/local/share/sk-pre/decky-plugins/HueSync/py_modules/huesync.py'
if hue.is_file():
    setup_text, hue_text = setup.read_text(), hue.read_text()
    led = 'function led_support() {'
    asus = '        if SYS_VENDOR == "ASUSTeK COMPUTER INC.":'
    if setup_text.count(led) != 1 or hue_text.count(asus) != 1:
        print('Skipping X20 lighting patch: unknown setup or HueSync layout', file=sys.stderr)
    else:
        selector = setup_text.split(led, 1)[1].split('\n}', 1)[0]
        backend = hue_text.partition('def _get_device(')[2].split('\n    def ', 1)[0]
        if not re.search(r'^[^#\n]*RC74XA\b', backend, re.MULTILINE):
            hue.write_text(hue_text.replace(asus, '''        if SYS_VENDOR == "ASUS":
            board_path = "/sys/class/dmi/id/board_name"
            if os.access(board_path, os.R_OK):
                with open(board_path, encoding="utf-8") as board:
                    if board.read().strip() == "RC74XA":
                        return AllyLEDDevice()
''' + asus))
        if not re.search(r'^[^#\n]*RC74XA\b', selector, re.MULTILINE):
            setup.write_text(setup_text.replace(led, led + '''
    if [[ $VENDOR == ASUS && -r /sys/class/dmi/id/board_name && $(< /sys/class/dmi/id/board_name) == RC74XA ]]; then
        return 0
    fi'''))
