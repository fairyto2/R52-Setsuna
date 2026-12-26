"""Run the native menu, dial, touch and image controls on the linked Film kit."""
from pathlib import Path
from struct import pack, unpack
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from project.film import test_card, test_export
from project.film.test_card import PHOTO
from unicorn.arm64_const import UC_ARM64_REG_X4

FRAME, ENTRY, NATIVE, LANG, CONTROL = 0x500000, 0x500400, 0x540000, 0x520000, 0x521000
SHELL, LIST, PARENT, BAR = 0x610000, 0x620000, 0x630000, 0x640000
LUT, INFO, SET, MENU = 0x4C550001, 0x1000000E, 2107, 2109
DOWN, UP, LEFT, RIGHT = 2063, 2061, 2083, 2084
DIALOG, GUI = 0x3D35B8, 0x78081C


class View(test_card.Card):
    def __init__(self, files, drive="A"):
        super().__init__(files)
        if drive=="B":
            self.files={"B"+name[1:]:data for name,data in self.files.items()}
            self.write(0x3df7e0+20,pack("<I",ord("B")))
            for address in unpack("<20I",self.read(0x3DF2A8,80)):
                self.write(address,b"B")
        self.boot()
        self.rows, self.labels, self.handlers, self.messages = [], {}, {}, []
        self.focus=1
        self.slider=0
        self.tasks=[]
        for addr in (0xe064de10,0xe07706b0,0xe0850920,0xe08627b0,0xe0865240,0xe08659e0,
                     0xe0865b10,0xe0865c60,0xe0866010,0xe08664f0,0xe0866790,0xe0866df0,
                     0xe086c820,0xe086d060,0xe086d2a0,0xe086d6d0,0xe086e3b0,0xe086e9b0,
                     0xe0b844a0,0xe0b84620,0xe0b84780,0xe0b84a10,0xe0b84d40,0xe0b856a0,
                     0xe0b858d0,0xe0b85e60,0xe0b875b0,0xe0b896e0,0xe0b8d320,0xe0b90650,
                     0xe0b942e0,0xe0b942f0,0xe0b94300,0xe0b944c0,0xe0bd1600,0xe1647bb0,
                     0xe1648080,0xe1648450,0xe1648470,0xe1648c90,0xe1648e80,0xe1649200,
                     0xe1649910,0xe164a050,0xe164b080):
            self.stub(addr, lambda *_:0)
        self.stub(0xe0b84480,self.dialog)
        self.stub(0xe064d8d0,self.text)
        self.stub(0xe0865e80,lambda *_:BAR)
        self.stub(0xe0b85a80,self.prop)
        self.stub(0xe0b85b30,self.lookup)
        self.stub(0xe0b9fca0,self.add)
        self.stub(0xe0b825b0,lambda e,a,b,c:self.messages.append((e,a,b,c)))
        self.stub(0xe144eca0,lambda label,pri,stack,fn:self.tasks.append((self.cstring(label),fn)) or 2)
        # The native PictureStyle starter calls back through the actual factory
        # dispatch for this synchronous request. Preserve the original LR.
        self.write(0xe0860020,pack("<8IQ",0xd29ace00,0xf2bc10a0,0x2a1f03e1,0xd2a00a82,
                                    0xd2a00ac3,0x58000070,0xd61f0200,0xd503201f,DIALOG))

    def dialog(self, _, __, callback, resource):
        handle=SHELL if resource in (604,605) else LIST
        self.handlers[handle]=callback
        return handle

    def locale(self, value):
        self.write(0x255650,pack("<Q",LANG))
        self.write(LANG,pack("<Q",LANG+8))
        self.write(LANG+8+0xa58,bytes([value]))

    def text(self,handle,index,address,_):
        self.labels[handle,index]=self.cstring(address).decode()

    def prop(self,h,kind,ptr,length):
        if kind==0x10c5100:
            self.labels[h,self.u.reg_read(UC_ARM64_REG_X4)]=self.read(ptr,length-1).decode()

    def lookup(self,h,kind,p,size):
        assert h==LIST and kind in (0x1f1700,0xc2800)
        self.write(CONTROL,pack("<i", self.focus if kind==0x1f1700 else self.slider))
        self.write(p,pack("<Q",CONTROL))
        self.write(size,pack("<H",4))

    def add(self,handle,row,*_):
        name,desc=unpack("<QQ",self.read(row+16,16))
        self.rows.append((self.cstring(name).decode(),self.cstring(desc).decode()))

    def dispatch(self,site,*args,entry=GUI):
        self.write(FRAME,pack("<4Q",*args,*([0]*(4-len(args))))+bytes(768))
        handled=self.call(entry,site,0,FRAME,ENTRY)
        assert handled==1
        return unpack("<Q",self.read(FRAME+792,8))[0]

    def open(self):
        assert self.dispatch(0xe08602e0,LUT,entry=DIALOG)==0
        assert self.call("photo_ui_is_open")==1

    def event(self,event,count=1,handle=SHELL,payload=0):
        return self.call(self.handlers[handle],handle,0,event,count,payload,0)

    def parameters(self):
        return [self.labels[LIST,i] for i in (6,7,8)]


class MenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root=test_card.OUT/"card-root"
        cls.files={"A:/"+p.relative_to(root).as_posix():p.read_bytes()
                   for p in sorted(root.rglob("*")) if p.is_file()}

    def test_three_languages_and_factory_isolation(self):
        for lang,title,off,name in [(2,"Film / LUT","Off (Canon)","F04 Fresh Portrait"),
                                   (12,"胶片模拟 / LUT","关闭","F04 清新人像"),
                                   (13,"底片模擬 / LUT","關閉","F04 清新人像")]:
            c=View(self.files)
            c.locale(lang)
            self.assertEqual(c.call(DIALOG,0xe085d670,0,FRAME,ENTRY),0)
            self.assertEqual(c.dispatch(0xe0838620,PARENT,13,LUT),0)
            self.assertEqual(c.labels[PARENT,13],title)
            self.assertEqual(c.dispatch(0xe083e240,PARENT,13,LUT),0)
            self.assertEqual(c.labels[PARENT,13],off)
            c.focus=4
            c.open()
            self.assertEqual(len(c.rows),9)
            self.assertEqual(c.rows[0][0],off)
            self.assertEqual(c.rows[4][0],name)
            c.event(SET)
            self.assertEqual(c.call("photo_ui_is_open"),0)
            self.assertEqual(c.call("photo_selected_index"),4)
            self.assertEqual(c.dispatch(0xe083e240,PARENT,13,LUT),0)
            self.assertEqual(c.labels[PARENT,13],name)

    def test_dials_touch_pages_and_export(self):
        c=View(self.files)
        c.locale(12)
        c.focus=5
        c.open()
        c.event(INFO)
        self.assertEqual(c.parameters(),["曝光 +0 EV","饱和度 +0","对比度 +0"])
        c.event(RIGHT,4)
        self.assertEqual(c.parameters()[0],"曝光 +1 1/3 EV")
        c.event(INFO)
        self.assertEqual(c.parameters(),["胶片强度 100%","肤色保护 0%","高光 +0"])
        c.event(LEFT,3)
        c.event(DOWN)
        c.event(RIGHT,12)
        c.slider=-3
        c.event(8,handle=LIST)
        self.assertEqual(c.parameters(),["胶片强度 70%","肤色保护 100%","高光 -3"])
        c.event(DOWN)
        self.assertEqual(c.parameters()[0],"阴影 +0")
        c.event(UP)
        self.assertEqual(c.parameters()[2],"高光 -3")
        c.event(INFO)
        c.event(RIGHT,2)
        c.event(DOWN)
        c.event(RIGHT,3)
        c.event(DOWN)
        c.event(RIGHT,4)
        self.assertEqual(c.parameters(),["阴影 +2","颗粒（副本） 30%","辉光（副本） 40%"])
        c.event(INFO)
        c.event(RIGHT,5)
        c.event(DOWN)
        self.assertEqual(c.parameters()[0],"局部柔肤（副本） 50%")
        self.assertEqual(c.parameters()[1],"自动生成副本 关")
        c.event(DOWN)
        c.event(SET)
        self.assertIn("等待",c.parameters()[2])
        self.assertFalse(c.tasks)
        for t in (200,300,600):
            c.call("film_settings_tick",t)
        self.assertEqual(len(c.tasks),1)
        self.assertEqual(c.tasks[0][0],b"FilmJPEG")
        self.assertTrue(c.messages)
        c.files[test_export.A1]=test_export.JPG
        # Replace the boot loader's single directory cursor with the nested
        # directory iterator used by the JPEG worker's virtual DCIM.
        c.mounts,c.handles,c.events,c.timestamps={"A"},{},[],{}
        c.drive,c.no_dir,c.fail_dir="A",False,""
        sim=test_export.Probe
        c._next=sim._next.__get__(c)
        c.stub(0xe115ea50,sim._first.__get__(c))
        c.stub(0xe115eb70,c._next)
        c.stub(0xe115ec40,sim._end.__get__(c))
        c.messages.clear()
        before=dict(c.buffers)
        for _ in range(10):
            c.call("film_export_step")
        self.assertEqual(c.buffers,before)
        self.assertFalse(c.handles or c.fd)
        self.assertEqual(c.files[test_export.A1],test_export.JPG)
        dest=c.files[test_export.FILM+"A1000001-00.JPG"]
        self.assertNotEqual(dest,test_export.JPG)
        self.assertEqual(dest[:2]+dest[-2:],b"\xff\xd8\xff\xd9")
        c.call("film_settings_tick",700)
        event,arg,payload,_=c.messages[-1]
        c.event(event,arg,payload=payload)
        self.assertIn("已保存",c.parameters()[2])
        c.event(UP)
        c.event(RIGHT)
        self.assertEqual(c.parameters()[1],"自动生成副本 开")
        c.event(INFO)
        self.assertEqual(c.parameters()[0],"曝光 +1 1/3 EV")
        c.event(MENU)
        c.event(MENU)
        self.assertEqual(c.call("photo_ui_is_open"),0)
        self.assertEqual(c.call("film_settings",1),0x440a)
        self.assertEqual(c.call("film_settings",5),0x154361a7)

    def test_q_selection_publication(self):
        c=View(self.files)
        c.write(PHOTO+5716,pack("<I",1))
        t=0
        for steps,expected in ((3,3),(4,7),(1,0)):
            self.assertEqual(c.call("photo_qstrip_event",0x824,steps),2)
            self.assertEqual(c.call("photo_selected_index"),expected)
            t+=70
            c.call("film_tick",t)
            self.assertEqual(c.call("photo_selection_settled"),0)
            self.assertEqual(c.call("film_consumer_token")&63,c.call("photo_slot",expected))
            c.launch(test_card.TICK)
            self.assertTrue(self.files==c.files)
        self.assertEqual(c.call("photo_qstrip_event",0x823,1),2)
        self.assertEqual(c.call("photo_selected_index"),7)
        c.call("film_tick",t+199)
        self.assertEqual(c.call("photo_selection_settled"),0)
        c.call("film_tick",t+200)
        self.assertEqual(c.call("photo_selection_settled"),1)
        c.launch(test_card.TICK)
        self.assertEqual(sum(self.files[k]!=v for k,v in c.files.items()),1)

    def test_film_settings_on_second_drive(self):
        c=View(self.files,drive="B")
        self.assertEqual(c.call("film_adjust",3,3,6),1)
        for t in (200,500):
            c.call("film_settings_tick",t)
        self.assertIn("B:/CFG/PHOTO_LUT/FILM1.CFG",c.files)
        self.assertTrue(all(n.startswith("B:/") for n in c.files))

    def test_settings_via_sound_battery_and_original_service(self):
        c=View(self.files)
        # Camera normally stubs the continuation of sound_tick. Replay it
        # from the real card and stub only the underlying service routine.
        c.write(0x3df7e0+4,pack("<I",1))
        off=0x148000+0x3df2a0-0x3af790
        c.write(0x3df2a0,self.files["A:/AUTOEXEC.BIN"][off:off+8])
        c.stub(0x3df2a0,lambda service,*_:service)
        c.stub(0x3dfa00,lambda *_:54)
        self.assertEqual(c.call("photo_choose_look",4),1)
        slot=c.call("photo_slot",4)
        c.write(PHOTO+5716,pack("<I",1))
        self.assertEqual(c.call(0x3d3580,0x580000,100),54)
        first=c.call("film_consumer_token")
        self.assertEqual(first&63,slot)
        self.assertEqual(c.call("film_adjust",slot,3,7),1)
        for t in (200,300,400,500,600):
            self.assertEqual(c.call(0x3d3580,0x580000,t),54)
            self.assertFalse(c.fd)
            self.assertNotEqual(c.call("film_consumer_token"),first)
            self.assertEqual("A:/CFG/PHOTO_LUT/FILM1.CFG" in c.files,t>=500)
        reboot=View(c.files)
        self.assertEqual(reboot.call("photo_selected_index"),4)
        self.assertEqual(reboot.call("film_param",reboot.call("photo_slot",4),3),7)

    def test_foreign_and_newer_files_are_never_replaced(self):
        name="A:/CFG/PHOTO_LUT/FILM1.CFG"
        for data in (b"unrelated",pack("<II",0x314d4c46,2)+bytes(1096)):
            c=View(self.files|{name:data})
            self.assertEqual(c.call("film_adjust",3,3,6),1)
            for t in (200,500,3000):
                c.call("film_settings_tick",t)
            self.assertEqual(c.files[name],data)
            self.assertTrue(c.call("film_unsaved"))

    def test_persistence_dual_generation_and_read_only(self):
        c=View(self.files)
        for value,t in ((3,200),(8,800)):
            self.assertEqual(c.call("film_adjust",3,3,value),1)
            c.call("film_settings_tick",t)
            c.call("film_settings_tick",t+300)
        name="A:/CFG/PHOTO_LUT/FILM0.CFG"
        self.assertIn(name,c.files)
        c.files[name]=c.files[name][:35]  # torn write, intact v1 header
        reboot=View(dict(reversed(list(c.files.items()))))
        slot=reboot.call("photo_slot",3)
        self.assertEqual(reboot.call("film_param",slot,3),3)
        self.assertEqual(reboot.call("film_adjust",slot,3,11),0)
        self.assertEqual(reboot.call("film_adjust",slot,3,5),1)
        reboot.readonly=True
        for t in (200,600,700):
            reboot.call("film_settings_tick",t)
        self.assertTrue(reboot.call("film_unsaved"))
        reboot.readonly=False
        reboot.call("film_settings_tick",800)
        self.assertTrue(reboot.call("film_unsaved"))
        reboot.call("film_settings_tick",2700)
        self.assertFalse(reboot.call("film_unsaved"))


if __name__=="__main__":
    if len(sys.argv)>1 and not sys.argv[1].startswith("-"):
        test_card.OUT=Path(sys.argv.pop(1))
    unittest.main()
