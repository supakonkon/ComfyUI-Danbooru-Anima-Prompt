"""Explicit reference slots, fixed choices and lazy routing."""
import importlib.util
from pathlib import Path
import unittest

p = Path(__file__).resolve().parents[1] / "py" / "anima_reference_profiles.py"
spec = importlib.util.spec_from_file_location("refs", p)
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)

class Image:
    shape = (1, 32, 32, 3)

class WiredTests(unittest.TestCase):
    def test_choices(self):
        for cls, choices in ((r.AnimaCharaChoice, r.CHARS), (r.AnimaStyleChoice, r.STYLES)):
            self.assertEqual(cls.INPUT_TYPES()["required"]["choice"][0], list(choices))
            for i, c in enumerate(choices):
                self.assertEqual(cls().select(c), (c, i))

    def test_character(self):
        n = r.AnimaWiredCharaSnapRefs()
        a, b = Image(), Image()
        for i in range(1, 6):
            choice = f"Chara {i}"
            keys = [f"chara{i}_1", f"chara{i}_2"]
            self.assertEqual(n.check_lazy_status("1girl,1boy", choice, "Wild", "{}", True), keys)
            self.assertEqual(n.route("1girl", choice, "Wild", "{}", True, **dict(zip(keys, [a,b])))[:3], (a,b,False))
            self.assertEqual(n.check_lazy_status("2girls", "Wild", choice, "{}", True), ["a1", keys[0]])
        self.assertEqual(n.check_lazy_status("2girls", "Wild", "Wild", "{}", True), ["a1", "b1"])
        self.assertEqual(n.route("2girls","Chara 1","Chara 3",'{"Chara 1":{"character_prompt":"x"},"Chara 3":{"outfit_prompt":"y"}}',True,chara1_1=a,chara3_1=b), (a,b,True,"2girls, x, y","x","y"))

    def test_style(self):
        n = r.AnimaWiredStyleSnapRefs()
        a,b = Image(),Image()
        self.assertEqual(n.route(["指定なし"],[1.0],[True]),(None,None,0.0))
        self.assertEqual(n.route(["Danbooru Direct"],[1.0],[True],danbooru=[a]),(a,None,1.0))
        for i in range(1,6):
            name = [f"絵師{i}"]
            k1,k2 = f"artist{i}_1",f"artist{i}_2"
            self.assertEqual(n.check_lazy_status(name,[1.0],[False]),[k1])
            self.assertEqual(n.check_lazy_status(name,[1.0],[True]),[k1,k2])
            self.assertEqual(n.route(name,[0.8],[True],**{k1:[a],k2:[b]}),(a,b,0.8))
            self.assertEqual(n.route(name,[0.8],[False],**{k1:[a]}),(a,None,0.8))

if __name__ == "__main__":
    unittest.main()
