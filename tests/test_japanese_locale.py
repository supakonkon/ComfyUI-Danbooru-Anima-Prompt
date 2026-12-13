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
        for key in en:
            expected = "Artist選択" if key == "ArtistPicker" else en[key]["display_name"]
            self.assertEqual(ja[key]["display_name"], expected)
            self.assertEqual(ja[key].get("outputs"), en[key].get("outputs"))
        self.assertEqual(ja["AnimaRandomPrompt"]["inputs"]["roll_visual"]["name"], "構図・アングル")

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
        self.assertEqual(dictionary["全部标签"], "All Tags")
        self.assertEqual(dictionary["image"], "image")
        self.assertEqual(dictionary["画师"], "絵師")
        self.assertEqual(dictionary["D站浏览器 (Danbooru Browser)"], "Danbooru Browser")
        self.assertEqual(dictionary["🎲 随机提示词"], "🎲 Random Prompt")
        self.assertEqual(dictionary["画师选择"], "Artist選択")
        self.assertEqual(dictionary["✨ 视觉"], "✨ 構図・アングル")
        self.assertFalse(any("画師" in value for value in dictionary.values()))
        self.assertIn('if (s.indexOf("ja") === 0) return "ja";', text)


if __name__ == "__main__":
    unittest.main()
