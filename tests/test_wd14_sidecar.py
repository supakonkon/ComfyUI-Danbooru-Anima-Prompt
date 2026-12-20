"""Offline contract tests for WD14 preprocessing and read-only integration."""
import importlib.util
import sys
import unittest
from io import BytesIO
from pathlib import Path
from PIL import Image
import numpy as np

path = Path(__file__).resolve().parents[1] / "wd14_sidecar" / "server.py"
spec = importlib.util.spec_from_file_location("wd14_test_server", path)
server = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = server
spec.loader.exec_module(server)


class SidecarTests(unittest.TestCase):
    def test_white_padding_bgr_nhwc(self):
        img = Image.new("RGBA", (4, 2), (10, 20, 30, 255))
        img.putpixel((0, 0), (5, 6, 7, 0))
        out = BytesIO()
        img.save(out, "PNG")
        data = server.prepare_image(out.getvalue(), 4)
        self.assertEqual(data.shape, (1, 4, 4, 3))
        self.assertEqual(data.dtype, np.float32)
        np.testing.assert_array_equal(data[0, 0, 0], [255, 255, 255])
        np.testing.assert_array_equal(data[0, 1, 0], [255, 255, 255])
        np.testing.assert_array_equal(data[0, 2, 1], [30, 20, 10])

    def test_rating_never_sent_and_scores_sorted(self):
        tagger = server.Tagger()
        tagger.labels = [{"name":"general", "category":"0"}, {"name":"rating", "category":"9"},
                         {"name":"character","category":"4"}, {"name":"low","category":"0"}]
        tagger.size = 4
        class Session:
            def get_inputs(self):
                return [type("Input", (), {"name":"image"})()]
            def run(self, *args):
                return [np.array([[.4,.99,.85,0.0]], dtype=np.float32)]
        tagger.session = Session()
        buf = BytesIO()
        Image.new("RGB", (4, 4)).save(buf, "PNG")
        result = tagger.predict(buf.getvalue())
        self.assertEqual([r["tag"] for r in result["tags"]], ["character","general","low"])
        self.assertEqual(result["backend"], "CPUExecutionProvider")

if __name__ == "__main__":
    unittest.main()
