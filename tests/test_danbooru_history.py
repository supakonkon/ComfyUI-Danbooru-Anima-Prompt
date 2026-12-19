"""Offline regression tests for the exact archive module; no network/GPU."""
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from io import BytesIO
from pathlib import Path
from PIL import Image

BASE = Path(__file__).resolve().parents[1] / "py"
pkg = types.ModuleType("archive_test_pkg")
pkg.__path__ = [str(BASE)]
sys.modules[pkg.__name__] = pkg
from archive_test_pkg import danbooru_history as h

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
        self.post = {"id": 123, "tag_string": "1girl test", "file_url": "https://cdn.donmai.us/orig.png",
                     "large_file_url": "https://cdn.donmai.us/ref.png"}
        db = types.ModuleType("archive_test_pkg.danbooru_browser")
        db._get_post_cached = lambda pid: self.post
        db._post_from_selection = lambda hint,pid: None
        db.get_tag_categories_batch = lambda tags: {}
        db.classify_tags = lambda tags, categories: {k:list(tags) if k=="all" else [] for k in h._GROUPS}
        db._classify_post_tags = lambda post: (db.classify_tags(post["tag_string"].split(), {}), {})
        db._tensor_from_image_bytes = lambda raw: raw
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

if __name__ == "__main__":
    unittest.main()
