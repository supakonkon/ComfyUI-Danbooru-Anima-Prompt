"""Reference routing tests: pure Python, no ComfyUI/Modal/GPU required."""
import importlib.util
import json
from pathlib import Path
import unittest

path = Path(__file__).resolve().parents[1] / "py" / "anima_reference_profiles.py"
spec = importlib.util.spec_from_file_location("refs", path)
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)

class Image:
    def __init__(self, name, shape=(1, 32, 32, 3)):
        self.name = name
        self.shape = shape

class ReferenceTests(unittest.TestCase):
    def test_count(self):
        for prompt, count in (
            ("masterpiece, 1girl, solo", 1),
            ("1girl, solo focus, 1boy", 1),
            ("1girl 1boy", 1),
            ("2girls, 1boy", 2),
            ("2girls", 2),
            ("2boys", 1),
            ("2 girls", 2),
            ("2_girls", 2),
            ("3girls", 1),
            ("multiple girls", 1),
            ("12girls", 1),
            ("2girls_only", 1),
            ("", 1),
        ):
            self.assertEqual(r.main_count(prompt), count)

    def test_chara(self):
        node = r.AnimaCharaSnapRefs()
        a1, a2, b1 = [Image(x) for x in ("a1", "a2", "b1")]
        p = json.dumps({"Chara 1": {"image1":"a.png","image2":"a2.png","character_prompt":"a","outfit_prompt":"dress"},
                        "Chara 2":{"image1":"b.png","character_prompt":"b"}})
        self.assertEqual(node.check_lazy_status("1girl, 1boy", "Chara 1", "Chara 2", p, True), ["a1","a2"])
        self.assertEqual(node.check_lazy_status("2girls", "Chara 1", "Chara 2", p, True), ["a1","b1"])
        self.assertEqual(node.route("1girl, 1boy", "Chara 1", "Chara 2", p, True, a1, a2, b1),
                         (a1,a2,False,"1girl, 1boy, a, dress","a","dress"))
        self.assertEqual(node.route("2girls", "Chara 1", "Chara 2", p, False, a1, a2, b1),
                         (a1,b1,True,"2girls, a, b","a, b",""))
        self.assertEqual(node.route("1girl", "Wild", "Chara 5", "{}", True, a1,a2,b1)[3], "1girl")
        with self.assertRaises(ValueError):
            node.route("2girls","Wild","Chara 5","{}",True,a1,a2,b1)

    def test_style(self):
        node = r.AnimaStyleSnapRefs()
        img = Image("d")
        p = [json.dumps({"絵師1":{"image1":"s.png"},"絵師2":{"image1":"s.png","image2":"s2.png"}})]
        self.assertEqual(node.route(["指定なし"],p,[1.0]), (None,None,0.0))
        self.assertEqual(node.check_lazy_status(["指定なし"],p,[1.0]), [])
        self.assertEqual(node.check_lazy_status(["Danbooru Direct"],p,[1.0]), ["danbooru"])
        self.assertEqual(node.route(["Danbooru Direct"],p,[1.0],[img]), (img,None,1.0))
        self.assertEqual(node.route(["絵師1"],p,[0.7],s1=[img]), (img,None,0.7))
        self.assertEqual(node.check_lazy_status(["絵師2"],p,[0.7]), ["s1","s2"])
        self.assertEqual(node.route(["絵師2"],p,[0.7],s1=[img],s2=[img]), (img,img,0.7))
        for bad in ([Image("placeholder",(1,1,1,3))], [img,img], [Image("batch",(2,32,32,3))]):
            with self.assertRaises(ValueError):
                node.route(["Danbooru Direct"],p,[1.0],bad)

if __name__ == "__main__":
    unittest.main()
