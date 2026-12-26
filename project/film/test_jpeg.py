"""Build the streaming JPEG filter. Optional Pillow checks independent decoding.

Run python project/film/test_jpeg.py -v with Zig 0.13, pyelftools and Unicorn.
"""
import ctypes as ct
import io
import os
from pathlib import Path
import random
import shutil
import struct
import subprocess
import tempfile
import time
import unittest

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC,
                                 UC_ARM64_REG_SP, UC_ARM64_REG_X0,
                                 UC_ARM64_REG_X1, UC_ARM64_REG_X2)
try:
    from PIL import Image, ImageChops, ImageStat, JpegImagePlugin
except ImportError:
    Image = None

ROOT = Path(__file__).resolve().parent
WORK = 1536*1024
CALL = ct.CFUNCTYPE(ct.c_int, ct.c_void_p, ct.c_void_p, ct.c_uint32)
OFF = (0, 0, 0, 0)
EFFECT = (174, 61, 37, 53)


def segment(marker, body):
    return struct.pack(">HH", 0xff00+marker, len(body)+2)+body


def flat(w, h, sampling=0x22, restart=0):
    """A neutral baseline image with deliberately sparse Huffman tables."""
    frame = struct.pack(">BHHB", 8, h, w, 3)+bytes((1,sampling,0,2,17,0,3,17,0))
    # DC category zero and AC end-of-block both use code 0.
    tree = bytes([1])+bytes(16)
    header = (b"\xff\xd8" + segment(0xdb, bytes(1)+bytes([2])*64)
              + segment(0xc0,frame)+segment(0xc4,b"\0"+tree+b"\x10"+tree))
    if restart:
        header += segment(0xdd, struct.pack(">H",restart))
    header += segment(0xda,bytes([3,1,0,2,0,3,0,0,63,0]))
    sx, sy = sampling >> 4, sampling & 15
    units = ((w+sx*8-1)//(sx*8))*((h+sy*8-1)//(sy*8))
    body = bytearray()
    k = 0
    while units:
        count = min(restart or units,units)
        bits = count*(sx*sy+2)*2
        body += bytes(bits//8)
        if bits%8:
            body.append((1<<(8-bits%8))-1)
        units -= count
        if units:
            body += bytes((255,0xd0+(k&7)))
            k += 1
    return header+body+b"\xff\xd9"


def compile_codec(folder):
    zig = os.environ.get("ZIG") or shutil.which("zig")
    if not zig:
        import ziglang
        zig = Path(ziglang.__file__).with_name("zig.exe" if os.name=="nt" else "zig")

    def run(*args):
        subprocess.run([zig,*args],cwd=folder,check=True)

    flags = ("cc","-Oz","-ffreestanding","-fno-builtin","-fno-stack-protector",
             "-Wall","-Wextra","-Werror")
    for unit in ("jpeg","texture"):
        src = ROOT/(unit+".c")
        run(*flags,"-fPIC" if os.name!="nt" else "-fno-builtin",
            "-c",src,"-o",unit+".obj")
        run(*flags,"-target","aarch64-freestanding-none","-mcpu=generic+reserve_x18",
            "-mgeneral-regs-only","-fno-pie","-mno-outline-atomics","-c",src,"-o",unit+".o")
    if os.name=="nt":
        run("lld-link","/dll","/noentry","/export:film_jpeg_process",
            "/out:jpeg.dll","jpeg.obj","texture.obj")
    else:
        run("cc","-shared","-fPIC","-o","jpeg.dll","jpeg.obj","texture.obj")
    run("ld.lld","--no-undefined","-e","film_jpeg_process","-Ttext=0x20000",
        "jpeg.o","texture.o","-o","codec.elf")
    with (folder/"codec.elf").open("rb") as stream:
        elf = ELFFile(stream)
        entry = elf.header["e_entry"]
        sections = [(s["sh_addr"],s.data()) for s in elf.iter_sections() if s["sh_flags"]&2]
    return ct.CDLL(str(folder/"jpeg.dll")),entry,sections


class Codec(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        lib,cls.entry,cls.sections = compile_codec(Path(tmp.name))
        if os.name=="nt":
            import _ctypes
            cls.addClassCleanup(_ctypes.FreeLibrary,lib._handle)
        cls.run_filter = lib.film_jpeg_process
        cls.run_filter.restype = ct.c_int
        cls.run_filter.argtypes = [CALL,ct.c_void_p,CALL,ct.c_void_p,
                                   ct.c_void_p,ct.c_uint32,ct.c_void_p]

    def process(self, source, effects=OFF, chunk=16384, writable=True, size=WORK):
        data = bytearray()
        pos = 0
        memory = ct.create_string_buffer(WORK+16)
        ct.memset(memory,0xa5,WORK+16)

        @CALL
        def read(_,p,n):
            nonlocal pos
            part = source[pos:pos+min(chunk,n)]
            ct.memmove(p,part,len(part))
            pos += len(part)
            return len(part)

        @CALL
        def write(_,p,n):
            if not writable:
                return -1
            count = min(chunk,n)
            data.extend(ct.string_at(p,count))
            return count

        result = self.run_filter(read,None,write,None,ct.byref(memory,8),
                                 size,(ct.c_uint32*4)(*effects))
        self.assertEqual(memory[:8]+memory[-8:],b"\xa5"*16)
        return result,bytes(data)

    def success(self,*args,**kwargs):
        status,data = self.process(*args,**kwargs)
        self.assertEqual(status,1)
        self.assertEqual(data[:2]+data[-2:],b"\xff\xd8\xff\xd9")
        return data

    def test_restart_markers_and_sampling(self):
        for sampling in (0x11,0x21,0x22):
            for w,h in ((1,1),(13,33),(189,105)):
                source = flat(w,h,sampling,restart=3)
                filtered = self.success(source,EFFECT,chunk=13)
                self.assertEqual(filtered,self.success(source,EFFECT))
                self.assertNotEqual(filtered,self.success(source))
                self.assertEqual(filtered.count(b"\xff\xd0"),source.count(b"\xff\xd0"))
                self.success(filtered)
                if Image:
                    with Image.open(io.BytesIO(filtered)) as im:
                        im.load()
                        self.assertEqual(im.size,(w,h))

    def test_reject_unsupported_or_broken_input(self):
        source = flat(73,21,restart=2)
        bad = [source[:-1],source[:-4]+source[-2:],
               source.replace(b"\xff\xc0",b"\xff\xc2"),
               source.replace(b"\xff\xd0",b"\xff\xd1"),
               source[:2]+segment(0xe2,b"MPF\0")+source[2:],
               source[:2]+segment(0xc4,bytes([0,3])+bytes(18))+source[2:],
               source[:2]+segment(0xdb,bytes(65))+source[2:],
               flat(8193,1),flat(1,5465)]
        for invalid in bad:
            self.assertLessEqual(self.process(invalid)[0],0)
        self.assertLessEqual(self.process(source,size=32)[0],0)
        self.assertLessEqual(self.process(source,writable=False)[0],0)
        self.assertLessEqual(self.process(source,(0,101,0,0))[0],0)

    def test_full_sensor(self):
        source = flat(8192,5464,0x22,restart=512)
        start = time.perf_counter()
        result = self.success(source,(2,45,30,55))
        print(f"\nHost JPEG 8192x5464, 4:2:0 flat input, all effects, "
              f"in-memory decode/filter/encode {(time.perf_counter()-start)*1000:.1f} ms")
        self.assertEqual(source.count(b"\xff\xd0"),result.count(b"\xff\xd0"))
        if Image:
            with Image.open(io.BytesIO(result)) as im:
                self.assertEqual(im.size,(8192,5464))
                im.draft("RGB",(1024,683))
                im.load()

    @unittest.skipUnless(Image,"Pillow for independent JPEG round trip")
    def test_photometric_accuracy_and_metadata(self):
        size = (159,127)
        im = Image.frombytes("RGB",size,random.Random(93).randbytes(size[0]*size[1]*3))
        exif = Image.Exif()
        exif[274] = 6
        icc = random.Random(127).randbytes(72000)
        for sampling in (0,1,2):
            for optimized in (False,True):
                stream = io.BytesIO()
                im.save(stream,"JPEG",quality=91,subsampling=sampling,
                        optimize=optimized,icc_profile=icc,exif=exif)
                src = stream.getvalue()
                comment = segment(0xfe,b"comment")+segment(0xe1,b"http://ns.adobe.com/xap/1.0/\0<x/>")
                src = src[:2]+comment+src[2:]
                original = Image.open(io.BytesIO(src))
                data = self.success(src,chunk=97)
                self.assertIn(comment,data)
                out = Image.open(io.BytesIO(data))
                self.assertEqual(JpegImagePlugin.get_sampling(out),sampling)
                self.assertEqual(out.quantization,original.quantization)
                self.assertEqual(out.info["icc_profile"],icc)
                self.assertEqual(out.info["exif"],original.info["exif"])
                self.assertEqual(out.getexif()[274],6)
                error = ImageStat.Stat(ImageChops.difference(original,out)).mean
                self.assertLess(max(error),1.0)
                changed = Image.open(io.BytesIO(self.success(src,EFFECT)))
                delta = ImageStat.Stat(ImageChops.difference(changed,out)).mean
                self.assertGreater(min(delta),1.0)

    def test_aarch64_same_stream(self):
        self.assertLess(sum(len(data) for _,data in self.sections),22*1024)
        source = flat(17,17,restart=2)
        host = self.success(source,EFFECT)
        arm = Uc(UC_ARCH_ARM64,UC_MODE_ARM)
        arm.mem_map(0x10000,0x300000)
        for addr,code in self.sections:
            arm.mem_write(addr,code)
        arm.mem_write(0x18000,struct.pack("<4I",*EFFECT))
        arm.mem_write(0x11000,bytes.fromhex("c0035fd6"))
        arm.mem_write(0x12000,bytes.fromhex("c0035fd6"))
        result = bytearray()
        pos = 0

        def callback(cpu,addr,_size,_):
            nonlocal pos
            ptr = cpu.reg_read(UC_ARM64_REG_X1)
            n = cpu.reg_read(UC_ARM64_REG_X2)
            if addr==0x11000:
                part = source[pos:pos+n]
                cpu.mem_write(ptr,part)
                pos += len(part)
                n = len(part)
            else:
                result.extend(cpu.mem_read(ptr,n))
            cpu.reg_write(UC_ARM64_REG_X0,n)

        for pc in (0x11000,0x12000):
            arm.hook_add(UC_HOOK_CODE,callback,begin=pc,end=pc)
        for i,a in enumerate((0x11000,0,0x12000,0,0x100000,WORK,0x18000)):
            arm.reg_write(UC_ARM64_REG_X0+i,a)
        arm.reg_write(UC_ARM64_REG_SP,0x2f0000)
        arm.reg_write(UC_ARM64_REG_LR,0x10000)
        arm.emu_start(self.entry,0x10000,count=3000000)
        self.assertEqual(arm.reg_read(UC_ARM64_REG_PC),0x10000)
        self.assertEqual(arm.reg_read(UC_ARM64_REG_X0),1)
        self.assertEqual(bytes(result),host)


if __name__=="__main__":
    unittest.main()
