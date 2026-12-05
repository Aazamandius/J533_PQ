#!/usr/bin/env python3
"""Print the gateway_tx lists (the IDs the gateway sends itself, per bus) of a stock SGO, for bases.json.

    python tools/gateway_tx.py 7N0907530BL_1682.sgo

The gateway sends frames in two ways, and the tool reads both from the image:

1. Hardware message objects. A table of the objects' IDs (11-bit ID << 2, 0x800 marks an unused object),
   a list of the indices of the transmit objects, and 7 bounds that split that list by bus (BUSES order).
   This gives the exact bus of each ID.
2. The signal messages that the gateway builds from received signals: a table of (11-bit ID << 2, DLC),
   ended by 0x2000. The bus of each entry is not decoded yet, so every ID of this table is put on every
   bus. This is conservative: the route command refuses more routes than necessary, never fewer.

The addresses are per build. Only builds listed in LAYOUTS are supported; each address is checked before use.
"""
import hashlib
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import j533_patcher as jp  # noqa: E402

# sha256 of the stock SGO -> addresses of the tables in its flat image
LAYOUTS = {
    # 7N0907530BL_1682.sgo
    '585c6e9e75fe6fa7dbc0432f615eec2d757c366b6afc1d89c9b33f951d401ffb': {
        'signal_tx': 0xC0A250,      # (ID << 2, DLC) pairs, ended by (0x2000, x)
        'obj_ids': 0xC0B138,        # one word per message object: ID << 2
        'obj_count': 91,
        'tx_objs': 0xC0A646,        # indices of the transmit objects
        'tx_bounds': 0xC0A464,      # 7 words: start of each bus in tx_objs, then the end
    },
}


def word(img, a):
    return struct.unpack_from('<H', img, a - jp.BASE)[0]


def signal_ids(img, a):
    out = []
    while True:
        v, dlc = word(img, a), word(img, a + 2)
        if v == 0x2000:
            return out
        if v & 3 or v >> 2 > 0x7FF or not 0 < dlc <= 8 or len(out) > 512:
            raise jp.Refused('signal TX table at %06X: unexpected entry %04X %04X' % (a, v, dlc))
        out.append(v >> 2)
        a += 4


def object_tx(img, lay):
    ids = [word(img, lay['obj_ids'] + 2 * k) for k in range(lay['obj_count'])]
    if any(v & 3 or v >> 2 > 0x800 for v in ids):
        raise jp.Refused('message object table at %06X: unexpected ID word' % lay['obj_ids'])
    bounds = [word(img, lay['tx_bounds'] + 2 * k) for k in range(jp.NODES + 1)]
    if bounds[0] != 0 or bounds != sorted(bounds):
        raise jp.Refused('TX object bounds at %06X are not ascending: %s' % (lay['tx_bounds'], bounds))
    idx = [word(img, lay['tx_objs'] + 2 * k) for k in range(bounds[-1])]
    if not idx or idx != sorted(set(idx)) or idx[-1] >= lay['obj_count']:
        raise jp.Refused('TX object index list at %06X is not ascending' % lay['tx_objs'])
    out = {}
    for n, b in enumerate(jp.BUSES):
        out[b] = {ids[k] >> 2 for k in idx[bounds[n]:bounds[n + 1]] if ids[k] >> 2 < 0x800}
    return out


def gateway_tx(raw):
    lay = LAYOUTS.get(hashlib.sha256(raw).hexdigest())
    if lay is None:
        raise jp.Refused('no table layout for this SGO; only these builds are known: %s' % ', '.join(LAYOUTS))
    jp.sgo_check(raw)
    img = jp.sgo_image(raw)
    sig = set(signal_ids(img, lay['signal_tx']))
    return {b: ['%03X' % i for i in sorted(ids | sig)] for b, ids in object_tx(img, lay).items()}


def main(argv=None):
    a = sys.argv[1:] if argv is None else argv
    if len(a) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        print(json.dumps(gateway_tx(Path(a[0]).read_bytes()), indent=1))
    except (jp.Refused, OSError) as e:
        print('ERROR: %s' % e, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
