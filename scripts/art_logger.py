"""Prepare a session-only classpath override for the two installed OpenBCI GUIs.

Both GUIs have an internal NONE format but only show CSV and BDF buttons.
Never edit the application or its jar. Refuse uninspected builds.
"""
import hashlib
from pathlib import Path
import sys
import zipfile

LOGGER = 'OpenBCI_GUI$DataLogger.class'
# javap -c -p DataLogger: constant pool index of outputDataSource.
BUILDS = {
    'db1657e996ab631131da848c9f8ad71067be6492103d7cd8a01d5183116e78f8': 40,  # 5.0.8
    '2ce9fb90fb791a1a148afe39bbcd881b859bb1813a4db536c5ddfe5ba193e025': 44,  # 6 beta 1
}


def prepare(jar, output):
    with zipfile.ZipFile(jar) as archive:
        logger = archive.read(LOGGER)
    field = BUILDS.get(hashlib.sha256(logger).hexdigest())
    if field is None:
        raise ValueError('Unverified OpenBCI GUI build. Art mode stopped.')

    def replace(old, new):
        nonlocal logger
        if len(old) != len(new) or logger.count(old) != 1:
            raise ValueError('Unexpected OpenBCI logger implementation')
        logger = logger.replace(old, new)

    # Store OUTPUT_SOURCE_NONE (iconst_0) in the constructor and format setter.
    store = bytes([0xb5, 0, field])
    for value in (b'\x04', b'\x1b'):  # iconst_1, iload_1
        replace(b'\x2a'+value+store, b'\x2a\x03'+store)
    if field == 44:
        # The v6 BrainFlow file selector treats a null path as None.
        # Keep the original code length and return type (aconst_null, areturn).
        replace(bytes.fromhex('2a b4 00 32 b6 01 18 b0'), bytes(6)+b'\x01\xb0')
    output.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output/'art-logger.jar', 'w') as archive:
        archive.writestr(LOGGER, logger)


if __name__ == '__main__':
    prepare(Path(sys.argv[1]), Path(sys.argv[2]))
