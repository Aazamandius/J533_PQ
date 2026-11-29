#!/usr/bin/env python3
"""J533_PQ: add 1:1 CAN forwards to your own PQ gateway (J533, 7N0 907 530) flash file (SGO).

    python j533_patcher.py list
    python j533_patcher.py check 7N0907530BR_1708.sgo
    python j533_patcher.py show  7N0907530BR_1708.sgo 71C,786
    python j533_patcher.py route 7N0907530BR_1708.sgo @routes/soundaktor-a9.routes [-o out.sgo]
    python j533_patcher.py route 7N0907530BR_1708.sgo Diag:71C=ACAN ACAN:786=Diag
    python j533_patcher.py diff  7N0907530BR_1708.sgo 7N0907530BR_1708_J533PQ_xxxx.sgo

The gateway forwards a frame unchanged by one byte per bus and 11-bit ID. The tool changes only those
bytes, refuses a route that collides with an ID that the gateway receives or sends on the target bus, then fixes the
gateway's flash CRC, the SGO block checksum and the file checksum, and reads its own output back to check
that nothing else changed. Python 3.8+, no extra packages.
"""
import argparse
import hashlib
import json
import re
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASES = HERE / 'bases.json'
ROUTES = HERE / 'routes'

BASE, SIZE = 0xC00000, 0x100000          # flat image: C0:0000-CF:FFFF
NODES, TABLE_LEN = 6, 0x800
BUSES = ['ACAN', 'Cluster', 'ICAN', 'KCAN', 'Diag', 'ECAN']
ALIASES = {'antrieb': 'ACAN', 'kombi': 'Cluster', 'infotainment': 'ICAN', 'komfort': 'KCAN',
           'diagnose': 'Diag', 'extended': 'ECAN'}
SLOW = {'ICAN', 'KCAN'}                  # 100 kbit/s fault-tolerant; the others are 500 kbit/s
CRC_WORD = 0xC0801C


class Refused(Exception):
    """A user error or an unsafe request: the message says why, nothing is written."""


# ---------------------------------------------------------------- SGO container

def _nots(b):
    return bytes(x ^ 0xFF for x in b)


_T = []
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = (_c >> 1) ^ 0xA001 if _c & 1 else _c >> 1
    _T.append(_c)


def crc_arc(data, c):
    """CRC-16/ARC (reflected 0x8005) from seed c."""
    for b in data:
        c = (c >> 8) ^ _T[(c ^ b) & 0xFF]
    return c


def file_sum(s):
    """u32 at 0x15: the sum of every other byte of the file, minus 1."""
    return (sum(s[:0x15]) + sum(s[0x19:]) - 1) & 0xFFFFFFFF


def sgo_blocks(s):
    """[(descriptor offset, start address, stored size, checksum)] of an SGO's blocks."""
    if s[:16] != b'SGML Object File':
        raise Refused('not an SGO file (no "SGML Object File" header)')
    try:
        tro = struct.unpack_from('<I', s, 0x2D)[0]
        n = struct.unpack_from('<I', s, tro)[0]
        out = []
        for o in struct.unpack_from('<%dI' % n, s, tro + 4):
            start = int.from_bytes(s[o:o + 3], 'big')
            cks = int.from_bytes(s[o + 19:o + 21], 'big')
            stored = struct.unpack_from('<I', s, o + 21)[0]
            if not (BASE <= start and start + stored <= BASE + SIZE and o + 25 + stored <= len(s)):
                raise Refused('SGO block at %06X does not fit a 7N0 gateway' % start)
            out.append((o, start, stored, cks))
        return out
    except struct.error:
        raise Refused('SGO file is truncated') from None


def sgo_check(s):
    """Raise unless the file and every block checksum are right."""
    if struct.unpack_from('<I', s, 0x15)[0] != file_sum(s):
        raise Refused('SGO file checksum does not match: the file is damaged or edited')
    for o, start, stored, cks in sgo_blocks(s):
        if crc_arc(_nots(s[o + 25:o + 25 + stored]), 0x1234) != cks:
            raise Refused('SGO block %06X checksum does not match: not a 7N0 gateway SGO, or damaged' % start)


def sgo_image(s):
    """The flat image of an SGO's blocks (unwritten bytes 00)."""
    img = bytearray(SIZE)
    for o, start, stored, _ in sgo_blocks(s):
        img[start - BASE:start - BASE + stored] = _nots(s[o + 25:o + 25 + stored])
    return img


def sgo_repack(s, img):
    """The SGO bytes s with every block's data taken from img; new block and file checksums."""
    s = bytearray(s)
    for o, start, stored, _ in sgo_blocks(s):
        new = bytes(img[start - BASE:start - BASE + stored])
        s[o + 25:o + 25 + stored] = _nots(new)
        s[o + 19:o + 21] = crc_arc(new, 0x1234).to_bytes(2, 'big')
    struct.pack_into('<I', s, 0x15, file_sum(s))
    return bytes(s)


# ---------------------------------------------------------------- gateway image

def word(img, a):
    return int.from_bytes(img[a - BASE:a - BASE + 2], 'little')


def flash_crc(img):
    """(computed, stored): CRC-16/ARC seeded from C0:8013 over the ranges listed at C0:8020
    (count at C0:801E, 8 bytes each: start, end inclusive), stored at C0:801C."""
    c, n = word(img, 0xC08013), word(img, 0xC0801E)
    if n > 16:
        raise Refused('flash CRC range list has %d entries: not a 7N0 gateway image' % n)
    for k in range(n):
        d = 0xC08020 + 8 * k
        lo = word(img, d) | word(img, d + 2) << 16
        hi = word(img, d + 4) | word(img, d + 6) << 16
        if not BASE <= lo <= hi < BASE + SIZE:
            raise Refused('flash CRC range %06X-%06X is outside the image' % (lo, hi))
        c = crc_arc(img[lo - BASE:hi - BASE + 1], c)
    return c, word(img, CRC_WORD)


# The receive ISR: AND Rn,#1FFFh on the received ID, then EXTP #page and the two loads of the
# (offset, page) far pointer to one bus's 2048-byte table. Found by code, never by address.
_LOOKUP = re.compile(rb'\x66[\x00-\xff]\xff\x1f.{0,24}?\x7c\x2b\xd7([\x40\x50\x60\x70])(..)'
                     rb'\xd4[\xc0-\xcf](..)\xd4[\x40-\x4f](..)', re.S)


def _far(page, off):
    return page * 0x4000 + (off & 0x3FFF)


def rx_tables(img):
    """The six receive tables' base addresses, in BUSES order."""
    hits = list(_LOOKUP.finditer(bytes(img)))
    if len(hits) != 1:
        raise Refused('receive-table lookup code found %d times, want 1: not a 7N0 gateway image' % len(hits))
    m = hits[0]
    ptr = _far(int.from_bytes(m.group(2), 'little') & 0x3FF, int.from_bytes(m.group(4), 'little'))
    bases = [_far(word(img, ptr + 4 * n + 2), word(img, ptr + 4 * n)) for n in range(NODES)]
    for b in bases:
        if not BASE <= b <= BASE + SIZE - TABLE_LEN or not any(img[b - BASE:b - BASE + TABLE_LEN]):
            raise Refused('receive table at %06X is missing' % b)
    return bases


def describe(v):
    if v == 0xFF:
        return 'drop'
    if v >= 0xC0:
        return '-> ' + ('+'.join(b for k, b in enumerate(BUSES) if v >> k & 1) or 'nowhere')
    if v < 0x40:
        return 'signal %02X' % v
    return {0x80: 'NM', 0x81: 'TP2.0'}.get(v, 'class %02X' % v)


def mask_names(m):
    return '+'.join(b for k, b in enumerate(BUSES) if m >> k & 1)


# ---------------------------------------------------------------- the stock bases

def load_bases():
    return json.loads(BASES.read_text())['bases']


def known_base(raw, bases):
    """The bases.json entry of a stock SGO, or Refused."""
    h = hashlib.sha256(raw).hexdigest()
    if h not in bases:
        raise Refused('this SGO is not a supported stock SGO (sha256 %s).\n'
                      'Supported: %s. Use the stock SGO, not a file that was already patched.'
                      % (h, ', '.join(b['file'] for b in bases.values())))
    return bases[h]


# ---------------------------------------------------------------- route specs

def bus(name):
    n = ALIASES.get(name.lower(), name)
    for b in BUSES:
        if b.lower() == n.lower():
            return BUSES.index(b)
    raise Refused('unknown bus %r (want one of %s)' % (name, ', '.join(BUSES)))


def parse(spec):
    """'Diag:71C=ACAN' -> (src bus, id, op, mask). op is '=', '+=' or '-='."""
    m = re.fullmatch(r'(\w+):([0-9A-Fa-f]{1,3})([+-]?=)(\w+(?:\+\w+)*)', spec)
    if not m:
        raise Refused('bad route %r (want BUS:ID=BUS, BUS:ID+=BUS or BUS:ID-=BUS, ID in hex)' % spec)
    cid = int(m.group(2), 16)
    if cid > 0x7FF:
        raise Refused('%s: ID %X is not an 11-bit ID (the gateway has no 29-bit routing)' % (spec, cid))
    mask = 0
    for b in m.group(4).split('+'):
        mask |= 1 << bus(b)
    return bus(m.group(1)), cid, m.group(3), mask


def read_specs(args):
    """Command-line routes, with @FILE expanded (one or more per line, # comments)."""
    out = []
    for a in args:
        if a.startswith('@'):
            p = Path(a[1:])
            if not p.exists() and (ROUTES / p.name).exists():
                p = ROUTES / p.name
            if not p.exists():
                raise Refused('route file %s not found' % a[1:])
            for line in p.read_text().splitlines():
                out += line.split('#', 1)[0].split()
        else:
            out.append(a)
    return out


def plan(img, base, specs):
    """Check the specs against the image and the base's gateway messages.
    Returns ([(addr, old, new, text)], [warning]); raises Refused on anything unsafe."""
    tbl = rx_tables(img)
    gw_tx = {BUSES.index(b): {int(i, 16) for i in ids} for b, ids in base['gateway_tx'].items()}
    cur = {}                                    # addr -> byte, as patched so far

    def get(node, cid):
        a = tbl[node] + cid
        return cur.get(a, img[a - BASE])

    changes, warns = [], []
    for spec in specs:
        src, cid, op, mask = parse(spec)
        a = tbl[src] + cid
        old = get(src, cid)
        if op == '=':
            if 0xC0 <= old < 0xFF:
                raise Refused('%s: %s[%03X] is already a forward (%s). Use += to add a bus'
                              % (spec, BUSES[src], cid, describe(old)))
            if old != 0xFF:
                raise Refused('%s: %s[%03X] is %02X (%s). This is not a forward. The tool cannot change it'
                              % (spec, BUSES[src], cid, old, describe(old)))
            new = 0xC0 | mask
        else:
            if old < 0xC0:
                raise Refused('%s: %s[%03X] is %02X (%s), not a forward: %s works only on a forward'
                              % (spec, BUSES[src], cid, old, describe(old), op))
            fwd = 0xC0 if old == 0xFF else old
            new = fwd | mask if op == '+=' else fwd & ~mask
            if op == '-=' and new == 0xC0:
                new = 0xFF
        if new == old:
            warns.append('%s: no change, %s[%03X] is already %02X (%s)' % (spec, BUSES[src], cid, old, describe(old)))
            continue
        om, nm = (0 if v == 0xFF else v & 0x3F for v in (old, new))
        added = nm & ~om
        if added >> src & 1:
            raise Refused('%s: a frame cannot be forwarded back onto its own bus %s' % (spec, BUSES[src]))
        for d in range(NODES):
            if not added >> d & 1:
                continue
            there = get(d, cid)
            if there != 0xFF:
                raise Refused('%s: ID %03X already exists on %s (the gateway receives it there: %02X, %s). '
                              'Two senders of one ID on one bus collide'
                              % (spec, cid, BUSES[d], there, describe(there)))
            if cid in gw_tx[d]:
                raise Refused('%s: the gateway already sends its own %03X on %s' % (spec, cid, BUSES[d]))
            others = [BUSES[s] for s in range(NODES) if s != src and 0xC0 <= get(s, cid) < 0xFF
                      and get(s, cid) >> d & 1]
            if others:
                warns.append('%s: %s already forwards %03X to %s. This is correct only if the car has one '
                             'sender of %03X' % (spec, '+'.join(others), cid, BUSES[d], cid))
            if BUSES[d] in SLOW and BUSES[src] not in SLOW:
                warns.append('%s: %s is a 100 kbit/s bus. A message with a short cycle time can overload it. '
                             'Forward only diagnostic, BAP or slow messages' % (spec, BUSES[d]))
        if op == '-=':
            warns.append('%s: removes a stock forward. Modules on %s stop receiving %03X'
                         % (spec, mask_names(mask & old), cid))
        if 0x300 <= cid <= 0x33F or cid == 0x740:
            warns.append('%s: VCDS and ODIS can use %03X for a TP2.0 data channel. This route can disturb '
                         'such a diagnostic session'
                         % (spec, cid))
        cur[a] = new
        changes.append((a, old, new, '%-7s %03X  %06X  %02X -> %02X  %s'
                        % (BUSES[src], cid, a, old, new, describe(new))))
    # a later spec can undo an earlier one; report the net change per byte
    net = {}
    for a, old, new, text in changes:
        net[a] = (net[a][0] if a in net else old, new, text)
    return [(a, o, n, t) for a, (o, n, t) in net.items() if o != n], warns


# ---------------------------------------------------------------- identification tag

IDENT_PART = b'7N0907530'
IDENT_REC = 0x40


def ident_records(img):
    """[(address, name)] of the variant ident records (part 12, SW 4, 4 x 00, name 20)."""
    out, i, b = [], -1, bytes(img)
    while True:
        i = b.find(IDENT_PART, i + 1)
        if i < 0:
            return out
        r = b[i:i + IDENT_REC]
        if r[11:12] == b' ' and r[12:16].isdigit() and r[16:20] == bytes(4) and r[20:25] == b'J533 ':
            out.append((BASE + i, r[20:40].decode('latin1')))


def route_tag(changes):
    """4 hex digits from the net table changes: the same routes on the same base give the same tag."""
    h = hashlib.sha256(''.join('%06X%02X' % (a, n) for a, _, n, _ in sorted(changes)).encode())
    return h.hexdigest()[:4].upper()


def stamp(img, tag):
    """Name 'J533  GW xxxx' (13 chars, the length the gateway sends as 22 F197, VCDS 'Component') in
    every ident record. Part number and SW version are not changed. Returns the old name."""
    recs = ident_records(img)
    if not recs or len({n for _, n in recs}) != 1 or recs[0][1][13:].strip():
        raise Refused('the identification records have an unknown layout. Run the command again without --tag')
    name = ('J533  GW ' + tag).ljust(20).encode()
    for a, _ in recs:
        img[a - BASE + 20:a - BASE + 40] = name
    return recs[0][1].rstrip()


# ---------------------------------------------------------------- commands

def build(raw, base, specs, tag=False):
    """-> (output SGO bytes, changes, warnings, tag or None). Verifies its own output."""
    sgo_check(raw)
    img = sgo_image(raw)
    calc, stored = flash_crc(img)
    if calc != stored:
        raise Refused('flash CRC is wrong (calculated %04X, stored %04X). The file is damaged or already patched'
                      % (calc, stored))
    changes, warns = plan(img, base, specs)
    if not changes:
        raise Refused('the routes change no route byte. Nothing to write')
    for a, _, new, _ in changes:
        img[a - BASE] = new
    t = None
    if tag:
        t = route_tag(changes)
        stamp(img, t)
    img[CRC_WORD - BASE:CRC_WORD - BASE + 2] = flash_crc(img)[0].to_bytes(2, 'little')
    out = sgo_repack(raw, img)
    verify(raw, out, changes, tag)
    return out, changes, warns, t


def verify(raw, out, changes, tagged):
    """Read the output back: container and CRCs valid, and only the planned bytes changed."""
    sgo_check(out)
    a, b = sgo_image(raw), sgo_image(out)
    calc, stored = flash_crc(b)
    if calc != stored:
        raise Refused('internal error: output flash CRC %04X, stored %04X' % (calc, stored))
    allowed = {x[0] for x in changes} | {CRC_WORD, CRC_WORD + 1}
    if tagged:
        allowed |= {r + 20 + k for r, _ in ident_records(a) for k in range(20)}
    stray = [BASE + i for i in range(SIZE) if a[i] != b[i] and BASE + i not in allowed]
    if stray:
        raise Refused('internal error: output differs at %s' % ' '.join('%06X' % x for x in stray[:8]))
    if len(raw) != len(out) or any(raw[i] != out[i] for i in range(0x15)):
        raise Refused('internal error: container header changed')


def cmd_list(_a):
    print('Route files in %s (use with: route IN.sgo @routes/NAME.routes):\n' % ROUTES)
    for p in sorted(ROUTES.glob('*.routes')):
        meta = dict(re.findall(r'^#\s*(title|status):\s*(.+)$', p.read_text(), re.M))
        print('  %-22s %s\n  %-22s status: %s\n' % (p.stem, meta.get('title', ''), '', meta.get('status', '?')))
    print('Supported stock SGOs:')
    for h, b in load_bases().items():
        print('  %-26s sha256 %s' % (b['file'], h))


def cmd_check(a):
    raw = Path(a.sgo).read_bytes()
    sgo_check(raw)
    img = sgo_image(raw)
    calc, stored = flash_crc(img)
    print('container  OK (file and %d block checksums)' % len(sgo_blocks(raw)))
    print('flash CRC  %04X, stored %04X  %s' % (calc, stored, 'OK' if calc == stored else 'MISMATCH'))
    print('rx tables  %s' % ' '.join('%s %06X' % (n, t) for n, t in zip(BUSES, rx_tables(img))))
    for _, name in ident_records(img)[:1]:
        print('component  %r' % name.rstrip())
    try:
        base = known_base(raw, load_bases())
        print('stock      %s: supported' % base['file'])
    except Refused:
        print('stock      no: not a supported stock SGO (a patched file, or another build)')
        return 1
    return 0 if calc == stored else 1


def cmd_show(a):
    raw = Path(a.sgo).read_bytes()
    img = sgo_image(raw)
    tbl = rx_tables(img)
    for s in a.ids.split(','):
        cid = int(s, 16)
        if cid > 0x7FF:
            raise Refused('ID %X is not 11-bit' % cid)
        print('ID %03X' % cid)
        for n, t in enumerate(tbl):
            v = img[t + cid - BASE]
            print('  from %-7s %02X  %s' % (BUSES[n], v, describe(v)))
    return 0


def cmd_route(a):
    src = Path(a.sgo)
    raw = src.read_bytes()
    base = known_base(raw, load_bases())
    specs = read_specs(a.routes)
    if not specs:
        raise Refused('no routes given')
    out, changes, warns, tag = build(raw, base, specs, a.tag)
    for _, _, _, text in changes:
        print(text)
    for w in warns:
        print('WARNING: ' + w)
    if tag:
        print('VCDS "Component" will read: J533  GW %s' % tag)
    h = hashlib.sha256(out).hexdigest()
    hits = [(n, t['status']) for n, t in base.get('tested', {}).items() if t['sha256'] == h]
    for n, status in hits:
        print('Same bytes as the tested output of %s: %s' % (n, status))
    if not hits:
        print('UNTESTED: this exact combination was not tested on a gateway. Check each route yourself.')
    if a.dry_run:
        print('dry run: nothing written')
        return 0
    dst = Path(a.out) if a.out else src.with_name('%s_J533PQ_%s%s' % (src.stem, route_tag(changes), src.suffix))
    if dst.resolve() == src.resolve():
        raise Refused('the output file is the input file. Use a different -o file')
    dst.write_bytes(out)
    print('wrote %s' % dst)
    print('Keep the stock SGO. If you flash it again, the gateway goes back to the stock routes.')
    return 0


def cmd_diff(a):
    ra, rb = Path(a.stock).read_bytes(), Path(a.patched).read_bytes()
    ia, ib = sgo_image(ra), sgo_image(rb)
    ta, tb = rx_tables(ia), rx_tables(ib)
    if ta != tb:
        raise Refused('the two files are different builds')
    n = 0
    for node, t in enumerate(ta):
        for cid in range(TABLE_LEN):
            x, y = ia[t + cid - BASE], ib[t + cid - BASE]
            if x != y:
                print('%-7s %03X  %02X (%s) -> %02X (%s)' % (BUSES[node], cid, x, describe(x), y, describe(y)))
                n += 1
    print('%d route byte(s) differ' % n)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('list', help='route files and supported stock SGOs')
    c = sub.add_parser('check', help='checksums, tables and whether the file is a supported stock SGO')
    c.add_argument('sgo')
    c = sub.add_parser('show', help='what the gateway does with these IDs on each bus')
    c.add_argument('sgo')
    c.add_argument('ids', help='hex IDs, comma separated: 71C,786')
    c = sub.add_parser('route', help='add forwards and write a new SGO')
    c.add_argument('sgo')
    c.add_argument('routes', nargs='+', help='BUS:ID=BUS, BUS:ID+=BUS, BUS:ID-=BUS or @FILE')
    c.add_argument('-o', '--out', help='output file (default: next to the input)')
    c.add_argument('--tag', action='store_true', help='set VCDS "Component" to J533  GW xxxx (emulator-tested)')
    c.add_argument('-n', '--dry-run', action='store_true', help='check and print, write nothing')
    c = sub.add_parser('diff', help='the route bytes that differ between two SGOs of one build')
    c.add_argument('stock')
    c.add_argument('patched')
    a = p.parse_args(argv)
    try:
        return {'list': cmd_list, 'check': cmd_check, 'show': cmd_show,
                'route': cmd_route, 'diff': cmd_diff}[a.cmd](a) or 0
    except Refused as e:
        print('ERROR: %s' % e, file=sys.stderr)
        return 2
    except OSError as e:
        print('ERROR: %s' % e, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
