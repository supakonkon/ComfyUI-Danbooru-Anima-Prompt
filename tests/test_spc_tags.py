"""Verify SPC default classification against the unchanged upstream dictionary."""
import csv
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType("spc_test_package")
package.__path__ = [str(ROOT / "py")]
utils = types.ModuleType("spc_test_package.tag_utils")
utils.get_tag_categories_batch = lambda *a, **k: {}
utils.classify_tags = lambda *a, **k: {}
sys.modules[package.__name__] = package
sys.modules[utils.__name__] = utils
spec = importlib.util.spec_from_file_location("spc_test_package.tag_classifier", ROOT / "py/tag_classifier.py")
classifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(classifier)


class DefaultMappingsTests(unittest.TestCase):
    def test_evidence_matches_actual_classification(self):
        with (ROOT / "docs/tag-classification-changes-spc.1.csv").open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        mappings = json.loads((ROOT / "py/default_tag_mappings.json").read_text(encoding="utf-8"))
        self.assertEqual({r["tag"]: r["after"] for r in rows}, mappings)
        groups, _, buckets = classifier._load_tag_groups()
        buckets = classifier._bucket_map(buckets)
        for row in rows:
            self.assertEqual(classifier._pick_bucket(groups[row["tag"]], buckets), row["before"], row["tag"])
        with patch.object(classifier, "_load_user_mappings", return_value={}), patch.object(classifier, "_load_pattern_rules", return_value={}):
            result, _ = classifier.classify_general(list(mappings) + ["school_uniform", "shirt"])
        for tag, expected in mappings.items():
            self.assertIn(tag, result[expected])
        self.assertIn("school_uniform", result["clothing"])
        self.assertIn("shirt", result["clothing"])

    def test_user_configuration_precedes_default(self):
        with patch.object(classifier, "_load_user_mappings", return_value={"adjusting_clothes": "clothing"}), patch.object(classifier, "_load_pattern_rules", return_value={"open_": "clothing"}):
            result, _ = classifier.classify_general(["adjusting_clothes", "open_jacket"])
        self.assertEqual(result["clothing"], ["adjusting_clothes", "open_jacket"])

    def test_output_viewer_disabled(self):
        js = (ROOT / "js/danbooru_data_backup.js").read_text(encoding="utf-8")
        self.assertNotIn('animaOpenViewer(window.animaAsset("output_prompt_viewer.html")', js)
        self.assertNotIn("<script", (ROOT / "js/output_prompt_viewer.html").read_text(encoding="utf-8").lower())

    def test_japanese_dictionary(self):
        labels = {}
        for file in sorted((ROOT / "js").glob("tag_labels_ja_*.js")):
            data = file.read_text(encoding="utf-8").split(" = ", 1)[1].rstrip().removesuffix(";")
            labels.update(json.loads(data))
        self.assertEqual(len(labels), 114820)
        self.assertEqual(labels["long_hair"], "ロングヘアー")
        self.assertIn("animaTagTranslation", (ROOT / "js/danbooru_browser.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
