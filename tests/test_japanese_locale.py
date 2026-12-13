"""Static locale regression checks, independent of ComfyUI."""
import importlib.util
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class JapaneseLocaleTests(unittest.TestCase):
    def test_node_schema(self):
        en = json.loads((ROOT / "locales/en/nodeDefs.json").read_text(encoding="utf-8"))
        ja = json.loads((ROOT / "locales/ja/nodeDefs.json").read_text(encoding="utf-8"))
        def check(a, b):
            if isinstance(a, dict):
                self.assertIsInstance(b, dict)
                self.assertTrue(set(a).issubset(b))
                for key in a:
                    check(a[key], b[key])
        check(en, ja)
        self.assertEqual(set(en), set(ja))
        self.assertEqual(ja["AnimaRandomPrompt"]["display_name"], "ランダムプロンプト")
        self.assertEqual(ja["DanbooruBrowser"]["outputs"]["7"]["name"], "一般タグ")

    def test_backend_locale(self):
        spec = importlib.util.spec_from_file_location("ui_lang", ROOT / "py/ui_lang.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for value in ("ja", "ja-JP", "ja_JP"):
            self.assertEqual(module.normalize_ui_lang(value), "ja-JP")
        self.assertEqual(module.normalize_ui_lang("zh-CN"), "zh-CN")
        self.assertEqual(module.normalize_ui_lang("en-US"), "en-US")

    def test_frontend_dictionary(self):
        text = (ROOT / "js/00_anima_i18n.js").read_text(encoding="utf-8")
        match = re.search(r"var JA = (\{[\s\S]*?\n    \});", text)
        self.assertIsNotNone(match)
        dictionary = json.loads(match.group(1))
        self.assertEqual(dictionary["姿势"], "ポーズ")
        self.assertEqual(dictionary["全部标签"], "全タグ")
        self.assertEqual(dictionary["image"], "画像")
        self.assertIn('if (s.indexOf("ja") === 0) return "ja";', text)


if __name__ == "__main__":
    unittest.main()
