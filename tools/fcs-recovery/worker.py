"""Single-connection FCS recovery; esptool 5.1.0. No enrollment or force path.
Distributed alongside esptool under GPL-2.0-or-later; see LICENSE-esptool.txt.
"""
import argparse
import hashlib
import json
import re
import struct
from pathlib import Path

OFFSET = 0x3ff000
SIZE = 4096
BOARD = b'fcs-c3-bh1750-gpio4-3'
C3_CHIP_ID = 5
APP_OFFSET = 0x10000


def validate_marker(data, mac):
    mac = bytes(mac)
    if len(mac) != 6 or mac in (b'\0' * 6, b'\xff' * 6):
        raise ValueError('Invalid chip MAC')
    header = b'FCSID001' + mac + b'\x01\x00' + BOARD + b'\0' * (32 - len(BOARD))
    expected = header + hashlib.sha256(header).digest() + b'\xff' * (SIZE - 80)
    if data != expected:
        raise ValueError('FCS identity missing, damaged, wrong board or bound to another chip. No erase performed.')
    return {'board': BOARD.decode(), 'mac': mac.hex(), 'identity': hashlib.sha256(data).hexdigest()}


def validate_component(data, base, limit):
    # ESP-IDF esp_image_header_t, followed by segment headers and data.
    # This FCS profile uses full revision fields and the appended SHA-256.
    if base + 24 > limit:
        raise ValueError('Truncated image header')
    chip, low, high = struct.unpack_from('<HxHH', data, base + 12)
    count = data[base + 1]
    if (data[base] != 0xe9 or chip != C3_CHIP_ID or data[base + 3] >> 4 != 2
            or not 1 <= count <= 16 or data[base + 23] != 1 or not 0 < low <= high):
        raise ValueError('Expected a 4 MB ESP32-C3 image with explicit chip revisions')
    pos = base + 24
    for _ in range(count):
        if pos + 8 > limit:
            raise ValueError('Truncated image segment')
        size = struct.unpack_from('<I', data, pos + 4)[0]
        pos += 8 + size
    # One checksum byte after padding to the next 16-byte boundary.
    end = (pos + 16) & ~15
    if end + 32 > limit or hashlib.sha256(data[base:end]).digest() != data[end:end+32]:
        raise ValueError('Truncated or corrupt component in recovery image')
    return low, high


def validate_image(data):
    if not APP_OFFSET + 24 <= len(data) <= 0x200000:
        raise ValueError('Invalid FCS image size/header')
    expected = [(1, 2, 0x9000, 0x6000, b'nvs'), (1, 1, 0xf000, 0x1000, b'phy_init'),
                (0, 0, 0x10000, 0x1f0000, b'factory'),
                (1, 0x81, 0x200000, 0x1ff000, b'vfs'),
                (1, 0x40, OFFSET, SIZE, b'fcs_id')]
    for index, entry in enumerate(expected):
        magic, kind, subtype, offset, size, label, flags = struct.unpack_from('<HBBII16sI', data, 0x8000 + index * 32)
        if magic != 0x50aa or flags != 0 or (kind, subtype, offset, size, label.rstrip(b'\0')) != entry:
            raise ValueError('Image does not reserve the supported FCS identity partition')
    # No extra partition may overlap the identity or filesystem.
    if data[0x80a0:0x80a2] not in (b'\xeb\xeb', b'\xff\xff'):
        raise ValueError('Unexpected extra partition')
    return (validate_component(data, 0, 0x8000),
            validate_component(data, APP_OFFSET, len(data)))


def operate(esp, api, image=None, expected=None):
    """All validation and flash I/O use one already-open physical connection."""
    if esp.CHIP_NAME != 'ESP32-C3' or esp.secure_download_mode:
        raise ValueError('Only unencrypted ESP32-C3 FCS devices are supported')
    if esp.get_secure_boot_enabled() or esp.get_flash_encryption_enabled():
        raise ValueError('Protected chip is not supported; no eFuse changes are allowed')
    if api.detect_flash_size(esp) != '4MB':
        raise ValueError('Expected exactly 4 MB flash')
    mac = esp.read_mac()
    marker = api.read_flash(esp, OFFSET, SIZE, no_progress=True)
    identity = validate_marker(marker, mac)
    if image is not None:
        supported = validate_image(image)
        if not expected or identity['identity'] != expected:
            raise ValueError('Device changed since verification. No erase performed.')
        # esptool's own check in write_flash comes after our explicit erase
        # and only considers the leading header of the merged image.
        revision = esp.get_chip_revision()  # esptool: major * 100 + minor
        if (esp.IMAGE_CHIP_ID != C3_CHIP_ID or type(revision) is not int
                or not all(low <= revision <= high for low, high in supported)):
            raise ValueError('Incompatible chip revision. No erase performed.')
        # esptool 5.1.0 write_flash can reopen the COM port and replay the
        # entire image after a serial error. The replacement connection would
        # not be identity-checked. connect_attempts only covers initial sync.
        if type(getattr(esp, 'WRITE_FLASH_ATTEMPTS', None)) is not int:
            raise ValueError('Unsupported loader retry policy. No erase performed.')
        esp.WRITE_FLASH_ATTEMPTS = 1
        if esp.WRITE_FLASH_ATTEMPTS != 1:
            raise ValueError('Cannot disable write retries. No erase performed.')
        # Re-read immediately before the first destructive command; no reconnect/retry.
        validate_marker(api.read_flash(esp, OFFSET, SIZE, no_progress=True), mac)
        api.erase_region(esp, 0, OFFSET)
        api.write_flash(esp, [(0, image)], flash_size='keep', compress=True, no_progress=True)
        api.verify_flash(esp, [(0, image)], flash_size='keep')
        after = api.read_flash(esp, OFFSET, SIZE, no_progress=True)
        if after != marker:
            raise ValueError('Identity changed during recovery; do not report success')
    return identity


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--port', required=True)
    p.add_argument('--image')
    p.add_argument('--expected')
    a = p.parse_args()
    if not re.fullmatch(r'COM[1-9][0-9]{0,4}', a.port, re.I):
        p.error('Explicit local COM port required')
    if bool(a.image) != bool(a.expected) or (a.expected and not re.fullmatch('[a-f0-9]{64}', a.expected)):
        p.error('Recovery requires the verified identity fingerprint')
    image = Path(a.image).read_bytes() if a.image else None
    if image is not None:
        validate_image(image)
    from esptool import cmds as api
    esp = api.detect_chip(a.port, baud=115200, connect_attempts=1)
    try:
        if esp.CHIP_NAME != 'ESP32-C3':
            raise ValueError('Not an ESP32-C3; no flash written')
        esp = api.run_stub(esp)
        api.attach_flash(esp)
        result = operate(esp, api, image, a.expected)
        print('FCS_RESULT=' + json.dumps(result), flush=True)
        api.reset_chip(esp)
    finally:
        esp._port.close()


if __name__ == '__main__':
    main()
