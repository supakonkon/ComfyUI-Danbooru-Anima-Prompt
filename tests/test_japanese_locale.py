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
        expected = {
                  "DanbooruBrowser": "Danbooru Browser",
                  "GelbooruBrowser": "Gelbooru Browser",
                  "AnimaDexBrowser": "AnimaDex Browser",
                  "ArtistPicker": "Artist選択",
                  "DanbooruTagClassifier": "タグ分類",
                  "TagMapper": "タグマッピング",
                  "AnimaPromptConverter": "プロンプト結合",
                  "AnimaPromptCreator": "プロンプト作成",
                  "NewbiePromptCreator": "NewBieプロンプト作成",
                  "AnimaRandomPrompt": "Random Prompt",
                  "DanbooruText": "テキスト",
                  "DanbooruTextConcat": "テキスト連結",
                  "DanbooruTextAdvanced": "テキスト（あいまい検索）",
                  "DanbooruTextPassthrough": "テキスト（パススルー）",
                  "DanbooruTagDedup": "タグの重複除去",
                  "DanbooruTagPreview": "タグプレビュー",
                  "AnimaImageScaleByAspectRatio": "Anima：アスペクト比を維持して拡縮",
                  "AnimaResolutionSelector": "Anima：解像度選択",
                  "AnimaGroupIgnoreManager": "グループ除外管理",
                  "AnimaGroupMuteManager": "グループミュート管理"
        }
        self.assertEqual({key: node["display_name"] for key, node in ja.items()}, expected)
        self.assertEqual(ja["AnimaRandomPrompt"]["inputs"]["roll_visual"]["name"], "カメラ・構図")
        self.assertEqual(ja["AnimaRandomPrompt"]["inputs"]["context_random"]["name"], "構図コンテキスト")
        self.assertEqual(ja["AnimaRandomPrompt"]["inputs"]["identity_lock"]["name"], "キャラクターの特徴を固定")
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
        self.assertEqual(dictionary["画师"], "絵師")
        self.assertEqual(dictionary["D站浏览器 (Danbooru Browser)"], "Danbooru Browser")
        self.assertEqual(dictionary["🎲 随机提示词"], "🎲 Random Prompt")
        self.assertEqual(dictionary["画师选择"], "Artist選択")
        self.assertEqual(dictionary["✨ 视觉"], "✨ カメラ・構図")
        self.assertEqual(dictionary["深度"], "NSFW (Explicit)")
        self.assertEqual(dictionary["🔴 深度まで"], "🔴 NSFWまで")
        self.assertEqual(dictionary["单人筛选开关"], "単独人物フィルター")
        self.assertFalse(any("画師" in value or "露骨" in value for value in dictionary.values()))
        self.assertIn('if (s.indexOf("ja") === 0) return "ja";', text)


if __name__ == "__main__":
    unittest.main()
