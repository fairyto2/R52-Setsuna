"""Generate the original R52 Film sRGB looks and a stand-alone card overlay."""
import argparse
from dataclasses import dataclass
from hashlib import sha256
from itertools import product
from math import cos, hypot, radians, sin
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

LIBRARY = "CFG/PHOTO_LUT/Library/"
DEFAULT_OUT = Path(__file__).resolve().parents[2] / "dist/presets"


@dataclass(frozen=True)
class Look:
    title: str
    name: str
    curve: tuple             # Encoded luma output at intervals of 1/8.
    chroma: float
    shadow: tuple            # (Cb, Cr) offsets in 8-bit units.
    light: tuple
    leaf: tuple              # (relative saturation, rotation in degrees)
    sky: tuple
    skin: tuple              # (absolute saturation, rotation, luma lift)


LOOKS = (
    Look("F01 Classic Neg", "经典负片", (.028,.097,.207,.343,.496,.65,.798,.911,.979),
         .92, (3,-5), (-4,3), (.87,12), (.84,-7), (.98,1,.008)),
    Look("F02 Classic Pos", "经典正片", (.005,.088,.196,.35,.518,.684,.826,.932,.992),
         1.15, (1,-.5), (-1,.5), (1.05,-3), (1.06,4), (1.04,0,0)),
    Look("F03 Nostalgic Neg", "怀旧负片", (.069,.151,.26,.39,.531,.665,.789,.893,.965),
         .79, (2,-2), (-9,5), (.74,-10), (.75,-9), (.90,2,.011)),
    Look("F04 Fresh Portrait", "清新人像", (.042,.161,.297,.438,.576,.705,.82,.919,.987),
         .85, (4,-3), (1,.5), (.83,7), (1.05,-4), (.91,-2,.018)),
    Look("F05 Warm Portrait", "暖调人像", (.02,.133,.27,.412,.559,.694,.815,.917,.987),
         .92, (1,1), (-6,4), (.82,-7), (.87,-3), (.96,1,.012)),
    Look("F06 Teal Orange", "电影青橙", (.012,.09,.21,.357,.509,.664,.802,.91,.982),
         .98, (8,-9), (-8,6), (.72,23), (.95,-20), (1.04,2,.009)),
    Look("F07 Contrast BW", "高反差黑白", (.008,.061,.16,.311,.496,.68,.836,.945,.991),
         0, (0,0), (0,0), (1,0), (1,0), (0,0,0)),
)
NAMES = tuple(look.name for look in LOOKS)


def _smooth(lo, hi, x):
    u = min(1., max(0., (x-lo)/(hi-lo)))
    return u*u*(3-2*u)


def _tone(curve, y):
    """Increasing cubic Hermite spline with harmonic-mean tangents."""
    x = y*8
    i = min(int(x), 7)
    t = x-i
    step = curve[i+1]-curve[i]
    left = curve[i]-curve[i-1] if i else step
    right = curve[i+2]-curve[i+1] if i < 7 else step
    a, b = 2*left*step/(left+step), 2*right*step/(right+step)
    return curve[i] + t*(a + t*(3*step-2*a-b + t*(a+b-2*step)))


def render(look, r, g, b):
    """Grade an encoded sRGB triplet. The LUT is indexed red-fastest."""
    if not look.chroma:
        return (_tone(look.curve, .35*r + .58*g + .07*b),)*3

    y = .299*r + .587*g + .114*b
    u, v = (b-y)/1.772, (r-y)/1.402
    c = hypot(u, v)
    # Soft angular windows for orange, foliage and blue. The orange window
    # excludes vivid reds and fades to zero at the neutral axis.
    x, z = (u/c, v/c) if c else (0., 0.)
    strength = _smooth(.004,.05,c)
    skin = strength*_smooth(.78,.96,-.6*x+.8*z)*(1-_smooth(.16,.30,c))
    leaf = strength*_smooth(.53,.98,-.6*x-.8*z)
    sky = strength*_smooth(.50,.98,.92*x-.392*z)
    sat = look.chroma*(1+leaf*(look.leaf[0]-1)+sky*(look.sky[0]-1))
    sat += skin*(look.skin[0]-sat)
    angle = radians(leaf*look.leaf[1]+sky*look.sky[1]+skin*look.skin[1])
    a, d = sat*cos(angle), sat*sin(angle)
    q = _tone(look.curve, y) + skin*look.skin[2]*4*y*(1-y)
    # Keep the endpoints clean. Reduce split toning on skin-like colours.
    factor = 4*y*(1-y)*(1-.75*skin)/255
    light = factor*_smooth(.23,.74,y)
    shadow = factor-light
    cb = u*a-v*d + shadow*look.shadow[0]+light*look.light[0]
    cr = u*d+v*a + shadow*look.shadow[1]+light*look.light[1]
    red, blue = 1.402*cr, 1.772*cb
    green = -(.299*red + .114*blue)/.587
    # Roll chroma off along a constant-luma ray close to the gamut boundary.
    # Independent channel clipping would skew both hue and brightness.
    load = max(max(red,green,blue)/(1-q), -min(red,green,blue)/q)
    gain = 1 if load <= .88 else (1-.12**2/(load-.76))/load
    return q+gain*red, q+gain*green, q+gain*blue


def _header(look, grid):
    return (f'TITLE "{look.title}"\nLUT_3D_SIZE {grid}\n'
            'DOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n').encode("ascii")


def files(grid=33) -> dict[str, bytes]:
    """Return the seven CUBEs keyed by path relative to the boot card."""
    if type(grid) is not int or grid not in (17, 33):
        raise ValueError("Expected a 17 or 33 point grid")
    axis = [i/(grid-1) for i in range(grid)]
    payload = {}
    for look in LOOKS:
        body = bytearray(_header(look, grid))
        for b, g, r in product(axis, repeat=3):
            body.extend(b"%.8f %.8f %.8f\n" % render(look, r, g, b))
        payload[LIBRARY+look.title+".cube"] = bytes(body)
    return payload


def verify(archive, payload):
    with ZipFile(archive) as z:
        if z.namelist() != list(payload):
            raise ValueError("Unexpected files in the Film pack")
        for name, expected in payload.items():
            if z.read(name) != expected:
                raise ValueError(f"CUBE mismatch for {name}")


def build(out=DEFAULT_OUT, grid=33):
    payload = files(grid)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    archive = out / f"R52_Film_{grid}.zip"
    with ZipFile(archive, "w") as z:
        for name, data in payload.items():
            info = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            z.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    verify(archive, payload)
    for name, data in payload.items():
        target = out / f"card-root-{grid}" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    sums = {archive.name: archive.read_bytes()}
    sums.update({f"card-root-{grid}/{name}": data for name, data in payload.items()})
    archive.with_suffix(".sha256").write_text(
        "".join(f"{sha256(data).hexdigest()}  {name}\n" for name, data in sums.items()),
        encoding="ascii", newline="\n")
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grid", type=int, choices=(17, 33), default=33)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    options = parser.parse_args()
    print(build(options.out, options.grid))
