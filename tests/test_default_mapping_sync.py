"""Offline contract: pinned defaults and independent local overrides."""
import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
pkg = types.ModuleType("mapping_sync_test")
pkg.__path__ = [str(ROOT / "py")]
utils = types.ModuleType("mapping_sync_test.tag_utils")
utils.get_tag_categories_batch = lambda *a, **k: {}
utils.classify_tags = lambda *a, **k: {}
sys.modules[pkg.__name__] = pkg
sys.modules[utils.__name__] = utils
spec = importlib.util.spec_from_file_location(pkg.__name__ + ".tag_classifier", ROOT / "py/tag_classifier.py")
classifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(classifier)


class MappingSyncTest(unittest.TestCase):
    def test_checkout_baseline_no_network_and_user_override_wins(self):
        with patch.dict(os.environ, {"ANIMA_DEFAULT_TAG_MAPPINGS_SYNC": "1"}), \
             patch.object(classifier, "_load_local_default_mappings", return_value={"shirt": "clothing"}), \
             patch.object(classifier, "_load_tag_groups", return_value=({}, {}, {})), \
             patch.object(classifier, "_load_user_mappings", return_value={"shirt": "pose"}), \
             patch.object(classifier, "_load_pattern_rules", return_value={}), \
             patch("urllib.request.urlopen", side_effect=AssertionError("No remote data sync")) as fetch:
            self.assertEqual(classifier._load_default_mappings(), {"shirt": "clothing"})
            status = classifier.default_mappings_status()
            self.assertEqual(status["source"], "local")
            self.assertFalse(status["sync_enabled"])
            self.assertEqual(status["user_overrides"], 1)
            groups, _ = classifier.classify_general(["shirt"])
            self.assertEqual(groups["pose"], ["shirt"])
            self.assertEqual(classifier.default_mappings_revision(), status["revision"])
            fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
