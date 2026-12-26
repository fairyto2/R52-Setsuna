"""Regression checks on the generated tables. No camera or optional modules."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from project.film import presets


def luma(rgb):
    return sum(a*b for a,b in zip(rgb, (.299,.587,.114)))


def sample(nodes, n, rgb):
    # Firmware colour.c samples the surrounding tetrahedron in red-first order.
    p = [min(n-2, int(c*(n-1))) for c in rgb]
    f = [c*(n-1)-i for c,i in zip(rgb,p)]
    order = sorted(range(3), key=f.__getitem__, reverse=True)
    corners = [nodes[p[0]+n*(p[1]+n*p[2])]]
    for axis in order:
        p[axis] += 1
        corners.append(nodes[p[0]+n*(p[1]+n*p[2])])
    edges = [1, *(f[a] for a in order), 0]
    return tuple(sum((edges[i]-edges[i+1])*c for i,c in enumerate(channel))
                 for channel in zip(*corners))


class Presets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pack = presets.files()

    def test_format_and_axis_order(self):
        self.assertEqual(len(presets.NAMES), 7)
        for n, pack in ((17, presets.files(17)), (33, self.pack)):
            self.assertEqual(len(pack), 7)
            for idx,(path,data) in enumerate(pack.items()):
                self.assertRegex(path, rf"^CFG/PHOTO_LUT/Library/F0{idx+1} [A-Za-z ]+\.cube$")
                self.assertLessEqual(len(Path(path).name.encode("ascii")), 63)
                lines = data.decode("ascii").splitlines()
                self.assertEqual(lines[:4], [f'TITLE "{Path(path).stem}"', f"LUT_3D_SIZE {n}",
                                             "DOMAIN_MIN 0 0 0", "DOMAIN_MAX 1 1 1"])
                self.assertEqual(len(lines), n**3+4)
                nodes = [tuple(map(float, row.split())) for row in lines[4:]]
                self.assertTrue(all(len(row)==3 and all(0<=x<=1 for x in row) for row in nodes))
                if idx == 6:
                    self.assertTrue(all(r==g==b for r,g,b in nodes))
                look = presets.LOOKS[idx]
                for rgb in ((1,0,0),(0,1,0),(0,0,1),(.31,.22,.17),(.7,.49,.4),(.88,.71,.62)):
                    actual = sample(nodes, n, rgb)
                    expected = presets.render(look,*rgb)
                    self.assertLess(max(abs(x-y) for x,y in zip(actual,expected)), .008, (path,rgb))
                ramp = [luma(sample(nodes, n, (i/255,)*3)) for i in range(256)]
                self.assertTrue(all(a<b for a,b in zip(ramp,ramp[1:])),path)

    def test_look_characteristics(self):
        neg,pos,old,fresh,warm,teal,bw = presets.LOOKS
        grey = (.25,)*3
        white = (.75,)*3
        sky = (.32,.46,.65)
        self.assertLess(luma(presets.render(neg,*grey)), .23)
        self.assertGreater(luma(presets.render(old,*grey)), .25)
        self.assertGreater(presets.render(pos,*sky)[2], presets.render(neg,*sky)[2]+.09)
        shadow = presets.render(teal,*grey)
        high = presets.render(teal,*white)
        self.assertGreater(shadow[2]-shadow[0], .06)
        self.assertGreater(high[0]-high[2], .05)
        self.assertLess(luma(presets.render(bw,*grey)), .18)
        self.assertGreater(luma(presets.render(bw,*white)), .82)
        for skin in ((.31,.22,.17),(.7,.49,.4),(.88,.71,.62)):
            a,b = [presets.render(look,*skin) for look in (fresh,warm)]
            for r,g,blue in (a,b):
                self.assertTrue(1>r>g>blue>0)
                self.assertGreater(luma((r,g,blue)),luma(skin))
            self.assertGreater(a[2],b[2]+.02)

    def test_overlay_and_manifest(self):
        with TemporaryDirectory() as temp:
            archive = presets.build(temp,17)
            payload = presets.files(17)
            presets.verify(archive,payload)
            for line in archive.with_suffix(".sha256").read_text().splitlines():
                digest,name = line.split("  ",1)
                self.assertEqual(sha256((Path(temp)/name).read_bytes()).hexdigest(),digest)
            with ZipFile(archive,"a") as z:
                z.writestr("CFG/PHOTO_LUT/PLPF0.CFG",b"")
            with self.assertRaises(ValueError):
                presets.verify(archive,payload)
        for value in (0,16,17.,65):
            with self.assertRaises(ValueError):
                presets.files(value)


if __name__ == "__main__":
    unittest.main()
