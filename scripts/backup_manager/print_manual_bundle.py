"""Print short, manually pasteable transfer commands; no serial socket or guest execution."""
import base64
import hashlib
import io
from pathlib import Path
import sys
import zipfile

from send_rehearsal_bundle import PINS, blob

def main():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, pin in PINS.items():
            data = Path(__file__).with_name(name).read_bytes()
            if blob(data) != pin:
                raise RuntimeError("Source pin mismatch: " + name)
            compile(data, name, "exec")
            info = zipfile.ZipInfo(name)
            z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    data = stream.getvalue()
    encoded = base64.b64encode(data).decode("ascii")
    root = '$HOME/.ccpc-backup-manual-28cbce3'
    print('mkdir -m 700 "' + root + '"')
    for i, offset in enumerate(range(0, len(encoded), 512)):
        print("(umask 077; set -C; printf '%s\\n' '" + encoded[offset:offset+512]
              + "' > \"" + root + "/part-%03d.b64\")" % i)
    print('(umask 077; set -C; cat "' + root + '"/part-*.b64 | base64 -d > "' + root + '/bundle.zip")')
    print('printf \'%s  %s\\n\' ' + hashlib.sha256(data).hexdigest() + ' "' + root
          + '/bundle.zip" | sha256sum -c -')
    print('python3 -m zipfile -t "' + root + '/bundle.zip"')
    print("# Expected parts:", (len(encoded)+511)//512, "| bundle bytes:", len(data))

if __name__ == "__main__":
    main()
