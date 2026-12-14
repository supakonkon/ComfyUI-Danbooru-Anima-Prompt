import importlib.util
import pathlib
import unittest

p = pathlib.Path(__file__).resolve().parents[1] / "py" / "anima_resolution.py"
spec = importlib.util.spec_from_file_location("anima_resolution", p)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

class ResolutionTest(unittest.TestCase):
    def test_custom(self):
        node = mod.AnimaResolutionSelector()
        for w, h in [(1536,1728),(1728,1536),(1024,1024)]:
            self.assertEqual(node.get_resolution(use_custom_resolution=True,custom_width=w,custom_height=h),(w,h,max(w,h)))
    def test_presets(self):
        node = mod.AnimaResolutionSelector()
        for label, (w,h) in node.RESOLUTIONS.items():
            self.assertEqual(node.get_resolution(resolution=label),(w,h,max(w,h)))

    def test_japanese_schema_and_old_presets(self):
        cls = mod.AnimaResolutionSelector
        spec = cls.INPUT_TYPES()["required"]
        self.assertEqual(spec["使用自定义分辨率"][1]["label_on"], "カスタム")
        self.assertEqual(spec["使用自定义分辨率"][1]["label_off"], "プリセット")
        self.assertEqual(cls.RETURN_NAMES[2], "長辺")
        for option in spec["分辨率"][0]:
            self.assertNotIn("横屏", option)
            self.assertNotIn("竖屏", option)
        for old, expected in (("1344x896 (3:2) (横屏)",(1344,896,1344)),("1024x1024 (1:1) (方形)",(1024,1024,1024))):
            self.assertTrue(cls.VALIDATE_INPUTS(old))
            self.assertEqual(cls().get_resolution(resolution=old),expected)
            self.assertEqual(cls.normalize_preset(cls.normalize_preset(old)),cls.normalize_preset(old))

if __name__ == "__main__":
    unittest.main()
