import importlib.util
from pathlib import Path
import unittest

p = Path(__file__).resolve().parents[1] / "py" / "anima_reference_profiles.py"
spec = importlib.util.spec_from_file_location("refs", p)
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)

class Image:
    shape = (1, 32, 32, 3)

class PresetTests(unittest.TestCase):
    def test_chara(self):
        a,b,c,d = (Image() for _ in range(4))
        pack = r.AnimaCharaPreset()
        A, = pack.pack(a,"alice","dress",b)
        B, = pack.pack(c,"beth","coat",d)
        switch = r.AnimaCharaPresetSwitch()
        for choice,key in zip(r.CHARS,switch.KEYS):
            self.assertEqual(switch.check_lazy_status(choice),[key])
            self.assertIs(switch.select(choice,**{key:A})[0],A)
        route = r.AnimaCharaPairRouter()
        self.assertEqual(route.check_lazy_status("1girl,1boy",True,A=A),[])
        self.assertEqual(route.check_lazy_status("2girls",True,A=A),["B"])
        self.assertEqual(route.route("1girl,1boy",True,A=A),(a,b,False,"1girl,1boy, alice, dress","alice","dress"))
        self.assertEqual(route.route("2girls",True,A=A,B=B),(a,c,True,"2girls, alice, beth, dress, coat","alice, beth","dress, coat"))
        self.assertEqual(route.route("2girls",False,A=A,B=B)[5],"")
    def test_style(self):
        a,b=Image(),Image()
        pair,=r.AnimaStylePreset().pack(a,b)
        switch=r.AnimaStylePresetSwitch()
        self.assertEqual(switch.check_lazy_status(["指定なし"],[1.0],[True]),[])
        self.assertEqual(switch.route(["指定なし"],[1.0],[True]),(None,None,0.0))
        self.assertEqual(switch.route(["Danbooru Direct"],[1.0],[True],Danbooru=[a]),(a,None,1.0))
        for name,key in zip(r.STYLES[2:],switch.KEYS):
            self.assertEqual(switch.check_lazy_status([name],[1.0],[True]),[key])
            self.assertEqual(switch.route([name],[1.0],[True],**{key:[pair]}),(a,b,1.0))
            self.assertEqual(switch.route([name],[1.0],[False],**{key:[pair]}),(a,None,1.0))

if __name__ == "__main__":
    unittest.main()
