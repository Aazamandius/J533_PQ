"""Tests on a synthetic SGO (no VW data needed): python -m unittest discover tests

Set J533_SGO to a supported stock SGO (7N0907530BR_1708.sgo or 7N0907530BL_1682.sgo) to also check the real
file: the output that was flashed onto a real gateway (1708), the shipped route files, and the gateway_tx list
against the firmware (1682)."""
import contextlib
import hashlib
import io
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import j533_patcher as jp  # noqa: E402

B = jp.BASE
TBL = [0xC08800 + n * 0x800 for n in range(6)]     # ACAN Cluster ICAN KCAN Diag ECAN
PTR = 0xC0B800
IDENT = 0xC0C000


def make_image():
    img = bytearray(jp.SIZE)
    for t in TBL:
        img[t - B:t - B + 0x800] = b'\xff' * 0x800
    img[TBL[0] + 0x1A0 - B] = 0x29                    # ACAN 1A0: signal handle
    img[TBL[3] + 0x6DD - B] = 0xC2                    # KCAN 6DD -> Cluster
    img[TBL[5] + 0x6DD - B] = 0xC2                    # ECAN 6DD -> Cluster
    img[TBL[2] + 0x400 - B] = 0x80                    # ICAN 400: NM
    for n, t in enumerate(TBL):                       # far pointers (offset, page 0x302)
        struct.pack_into('<HH', img, PTR + 4 * n - B, t - 0xC08000, 0x302)
    code = (b'\x66\xf4\xff\x1f' + b'\xcc' * 6 + b'\x7c\x2b\xd7\x40' + struct.pack('<H', 0x302)
            + b'\xd4\xc0\x00\x00\xd4\x40' + struct.pack('<H', PTR - 0xC08000))
    img[0xC10100 - B:0xC10100 - B + len(code)] = code
    rec = b'7N0907530XX 1708' + bytes(4) + b'J533  Gateway'.ljust(20) + bytes(24)
    img[IDENT - B:IDENT - B + 0x40] = rec
    struct.pack_into('<HHHHHHH', img, 0xC08013 - B, 0x2101, 0, 0, 0, 0, 0, 0)
    struct.pack_into('<HIIHH', img, 0xC0801E - B, 1, 0, 0, 0, 0)      # count, then the range
    struct.pack_into('<II', img, 0xC08020 - B, 0xC0805C, 0xC0EFFF)
    img[0xC0801C - B:0xC0801E - B] = jp.flash_crc(img)[0].to_bytes(2, 'little')
    return img


def make_sgo(img, blocks=((0xC08010, 0xC0F000), (0xC10000, 0xC11000))):
    head = bytearray(0x40)
    head[:16] = b'SGML Object File'
    ident = jp._nots(b'TEST.sgm'.ljust(64, b'\xff'))
    body, offs, pos = bytearray(), [], 0x40 + len(ident)
    for lo, hi in blocks:
        data = bytes(img[lo - B:hi - B])
        d = (lo.to_bytes(3, 'big') + (hi - lo).to_bytes(4, 'big') + lo.to_bytes(3, 'big') + (hi - 1).to_bytes(3, 'big')
             + lo.to_bytes(3, 'big') + (hi - 1).to_bytes(3, 'big') + jp.crc_arc(data, 0x1234).to_bytes(2, 'big')
             + struct.pack('<I', len(data)))
        offs.append(pos + len(body))
        body += d + jp._nots(data)
    trailer = struct.pack('<I', len(offs)) + b''.join(struct.pack('<I', o) for o in offs)
    struct.pack_into('<I', head, 0x19, 0x40)
    struct.pack_into('<I', head, 0x2D, 0x40 + len(ident) + len(body))
    s = bytearray(head + ident + body + trailer)
    struct.pack_into('<I', s, 0x15, jp.file_sum(s))
    return bytes(s)


def base_for(raw):
    return {hashlib.sha256(raw).hexdigest(): {
        'file': 'TEST.sgo', 'sw': '1708',
        'gateway_tx': {'ACAN': [], 'Cluster': [], 'ICAN': ['351'], 'KCAN': [], 'Diag': [], 'ECAN': []}}}


class Container(unittest.TestCase):
    def setUp(self):
        self.img = make_image()
        self.raw = make_sgo(self.img)

    def test_roundtrip(self):
        jp.sgo_check(self.raw)
        self.assertEqual(jp.sgo_image(self.raw)[0xC08010 - B:0xC11000 - B], self.img[0xC08010 - B:0xC11000 - B])
        self.assertEqual(jp.sgo_repack(self.raw, jp.sgo_image(self.raw)), self.raw)
        self.assertEqual(jp.rx_tables(self.img), TBL)

    def test_damaged(self):
        bad = bytearray(self.raw)
        bad[-100] ^= 1
        with self.assertRaisesRegex(jp.Refused, 'file checksum'):
            jp.sgo_check(bytes(bad))
        struct.pack_into('<I', bad, 0x15, jp.file_sum(bad))
        with self.assertRaisesRegex(jp.Refused, 'block'):
            jp.sgo_check(bytes(bad))
        with self.assertRaisesRegex(jp.Refused, 'not an SGO'):
            jp.sgo_blocks(b'hello' * 20)


class Route(unittest.TestCase):
    def setUp(self):
        self.raw = make_sgo(make_image())
        self.base = next(iter(base_for(self.raw).values()))

    def build(self, *specs, tag=False):
        return jp.build(self.raw, self.base, list(specs), tag)

    def test_new_forward(self):
        out, changes, warns, _ = self.build('Diag:71C=ACAN', 'ACAN:786=Diag')
        img = jp.sgo_image(out)
        self.assertEqual(img[TBL[4] + 0x71C - B], 0xC1)
        self.assertEqual(img[TBL[0] + 0x786 - B], 0xD0)
        calc, stored = jp.flash_crc(img)
        self.assertEqual(calc, stored)
        self.assertNotEqual(stored, jp.flash_crc(make_image())[1])
        jp.sgo_check(out)
        self.assertEqual(len(changes), 2)
        self.assertEqual(warns, [])
        self.assertEqual(len(out), len(self.raw))

    def test_add_and_remove_bus(self):
        _, ch, warns, _ = self.build('ECAN:6DD+=ICAN', 'KCAN:6DD+=ICAN')
        self.assertEqual([c[2] for c in ch], [0xC6, 0xC6])
        self.assertTrue(any('100 kbit' in w for w in warns))
        self.assertTrue(any('already forwards' in w for w in warns))
        _, ch, warns, _ = self.build('KCAN:6DD-=Cluster')
        self.assertEqual(ch[0][2], 0xFF)
        self.assertTrue(any('removes a stock forward' in w for w in warns))

    def test_net_change(self):
        with self.assertRaisesRegex(jp.Refused, 'change no route byte'):
            self.build('ECAN:6DD+=ICAN', 'ECAN:6DD-=ICAN')

    def test_aliases(self):
        _, ch, _, _ = self.build('diagnose:71c=antrieb')
        self.assertEqual(ch[0][2], 0xC1)

    def test_refusals(self):
        for spec, why in [('ACAN:1A0=KCAN', 'not a forward'),            # signal handle
                          ('ACAN:1A0+=KCAN', 'not a forward'),
                          ('KCAN:6DD=ICAN', 'already a forward'),            # = over a forward
                          ('Diag:71C=Diag', 'own bus'),
                          ('ECAN:351=ICAN', 'gateway already sends'),
                          ('Diag:6DD=KCAN', 'already exists on KCAN'),
                          ('ACAN:400=ICAN', 'already exists on ICAN'),   # NM on ICAN
                          ('ACAN:800=KCAN', '11-bit'),
                          ('Foo:1=ACAN', 'unknown bus'),
                          ('ACAN:1=FF', 'unknown bus'),
                          ('ACAN 1 KCAN', 'bad route')]:
            with self.subTest(spec), self.assertRaisesRegex(jp.Refused, why):
                self.build(spec)

    def test_later_spec_sees_earlier(self):
        with self.assertRaisesRegex(jp.Refused, 'already exists on Diag'):
            self.build('Diag:71C=ACAN', 'ACAN:71C=Diag')        # would bounce between the two buses

    def test_unclean_input(self):
        img = make_image()
        img[0xC0801C - B] ^= 1
        raw = make_sgo(img)
        with self.assertRaisesRegex(jp.Refused, 'flash CRC is wrong'):
            jp.build(raw, self.base, ['Diag:71C=ACAN'])

    def test_tag(self):
        out, ch, _, tag = self.build('Diag:71C=ACAN', tag=True)
        img = jp.sgo_image(out)
        self.assertEqual(jp.ident_records(img), [(IDENT, ('J533  GW ' + tag).ljust(20))])
        self.assertEqual(img[IDENT - B:IDENT - B + 16], b'7N0907530XX 1708')
        self.assertEqual(jp.route_tag(ch), tag)
        self.assertEqual(self.build('Diag:71C=ACAN', tag=True)[3], tag)
        self.assertNotEqual(self.build('Diag:71D=ACAN', tag=True)[3], tag)


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.raw = make_sgo(make_image())
        (self.d / 'IN.sgo').write_bytes(self.raw)
        self._load = jp.load_bases
        jp.load_bases = lambda: base_for(self.raw)

    def tearDown(self):
        jp.load_bases = self._load
        self.tmp.cleanup()

    def run_cli(self, *argv):
        o, e = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
            rc = jp.main([str(a) for a in argv])
        return rc, o.getvalue() + e.getvalue()

    def test_route_file_and_diff(self):
        rc, out = self.run_cli('route', self.d / 'IN.sgo', '@soundaktor-a9.routes')
        self.assertEqual(rc, 0, out)
        res = list(self.d.glob('IN_J533PQ_*.sgo'))
        self.assertEqual(len(res), 1)
        rc, out = self.run_cli('diff', self.d / 'IN.sgo', res[0])
        self.assertIn('2 route byte(s) differ', out)
        rc, out = self.run_cli('check', res[0])
        self.assertEqual(rc, 1)
        self.assertIn('stock      no', out)
        rc, out = self.run_cli('check', self.d / 'IN.sgo')
        self.assertEqual(rc, 0, out)

    def test_refuses(self):
        rc, out = self.run_cli('route', self.d / 'IN.sgo', 'Diag:71C=ACAN', '-o', self.d / 'IN.sgo')
        self.assertEqual(rc, 2)
        self.assertIn('is the input file', out)
        (self.d / 'OTHER.sgo').write_bytes(make_sgo(make_image(), ((0xC08010, 0xC0F000), (0xC10000, 0xC12000))))
        rc, out = self.run_cli('route', self.d / 'OTHER.sgo', 'Diag:71C=ACAN')
        self.assertEqual(rc, 2)
        self.assertIn('not a supported stock SGO', out)
        rc, out = self.run_cli('route', '-n', self.d / 'IN.sgo', 'Diag:71C=ACAN')
        self.assertEqual(rc, 0)
        self.assertEqual(len(list(self.d.glob('IN_J533PQ_*'))), 0)

    def test_shipped_route_files_parse(self):
        for p in jp.ROUTES.glob('*.routes'):
            text = p.read_text()
            self.assertRegex(text, r'(?m)^# title: ', p.name)
            self.assertRegex(text, r'(?m)^# status: ', p.name)
            for spec in jp.read_specs(['@' + str(p)]):
                jp.parse(spec)


class Bases(unittest.TestCase):
    def test_bases_json(self):
        for h, b in jp.load_bases().items():
            with self.subTest(b['file']):
                self.assertRegex(h, r'^[0-9a-f]{64}$')
                self.assertIn(b['sw'], b['file'])
                self.assertEqual(sorted(b['gateway_tx']), sorted(jp.BUSES))
                for ids in b['gateway_tx'].values():
                    self.assertEqual(ids, sorted(set(ids)))
                    for i in ids:
                        self.assertRegex(i, r'^[0-7][0-9A-F]{2}$')


class GatewayTx(unittest.TestCase):
    """tools/gateway_tx.py on a synthetic image with both kinds of gateway messages."""

    def setUp(self):
        self.gt = _load_tool('gateway_tx')

    def test_derive(self):
        img = make_image()
        sig, ids, txo, bnd = 0xC0D000, 0xC0D100, 0xC0D200, 0xC0D300
        for k, cid in enumerate([0x050, 0x050, 0x1A0]):                  # signal messages
            struct.pack_into('<HH', img, sig + 4 * k - B, cid << 2, 8)
        struct.pack_into('<HH', img, sig + 12 - B, 0x2000, 2)
        objs = [0x7D0, 0x390, 0x800, 0x65D, 0x151, 0x100]                # 0x800: unused object
        for k, cid in enumerate(objs):
            struct.pack_into('<H', img, ids + 2 * k - B, cid << 2)
        struct.pack_into('<5H', img, txo - B, 0, 1, 3, 4, 5)              # object 2 is not a TX object
        struct.pack_into('<7H', img, bnd - B, 0, 2, 2, 3, 4, 5, 5)       # ACAN 2, ICAN 1, KCAN 1, Diag 1
        img[0xC0801C - B:0xC0801E - B] = jp.flash_crc(img)[0].to_bytes(2, 'little')
        raw = make_sgo(img, ((0xC08010, 0xC0F000), (0xC10000, 0xC11000)))
        self.gt.LAYOUTS[hashlib.sha256(raw).hexdigest()] = {
            'signal_tx': sig, 'obj_ids': ids, 'obj_count': len(objs), 'tx_objs': txo, 'tx_bounds': bnd}
        tx = self.gt.gateway_tx(raw)
        self.assertEqual(tx['ACAN'], ['050', '1A0', '390', '7D0'])
        self.assertEqual(tx['Cluster'], ['050', '1A0'])
        self.assertEqual(tx['ICAN'], ['050', '1A0', '65D'])
        self.assertEqual(tx['KCAN'], ['050', '151', '1A0'])
        self.assertEqual(tx['Diag'], ['050', '100', '1A0'])
        self.assertEqual(tx['ECAN'], ['050', '1A0'])

    def test_no_tx_objects(self):
        # bounds that end at 0 (damaged or foreign data) must give Refused, not IndexError
        img = make_image()
        lay = {'signal_tx': 0xC0D000, 'obj_ids': 0xC0D100, 'obj_count': 4, 'tx_objs': 0xC0D200, 'tx_bounds': 0xC0D300}
        with self.assertRaisesRegex(jp.Refused, 'TX object index list'):
            self.gt.object_tx(img, lay)

    def test_unknown_build(self):
        with self.assertRaisesRegex(jp.Refused, 'no table layout'):
            self.gt.gateway_tx(make_sgo(make_image()))


def _load_tool(name):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, jp.HERE / 'tools' / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@unittest.skipUnless(os.environ.get('J533_SGO'), 'set J533_SGO to a supported stock SGO (1708 or 1682)')
class RealFile(unittest.TestCase):
    def setUp(self):
        self.raw = Path(os.environ['J533_SGO']).read_bytes()
        self.base = jp.known_base(self.raw, jp.load_bases())

    def test_tested_outputs(self):
        for name, want in self.base.get('tested', {}).items():
            out = jp.build(self.raw, self.base, jp.read_specs(['@' + name]))[0]
            self.assertEqual(hashlib.sha256(out).hexdigest(), want['sha256'], name)

    def test_shipped_routes_build(self):
        for p in sorted(jp.ROUTES.glob('*.routes')):
            with self.subTest(p.name):
                jp.build(self.raw, self.base, jp.read_specs(['@' + str(p)]))

    def test_gateway_tx_matches_firmware(self):
        gt = _load_tool('gateway_tx')
        if hashlib.sha256(self.raw).hexdigest() not in gt.LAYOUTS:
            self.skipTest('no table layout for this build in tools/gateway_tx.py')
        self.assertEqual(gt.gateway_tx(self.raw), self.base['gateway_tx'])


if __name__ == '__main__':
    unittest.main()
