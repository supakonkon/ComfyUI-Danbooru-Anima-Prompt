"""Offline contract: GitHub data sync, schema failure and last-good fallback."""
import importlib.util
import io
import json
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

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
    def test_update_conditional_request_and_last_valid_fallback(self):
        class Response(io.BytesIO):
            headers = {"ETag": '"revision-1"'}
        with patch.dict(os.environ, {"ANIMA_DEFAULT_TAG_MAPPINGS_SYNC": "1"}), \
             patch.object(classifier, "time") as clock, \
             patch.object(classifier, "urlopen") as fetch:
            clock.monotonic.return_value = 10
            fetch.return_value = Response(json.dumps({"shirt": "pose"}).encode())
            self.assertEqual(classifier._load_default_mappings(), {"shirt": "pose"})
            first = classifier.default_mappings_revision()
            self.assertEqual(fetch.call_count, 1)
            status = classifier.default_mappings_status()
            self.assertEqual(status["source"], "github_main")
            self.assertEqual(status["entries"], 1)
            self.assertEqual(status["revision"], first)
            self.assertIsNone(status["sync_error"])
            clock.monotonic.return_value = 71
            fetch.side_effect = HTTPError(classifier._DEFAULT_MAPPING_URL, 304, "unchanged", {}, None)
            self.assertEqual(classifier.default_mappings_revision(), first)
            self.assertEqual(fetch.call_args.args[0].get_header("If-none-match"), '"revision-1"')
            clock.monotonic.return_value = 132
            fetch.side_effect = None
            fetch.return_value = Response(b'{"shirt":"invalid"}')
            self.assertEqual(classifier.default_mappings_revision(), first)
            status = classifier.default_mappings_status()
            self.assertEqual(status["source"], "github_main")
            self.assertEqual(status["sync_error"], "ValueError")
            self.assertEqual(status["revision"], first)
            clock.monotonic.return_value = 193
            fetch.return_value = Response(b'{"shirt":"clothing"}')
            self.assertNotEqual(classifier.default_mappings_revision(), first)
            self.assertEqual(classifier._load_default_mappings(), {"shirt": "clothing"})


if __name__ == "__main__":
    unittest.main()
