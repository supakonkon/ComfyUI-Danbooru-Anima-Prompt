"""Offline regression tests for the exact archive module; no network/GPU."""
import importlib.util
import json
import sys
import tempfile
import types
import unittest
import os
import threading
from unittest.mock import patch
from io import BytesIO
from pathlib import Path
from PIL import Image

BASE = Path(__file__).resolve().parents[1] / "py"
pkg = types.ModuleType("archive_test_pkg")
pkg.__path__ = [str(BASE)]
sys.modules[pkg.__name__] = pkg
from archive_test_pkg import danbooru_history as h, user_tag_config as cfg, tag_classifier as tc, tag_db
from archive_test_pkg.anima_prompt_builder import PromptCombinator

class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "danbooru_history"
        self.root.mkdir()
        self.oldroot = h.root
        h.root = lambda: self.root
        self.addCleanup(setattr, h, "root", self.oldroot)
        self.olddownload = h._download
        self.addCleanup(setattr, h, "_download", self.olddownload)
        buf = BytesIO()
        Image.new("RGB", (24, 32), (10, 20, 30)).save(buf, "PNG")
        self.raw = buf.getvalue()
        for context in (patch.object(cfg, "MAP_FILE", Path(self.temp.name)/"user_tag_mappings.json"),
                        patch.object(cfg, "PATTERN_FILE", Path(self.temp.name)/"user_tag_patterns.json"),
                        patch.dict(os.environ, {"ANIMA_DEFAULT_TAG_MAPPINGS_SYNC": "0"}),
                        patch.object(tag_db, "batch_lookup", side_effect=lambda tags, **kw: {
                            t: {"long_hair":0,"smile":0,"1girl":0,"test":0,"character_name":4}[t]
                            for t in tags if t in {"long_hair","smile","1girl","test","character_name"}})):
            context.start()
            self.addCleanup(context.stop)
        self.post = {"id": 123, "tag_string": "1girl test", "file_url": "https://cdn.donmai.us/orig.png",
                     "large_file_url": "https://cdn.donmai.us/ref.png"}
        db = types.ModuleType("archive_test_pkg.danbooru_browser")
        db._get_post_cached = lambda pid: self.post
        db._post_from_selection = lambda hint,pid: None
        db.get_tag_categories_batch = lambda tags: {}
        db.classify_tags = lambda tags, categories: {k:list(tags) if k=="all" else [] for k in h._GROUPS}
        db._classify_post_tags = lambda post: (db.classify_tags(post["tag_string"].split(), {}), {})
        db._tensor_from_image_bytes = lambda raw: raw
        db._result_cache = {"old": True}
        db._result_cache_lock = threading.Lock()
        db._get_blacklist_set = lambda: {"user_blocked", "censored"}
        db.DanbooruBrowser = types.SimpleNamespace(_filter_groups=lambda groups, blocked: {
            k: [t for t in v if t not in blocked and "censored" not in t.split("_")]
            for k,v in groups.items()})
        self.db = db
        sys.modules[db.__name__] = db
        h._download = lambda url: self.raw if url else None

    def prompt(self):
        return {"87":{"class_type":"DanbooruBrowser","inputs":{
            "selection_data":json.dumps({"post_id":123,"image_connected":True}),
            "node_settings":"{}","_tag_fusion":"{}"}}}

    def test_record_reuse_and_offline(self):
        p = self.prompt()
        pids, files = h.prepare_prompt(p)
        self.assertEqual(pids,["123"])
        self.assertEqual(len(files),1)
        self.assertEqual(h.list_entries(),[])
        h.record(pids,"modal:job1")
        h.record(pids,"modal:job1")
        self.assertEqual(h.list_entries()[0]["use_count"],1)
        self.assertEqual(h.list_entries("test")[0]["id"],123)
        meta=h.read(123)
        self.assertEqual(meta["files"]["original"]["path"],meta["files"]["reference"]["path"])
        self.post = None
        h._download = lambda url: None
        p = self.prompt()
        pids, files2 = h.prepare_prompt(p)
        self.assertEqual(files,files2)
        data=json.loads(p["87"]["inputs"]["selection_data"])
        image,groups=h.archived_result(123,data["_archive"]["123"])
        self.assertEqual(image,self.raw)
        self.assertEqual(groups["all"],["1girl","test"])
        h.record(pids,"modal:job2")
        self.assertEqual(h.list_entries()[0]["use_count"],2)

    def test_hint_cannot_replace_archived_tags(self):
        h.prepare(123)
        self.post = None
        meta = h.prepare(123, {"post_id": 123, "tags": "flower"})
        self.assertEqual(meta["classified"]["all"], ["1girl", "test"])

    def test_remove_history_without_breaking_archived_reference(self):
        p = self.prompt()
        ids, files = h.prepare_prompt(p)
        h.record(ids, "modal:old", "2025-01-01T00:00:00+00:00")
        self.assertTrue(h.remove_history(123))
        self.assertEqual(h.list_entries(), [])
        deleted = h.read(123)
        self.assertTrue(deleted["deleted_at"])
        self.assertTrue(h.remove_history(123))
        self.assertEqual(h.read(123)["deleted_at"], deleted["deleted_at"])
        self.assertFalse(h.remove_history(999))
        self.assertTrue(h.archive_path(123,files[0]).is_file())
        self.assertEqual(h.archived_result(123,json.loads(p["87"]["inputs"]["selection_data"])["_archive"]["123"])[0], self.raw)
        h.record(ids,"modal:old","2025-01-01T00:00:00+00:00")
        h.record(ids,"png:old-import","2025-01-02T00:00:00+00:00")
        self.assertEqual(h.list_entries(), [])
        h.record(ids,"modal:new","2099-01-01T00:00:00+00:00")
        self.assertEqual(h.list_entries()[0]["use_count"],1)
        self.assertEqual(h.read(123)["first_used"],"2099-01-01T00:00:00+00:00")
        with self.assertRaises(ValueError):
            h.remove_history("../123")

    def test_fusion_and_tag_only(self):
        p=self.prompt()
        ins=p["87"]["inputs"]
        ins["_tag_fusion"]='{"1":[123],"2":[123]}'
        ins["selection_data"]='{"image_connected":false}'
        ids,files=h.prepare_prompt(p)
        self.assertEqual(ids,["123"])
        self.assertEqual(files,[])
        entry=json.loads(ins["selection_data"])["_archive"]["123"]
        self.assertIsNone(h.archived_result(123,entry,True)[0])
        with self.assertRaises(ValueError):
            h.archive_path(123,"../../etc/passwd")

    def test_manual_parse_update_original_and_soft_delete(self):
        h.prepare(123)
        h.record(["123"], "job:manual")
        before = h.read(123)
        rows = h.parse_tags(123, "1girl, ＬＯＮＧ HAIR: 0.95; smile (20%)\n"
                            "? character_name 3.1M\n0.91\tmy original, (other tag:1.2), "
                            "rem_\\(re:zero\\), censored, rating:s")
        by_tag = {r["tag"]: r for r in rows}
        self.assertEqual(by_tag["1girl"]["status"], "exists_in_post")
        self.assertEqual(by_tag["long_hair"]["confidence"], .95)
        self.assertTrue(by_tag["long_hair"]["is_danbooru"])
        self.assertEqual(by_tag["smile"]["status"], "low_confidence")
        self.assertEqual(by_tag["character_name"]["top_group"], "character")
        self.assertEqual(by_tag["my_original"]["confidence"], .91)
        self.assertIn("other_tag", by_tag)
        self.assertIn("rem_(re:zero)", by_tag)
        self.assertEqual(by_tag["censored"]["status"], "blacklisted")
        self.assertEqual(by_tag["rating:s"]["status"], "rating")
        self.assertEqual([r["tag"] for r in h.parse_tags(123, "1girl long_hair")], ["1girl","long_hair"])
        self.assertEqual([r["tag"] for r in h.parse_tags(123, "completely custom phrase")], ["completely_custom_phrase"])
        item = h.update_tags(123, ["Long Hair","my original","long_hair","1girl"],
                             {"my original":"body_feature"})
        self.assertEqual(item["tags"], before["post"]["tag_string"])
        self.assertEqual(item["manual_tags"], ["long_hair","my_original"])
        self.assertIn("my_original", item["classified"]["general"])
        self.assertEqual(h.read(123)["post"], before["post"])
        self.assertEqual(h.read(123)["classified"], before["classified"])
        self.assertEqual(cfg.snapshot()["mappings"], {"my_original":"body_features"})
        self.assertEqual(self.db._result_cache, {})
        self.assertEqual(h.list_entries("my_original")[0]["id"], 123)
        with self.assertRaises(ValueError):
            h.update_tags(123, ["censored"])
        with self.assertRaises(ValueError):
            h.update_tags(123, ["character_name"], {"character_name":"pose"})
        with self.assertRaises(RuntimeError):
            h.update_tags(123, [], mode="replace", expected_revision=0)
        with self.assertRaises(ValueError):
            h.update_tags(123, ["custom_"+str(i) for i in range(201)], mode="replace")
        h.update_tags(123, overrides={"my_original":None})
        self.assertEqual(cfg.snapshot()["mappings"], {})
        h.remove_history(123)
        self.assertEqual(h.read(123)["manual_tags"], ["long_hair","my_original"])
        self.assertEqual(h.list_entries(), [])
        h.record(["123"], "job:new", "2099-01-01T00:00:00+00:00")
        self.assertEqual(h.list_entries()[0]["manual_tags"], ["long_hair","my_original"])
        h.update_tags(123, ["my_original"], mode="remove")
        self.assertEqual(h.read(123)["manual_tags"], ["long_hair"])

    def test_modal_snapshot_and_noob_space_lookup(self):
        h.prepare(123)
        h.update_tags(123, ["manual phrase", "long_hair"], {"manual_phrase":"accessories"})
        cfg.write(cfg.PATTERN_FILE, {"long_":"pose"})
        p = self.prompt()
        p["classifier"] = {"class_type":"DanbooruTagClassifier","inputs":{}}
        p["converter"] = {"class_type":"AnimaPromptConverter","inputs":{}}
        self.post = None
        h._download = lambda url: None
        h.prepare_prompt(p)
        data = json.loads(p["87"]["inputs"]["selection_data"])
        snapshot = data["_archive"]["_user_mappings"]
        self.assertEqual(snapshot, {"mappings":{"manual_phrase":"accessories"},"patterns":{"long_":"pose"}})
        self.assertEqual(json.loads(p["classifier"]["inputs"]["_user_mappings"]), snapshot)
        self.assertEqual(json.loads(p["converter"]["inputs"]["_user_mappings"]), snapshot)
        self.assertIn("manual_phrase", data["_archive"]["123"]["groups"]["general"])
        cfg.write(cfg.MAP_FILE, {"manual_phrase":"pose"})
        cfg.write(cfg.PATTERN_FILE, {"long_":"accessories"})
        sub, _ = tc.classify_general(["manual phrase","long hair"], snapshot)
        self.assertEqual(sub["accessories"], ["manual phrase"])
        self.assertEqual(sub["pose"], ["long hair"])
        out = tc.DanbooruTagClassifier().classify("manual_phrase, long_hair", 启用API查询=False,
                                                   _user_mappings=json.dumps(snapshot))
        self.assertEqual(out[11], "manual_phrase")
        self.assertEqual(out[8], "long_hair")
        converted = PromptCombinator().convert(general_tags="manual_phrase, long_hair", model_type="Noob",
                    underscore_mode="Convert to spaces", _user_mappings=json.dumps(snapshot))[0]
        self.assertLess(converted.index("long hair"), converted.index("manual phrase"))
        empty = {"mappings":{}, "patterns":{}}
        result, _ = tc.classify_general(["manual phrase"], empty)
        self.assertNotIn("manual phrase", result["pose"])
        h.prepare_prompt({"only":p["classifier"]})
        self.assertEqual(json.loads(p["classifier"]["inputs"]["_user_mappings"])["mappings"],
                         {"manual_phrase":"pose"})

if __name__ == "__main__":
    unittest.main()

