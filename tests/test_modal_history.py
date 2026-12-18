"""Offline checks for active dependency history attribution."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "modal_history_test", Path(__file__).resolve().parents[1] / "py/modal_history.py")
history = importlib.util.module_from_spec(spec)
spec.loader.exec_module(history)


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.graph = {
            "browser": {"class_type": "DanbooruBrowser", "inputs": {}},
            "style": {"class_type": "AnimaStylePresetSwitch", "inputs": {
                "Danbooru": ["browser", 0]}},
            "generate": {"class_type": "ModalGenerate", "inputs": {
                "style": ["style", 0]}},
            "save": {"class_type": "SaveImage", "inputs": {"images": ["generate", 0]}},
            "local": {"class_type": "PreviewImage", "inputs": {"images": ["browser", 0]}},
        }
        self.registry = SimpleNamespace(prompt_id="p", dynprompt=SimpleNamespace(
            get_original_prompt=lambda: self.graph, get_node=self.graph.__getitem__))
        self.ctx = SimpleNamespace(prompt_id="p", node_id="browser")
        mock = patch.object(history, "_context", side_effect=lambda: (self.ctx, self.registry))
        mock.start()
        self.addCleanup(mock.stop)

    def test_active_modal_dependency_defers_recording(self):
        active = SimpleNamespace(blocking={
            "browser": {"style": {0: True}}, "style": {"generate": {0: True}},
            "generate": {"save": {0: True}}})
        self.assertFalse(history.defer_for_integrated(active, ["123", "123"]))
        self.ctx.node_id = "generate"
        self.assertEqual(history.history_for("generate"), ["123"])

    def test_inactive_modal_branch_does_not_count(self):
        active = SimpleNamespace(blocking={"browser": {"local": {0: True}}})
        self.assertTrue(history.defer_for_integrated(active, ["123"]))
        self.assertEqual(history.history_for("generate"), [])

    def test_local_output_independent_of_modal(self):
        active = SimpleNamespace(blocking={
            "browser": {"style": {0: True}, "local": {0: True}},
            "style": {"generate": {0: True}}})
        self.assertTrue(history.defer_for_integrated(active, ["123"]))
        self.assertEqual(history.history_for("generate"), ["123"])

    def test_fingerprint_is_prompt_scoped(self):
        self.assertEqual(history.integrated_fingerprint(), "p")
        self.ctx.prompt_id = "next"
        self.registry.prompt_id = "next"
        self.assertEqual(history.integrated_fingerprint(), "next")


if __name__ == "__main__":
    unittest.main()
