"""Verify SPC default classification against the unchanged upstream dictionary."""
import importlib.util
import json
import os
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
    def setUp(self):
        local_only = patch.dict(os.environ, {"ANIMA_DEFAULT_TAG_MAPPINGS_SYNC": "0"})
        local_only.start()
        self.addCleanup(local_only.stop)

    def test_default_mappings_are_applied(self):
        mappings = json.loads((ROOT / "py/default_tag_mappings.json").read_text(encoding="utf-8"))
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


class BrowserOutputBlacklistTests(unittest.TestCase):
    """Exercise the production browser output paths without network or GPU."""

    REQUIRED = set(json.loads((ROOT / "py/tag_groups.json").read_text(encoding="utf-8"))
                   ["group_to_tags"]["censorship"])
    FUTURE = {"future_censor", "censored_future", "future_censoring"}
    NORMAL = {"heart", "star", "flower", "ribbon", "standing", "smile", "outdoors"}
    KEYS = ("all", "quality_meta", "count", "character", "series", "artist", "general")

    def setUp(self):
        import ast
        import threading
        from spc_test_package import user_tag_config, danbooru_history

        source = ROOT / "py/danbooru_browser.py"
        parsed = ast.parse(source.read_text(encoding="utf-8"))
        wanted = {"_get_blacklist_set", "_get_user_blacklist_set", "_get_mandatory_blacklist_set", "_norm_pid", "_post_from_selection",
                  "_post_tag_data", "_classify_post_tags", "_seed_post_cache", "_get_post_cached"}
        items = []
        for node in parsed.body:
            if isinstance(node, ast.FunctionDef) and node.name in wanted:
                items.append(node)
            elif isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id in {"_DEFAULT_OUTPUT_BLACKLIST", "_CENSORSHIP_WORDS"}
                for target in node.targets
            ):
                items.append(node)
            elif isinstance(node, ast.ClassDef) and node.name == "DanbooruBrowser":
                node.body = [
                    method for method in node.body
                    if isinstance(method, ast.FunctionDef)
                    and method.name in {"_filter_groups", "_get_post_tags", "browse"}
                ]
                items.append(node)

        tags = sorted(self.NORMAL | self.REQUIRED | self.FUTURE | {"user_blocked"})
        self.image = object()
        self.settings = {"blacklist_tags": "USER_BLOCKED"}
        self.groups = {key: [] for key in self.KEYS}
        self.groups["all"] = tags + ["1girl", "highres"]
        self.groups["general"] = tags
        self.groups["count"] = ["1girl"]
        self.groups["quality_meta"] = ["highres"]
        self.cache = {}
        self.namespace = {
            "json": json,
            "history": types.SimpleNamespace(root=lambda: ROOT / "tests" / "unused_history",
                read=lambda pid: {}, merged_groups=lambda meta, groups: groups,
                FUSION_CATEGORIES=danbooru_history.FUSION_CATEGORIES,
                _UPLOAD_BASE=danbooru_history._UPLOAD_BASE, is_upload_id=danbooru_history.is_upload_id),
            "user_config": user_tag_config,
            "load_settings": lambda: self.settings,
            "_load_tag_groups": classifier._load_tag_groups,
            "_result_cache": self.cache,
            "_result_cache_lock": threading.Lock(),
            "time": __import__("time"),
            "_post_cache": {},
            "_post_cache_lock": threading.Lock(),
            "get_post_detail": lambda pid: {"id": pid, "tag_string": " ".join(self.groups["all"])},
            "get_tag_categories_batch": lambda tags: {},
            "classify_tags": lambda tags, categories: self.groups,
            "classify_general": lambda tags, _user_mappings=None: (
                {key: list(tags) if key == "pose" else [] for key in classifier.ALL_SUB_KEYS}, []
            ),
            "_precache_browse": lambda *a, **k: {"image": self.image},
        }
        exec(compile(ast.Module(body=items, type_ignores=[]), str(source), "exec"), self.namespace)
        self.browser = self.namespace["DanbooruBrowser"]()
        self.browser._placeholder_image = lambda: self.image

    def assert_clean_output(self, output):
        tags = set()
        for text in output[1:]:
            tags.update(t.strip().lower() for t in text.replace("\n", ",").split(","))
        self.assertFalse(tags & (self.REQUIRED | self.FUTURE | {"user_blocked"}), tags)
        self.assertTrue(self.NORMAL <= tags, tags)
        self.assertTrue({"standing", "smile", "outdoors", "1girl", "highres"} <= tags)
        self.assertTrue({"standing", "smile", "outdoors"} <=
                        {t.strip() for t in output[7].replace("\n", ",").split(",")})
        self.assertIn("1girl", output[3])

    def test_mandatory_and_user_blacklists(self):
        get_blacklist = self.namespace["_get_blacklist_set"]
        self.assertEqual(get_blacklist(), self.REQUIRED | {"user_blocked"})
        self.settings.clear()
        self.assertEqual(get_blacklist(), self.REQUIRED)
        with patch.dict(self.namespace, {"load_settings": lambda: None}):
            self.assertEqual(get_blacklist(), self.REQUIRED)

    def test_dictionary_unavailable(self):
        with patch.dict(self.namespace, {"_load_tag_groups": lambda: ({}, {}, {})}):
            blocked = self.namespace["_get_blacklist_set"]()
            filtered = self.browser._filter_groups(
                {"general": sorted(self.NORMAL | self.REQUIRED | self.FUTURE)}, blocked
            )
        self.assertEqual(set(filtered["general"]), self.NORMAL)

    def test_single_multi_fusion_with_and_without_cached_tags(self):
        cases = [
            ({"post_id": 1}, {}),
            ({"selections": [{"post_id": 1}, {"post_id": 2}],
              "merge": {key: True for key in self.KEYS}}, {}),
            ({"selections": [{"post_id": 1}, {"post_id": 2}], "merge": {}}, {}),
            ({"post_id": 1}, {"_tag_fusion": json.dumps({"1": [1], "2": [2], "3": [3]})}),
        ]
        for cached in (False, True):
            for image_connected in (False, True):
                self.cache.clear()
                if cached:
                    for pid in (1, 2, 3):
                        self.cache[(pid, False)] = {
                            **{key: ", ".join(value) for key, value in self.groups.items()},
                            "image": self.image,
                        }
                for selection, kwargs in cases:
                    with self.subTest(cached=cached, image_connected=image_connected, selection=selection, kwargs=kwargs):
                        payload = json.dumps({**selection, "image_connected": image_connected})
                        self.assert_clean_output(self.browser.browse(selection_data=payload, **kwargs))

    def test_post_tag_union_and_official_categories(self):
        read = self.namespace["_post_tag_data"]
        tags, cats = read({"tag_string": "flower", "tag_string_general": "flower ribbon",
                           "tag_count": 2, "tag_count_general": 2})
        self.assertEqual(tags, ["flower", "ribbon"])
        self.assertEqual(cats, {"flower": 0, "ribbon": 0})
        with self.assertRaises(ValueError):
            read({"tag_string": "flower", "tag_count": 2})

    def test_partial_selection_cannot_seed_authoritative_cache(self):
        self.cache[(1, False)] = {"all": "flower", "image": self.image}
        output = self.browser.browse(selection_data=json.dumps({
            "post_id": 1, "tags": "flower", "image_connected": False}))
        self.assert_clean_output(output)
        self.assertIn("star", output[1])

    def test_raw_source_metadata_is_not_mutated(self):
        before = {key: list(value) for key, value in self.groups.items()}
        self.browser.browse(selection_data=json.dumps({"post_id": 1, "image_connected": False}))
        self.assertEqual(self.groups, before)


    def test_archive_manual_tags_filtered_and_fusion_uses_snapshot(self):
        manual_groups = {k: list(v) for k,v in self.groups.items()}
        for tag in ("manual_pose","manual_censored","user_blocked"):
            manual_groups["all"].append(tag)
            manual_groups["general"].append(tag)
        self.namespace["history"].archived_result = lambda pid, entry, skip: (None, manual_groups)
        snapshot = {"mappings":{"manual_pose":"pose"},"patterns":{}}
        calls = []
        def classify(tags, config):
            calls.append(config)
            return classifier.classify_general(tags, config)
        with patch.dict(self.namespace, {"classify_general":classify}), \
             patch.dict(os.environ, {"ANIMA_DEFAULT_TAG_MAPPINGS_SYNC":"0"}):
            result = self.browser.browse(selection_data=json.dumps({
                "image_connected":False, "_archive":{"123":{}, "_user_mappings":snapshot}}),
                _tag_fusion=json.dumps({"1":[123]}))
        self.assertIn("manual_pose", result[7])
        self.assertNotIn("manual_censored", result[1])
        self.assertNotIn("user_blocked", result[1])
        self.assertEqual(calls, [snapshot])

    def test_anima_prompt_pipeline(self):
        import ast
        import re

        output = self.browser.browse(
            selection_data=json.dumps({"post_id": 1, "image_connected": False})
        )

        def classify_fixture(tags, categories):
            return {"all": tags, "general": tags}

        with patch.object(classifier, "classify_tags", side_effect=classify_fixture), \
             patch.object(classifier, "_load_user_mappings", return_value={}), \
             patch.object(classifier, "_load_pattern_rules", return_value={}):
            categorized = classifier.DanbooruTagClassifier().classify(
                output[7], 启用API查询=False
            )

        def load_class(path, name, namespace):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
            return namespace[name]()

        concat = load_class(ROOT / "py/danbooru_text.py", "DanbooruTextConcat", {})
        general = concat.concat(
            text1=categorized[8], text2=categorized[9],
            text3=categorized[10], text4=categorized[12],
        )[0]
        converter = load_class(
            ROOT / "py/anima_prompt_builder.py", "PromptCombinator",
            {"re": re, "classify_general": classifier.classify_general}
        )
        for underscore_mode in ("Keep underscores", "Convert to spaces"):
            prompt = converter.convert(
                count_tags=output[3], general_tags=general,
                model_type="Anima", underscore_mode=underscore_mode,
            )[0]
            tokens = {x.strip().lower().replace(" ", "_") for x in prompt.split(",")}
            self.assertFalse(tokens & (self.REQUIRED | self.FUTURE), tokens)
            self.assertTrue({"standing", "smile", "outdoors", "1girl"} <= tokens, tokens)


if __name__ == "__main__":
    unittest.main()

