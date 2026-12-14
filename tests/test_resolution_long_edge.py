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

if __name__ == "__main__":
    unittest.main()
