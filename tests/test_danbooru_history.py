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
        db.get_post_detail = lambda pid, **kwargs: self.post
        db._post_from_selection = lambda hint,pid: None
        db.get_tag_categories_batch = lambda tags: {}
        db.classify_tags = lambda tags, categories: {k:list(tags) if k=="all" else [] for k in h._GROUPS}
        db._classify_post_tags = lambda post: (db.classify_tags(post["tag_string"].split(), {}), {})
        db._tensor_from_image_bytes = lambda raw: raw
        db._result_cache = {"old": True}
        db._result_cache_lock = threading.Lock()
        user_blocked = {"user_blocked"}
        mandatory = {"censored"}
        db._get_user_blacklist_set = lambda: user_blocked
        db._get_mandatory_blacklist_set = lambda: mandatory
        db._get_blacklist_set = lambda: user_blocked | mandatory
        db.is_mandatory_blacklisted = lambda tag, blocked: tag in blocked or "censored" in tag.split("_")
        def update(add, remove):
            user_blocked.update(add)
            user_blocked.difference_update(remove)
        db.update_output_blacklist = update
        db.DanbooruBrowser = types.SimpleNamespace(_filter_groups=lambda groups, blocked: {
            k: [t for t in v if t not in blocked and "censored" not in t.split("_")]
            for k,v in groups.items()})
        self.db = db
        sys.modules[db.__name__] = db
        h._download = lambda url, **kwargs: self.raw if url else None

    def prompt(self):
        return {"87":{"class_type":"DanbooruBrowser","inputs":{
            "selection_data":json.dumps({"post_id":123,"image_connected":True}),
            "node_settings":"{}","_tag_fusion":"{}"}}}

    def test_uploaded_archive_original_empty_tags_and_modal_offline(self):
        self.db._get_post_cached = lambda pid: self.fail("Upload must not contact Danbooru")
        item = h.upload_image(self.raw, "../portrait.png")
        pid = item["id"]
        self.assertTrue(h.is_upload_id(pid))
        self.assertEqual(item["source"], "upload")
        self.assertEqual(item["name"], "portrait.png")
        self.assertEqual(item["tags"], "")
        self.assertEqual(item["manual_tags"], [])
        self.assertEqual(item["use_count"], 0)
        self.assertTrue(item["original_saved"])
        self.assertEqual(h.list_entries("portrait")[0]["id"], pid)
        self.assertEqual(h.upload_image(self.raw, "duplicate.png")["id"], pid)
        self.assertEqual(h.editor_state(pid, include_existing=True)["tags"], [])
        with self.assertRaises(ValueError):
            h.editor_state(pid, source="danbooru")
        item = h.update_tags(pid, ["test", "censored"])
        self.assertEqual(item["tags"], "")
        p = self.prompt()
        p["87"]["inputs"]["selection_data"] = json.dumps({"post_id":pid,"image_connected":True})
        ids, files = h.prepare_prompt(p)
        self.assertEqual(ids, [str(pid)])
        self.assertEqual(h.archive_path(pid, files[0]).read_bytes(), self.raw)
        entry = json.loads(p["87"]["inputs"]["selection_data"])["_archive"][str(pid)]
        self.assertEqual(entry["groups"]["all"], ["test"])
        self.assertEqual(h.archived_result(pid, entry)[0], self.raw)
        h.record(ids, "job:upload")
        self.assertEqual(h.read(pid)["use_count"], 1)
        h.remove_history(pid)
        self.assertEqual(h.list_entries(), [])
        restored = h.upload_image(self.raw, "portrait.png")
        self.assertTrue(restored["visible"])
        self.assertEqual(restored["manual_tags"], ["test", "censored"])
        self.assertEqual(restored["use_count"], 0)
        self.assertEqual(len(h.list_entries()), 1)
        with self.assertRaises(ValueError):
            h.upload_image(b"<svg/>", "bad.svg")

    def test_wd14_candidates_use_local_original_without_saving_tags(self):
        from archive_test_pkg.history_wd14 import candidates
        item = h.upload_image(self.raw, "image.png")
        pid = item["id"]
        with patch("requests.Session") as session:
            client = session.return_value.__enter__.return_value
            response = client.post.return_value
            response.status_code = 200
            response.json.return_value = {"model":"eva02", "backend":"CPU", "tags":[
                {"tag":"test", "confidence":.9}, {"tag":"censored","confidence":.8}]}
            result = candidates(pid)
            self.assertEqual(client.post.call_args.kwargs["data"], self.raw)
            self.assertFalse(client.trust_env)
            self.assertEqual([r["tag"] for r in result["tags"]], ["test","censored"])
            self.assertTrue(result["tags"][1]["is_blacklisted"])
        self.assertEqual(h.read(pid)["manual_tags"], [])
        self.assertEqual(h.read(pid)["use_count"], 0)

    def test_global_blacklist_addition_does_not_mutate_original(self):
        h.prepare(123)
        blocked = self.db._get_user_blacklist_set()
        item = h.update_tags(123, blacklist_add=["test"])
        self.assertEqual(item["tags"], "1girl test")
        self.assertIn("test", item["classified"]["all"])
        self.assertIn("test", blocked)
        p = self.prompt()
        h.prepare_prompt(p)
        entry = json.loads(p["87"]["inputs"]["selection_data"])["_archive"]["123"]
        self.assertNotIn("test", entry["groups"]["all"])
        self.assertEqual(h.read(123)["post"]["tag_string"], "1girl test")
        with self.assertRaises(ValueError):
            h.update_tags(123, blacklist_add=["not_registered"])
        h.update_tags(123, blacklist_remove=["test", "censored"])
        self.assertNotIn("test", self.db._get_blacklist_set())
        self.assertIn("censored", self.db._get_blacklist_set())
        p = self.prompt()
        h.prepare_prompt(p)
        entry = json.loads(p["87"]["inputs"]["selection_data"])["_archive"]["123"]
        self.assertIn("test", entry["groups"]["all"])
        self.assertEqual(h.read(123)["post"]["tag_string"], "1girl test")

    def test_lexical_search_does_not_wait_for_semantic_model(self):
        from archive_test_pkg import history_tag_search as search
        ja = {"long_hair":"ロングヘアー", "hair_bow":"髪のリボン", "smile":"笑顔"}
        names = set(ja)
        model = types.SimpleNamespace(is_loaded=True)
        model.semantic_search = lambda *a, **k: [{"name":"smile"}]
        engine = types.ModuleType("archive_test_pkg.tag_engine")
        engine.DanbooruTagger = types.SimpleNamespace(_instance=model)
        with patch.dict(sys.modules, {engine.__name__:engine}), patch.object(
                search, "_search_index", return_value=(names, ja, search._index(names, ja))):
            with patch.object(model,"semantic_search",side_effect=AssertionError("lexical must not call embeddings")):
                result = search.search("hair")
                self.assertEqual({r["tag"] for r in result["tags"]}, {"long_hair","hair_bow"})
                self.assertTrue(result["semantic_ready"])
            result = search.search("hair", include_semantic=True)
            self.assertEqual(result["tags"][-1]["tag"],"smile")
            self.assertTrue(result["semantic"])

    def test_search_japanese_midword_and_multi_terms(self):
        from archive_test_pkg.history_tag_search import lexical_hits
        names = ["blue_hair","hair_bow","long_hair","dark_blue_eyes","blue","hairband"]
        labels = {"blue_hair":"青い髪", "hair_bow":"髪のリボン","long_hair":"ロングヘアー"}
        tags = lambda q: [r["tag"] for r in lexical_hits(q, names, labels)]
        self.assertEqual(tags("青い髪"), ["blue_hair"])
        self.assertEqual(tags("ろんぐへあー"), ["long_hair"])
        self.assertEqual(tags("blue")[0], "blue")
        self.assertIn("dark_blue_eyes", tags("blue"))
        self.assertEqual(tags("blue eyes"), ["dark_blue_eyes"])
        self.assertIn("long_hair", tags("hair"))
        self.assertIn("hairband", tags("hair"))

    def test_search_exact_expression_aliases_and_typo_without_embeddings(self):
        from archive_test_pkg.history_tag_search import lexical_hits
        names = ["embarrassed", "embarrassed_smile", "blush", "from_above", "from_below", "smile"]
        labels = {"embarrassed": "恥じらい", "blush": "頬染め"}
        tags = lambda q: [r["tag"] for r in lexical_hits(q, names, labels)]
        self.assertEqual(tags("embarrassed")[0], "embarrassed")
        self.assertEqual(tags("embarassed")[0], "embarrassed")
        self.assertEqual(tags("embarrassment")[0], "embarrassed")
        self.assertEqual(tags("照れ顔")[0], "embarrassed")
        self.assertEqual(tags("high angle")[0], "from_above")
        self.assertEqual(tags("from below")[0], "from_below")
        self.assertEqual(tags("頬染め")[0], "blush")
        self.assertNotIn("from_below", tags("high angle"))

    def test_history_search_refreshes_when_csv_arrives(self):
        from archive_test_pkg import history_tag_search as search, tag_db
        first, second = None, {"fresh_dictionary_tag": 0}
        with patch.object(search, "_cached_db", object()), patch.object(search, "_cached_index", None), \
                patch.object(search, "japanese_labels", return_value={}), \
                patch.object(tag_db, "load_db", side_effect=[first, second]):
            self.assertEqual(search.search("embarrassed")["tags"][0]["tag"], "embarrassed")
            self.assertEqual(search.search("fresh dictionary tag")["tags"][0]["tag"], "fresh_dictionary_tag")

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
        h._download = lambda url, **kwargs: None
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
            h.update_tags(123, ["rating:s"])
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
        h._download = lambda url, **kwargs: None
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

    def test_editor_preview_does_not_archive_and_zero_use_save_is_visible(self):
        preview = h.editor_state(123, include_existing=True, allow_unarchived=True)
        self.assertFalse(preview["item"]["archived"])
        self.assertIsNone(h.read(123))
        self.assertFalse((self.root / "123").exists())
        tags = h.editor_state(123, "long_hair, smile", allow_unarchived=True)
        self.assertEqual({r["tag"] for r in tags["tags"]}, {"long_hair", "smile"})
        self.assertIsNone(h.read(123))
        item = h.update_tags(123, ["long_hair"], mode="replace", expected_revision=0,
                             excluded_tags=["test"], create_archive=True)
        self.assertTrue(item["archived"])
        self.assertTrue(item["visible"])
        self.assertEqual(item["use_count"], 0)
        self.assertEqual(h.read(123)["events"], [])
        self.assertEqual(h.list_entries()[0]["id"], 123)
        self.assertEqual(h.list_entries("test"), [])
        self.assertEqual(h.list_entries("long_hair")[0]["id"], 123)
        self.assertTrue(h.remove_history(123))
        self.assertEqual(h.list_entries(), [])
        self.assertEqual(h.read(123)["manual_tags"], ["long_hair"])
        self.assertEqual(h.read(123)["excluded_tags"], ["test"])
        h.record(["123"], "modal:used", "2099-01-01T00:00:00+00:00")
        self.assertEqual(h.list_entries()[0]["use_count"], 1)

    def test_original_exclusion_restore_and_modal_snapshot(self):
        before = h.prepare(123)
        h.record(["123"], "job:used")
        saved = h.update_tags(123, ["long_hair"], excluded_tags=["1girl", "test"])
        self.assertEqual(saved["tags"], before["post"]["tag_string"])
        self.assertEqual(h.read(123)["post"], before["post"])
        self.assertEqual(h.read(123)["classified"], before["classified"])
        self.assertEqual(saved["excluded_tags"], ["1girl", "test"])
        self.assertEqual(saved["classified"]["all"], ["long_hair"])
        self.assertEqual(h.list_entries("1girl"), [])
        rows = {r["tag"]:r for r in h.editor_state(123, include_existing=True)["tags"]}
        self.assertTrue(rows["1girl"]["is_original"])
        self.assertTrue(rows["1girl"]["is_excluded"])
        self.assertEqual(rows["1girl"]["status"], "excluded_from_post")
        # Even if the authoritative source is fetched again, local exclusions
        # survive; Modal receives effective, not raw, tags.
        p = self.prompt()
        h.prepare_prompt(p)
        archive = json.loads(p["87"]["inputs"]["selection_data"])["_archive"]["123"]
        self.assertEqual(archive["groups"]["all"], ["long_hair"])
        self.assertEqual(h.read(123)["post"]["tag_string"], "1girl test")
        self.assertEqual(h.read(123)["excluded_tags"], ["1girl", "test"])
        with self.assertRaises(ValueError):
            h.update_tags(123, excluded_tags=["not_an_original"])
        with self.assertRaises(RuntimeError):
            h.update_tags(123, excluded_tags=[], expected_revision=0)
        restored = h.update_tags(123, manual_tags=[], mode="replace", excluded_tags=["test"],
                                 expected_revision=saved["manual_revision"])
        self.assertEqual(restored["classified"]["all"], ["1girl"])
        self.assertEqual(restored["manual_tags"], [])
        self.assertEqual(restored["excluded_tags"], ["test"])
        self.assertEqual(restored["tags"], "1girl test")
        self.assertNotEqual(restored["manual_revision"],saved["manual_revision"])

    def test_danbooru_candidate_refresh_is_read_only(self):
        h.prepare(123)
        before = h.read(123)
        self.post = dict(self.post, tag_string="1girl smile")
        data = h.editor_state(123, source="danbooru")
        self.assertEqual({r["tag"] for r in data["tags"]},{"1girl","smile"})
        self.assertEqual(h.read(123), before)
        self.assertNotIn("smile",h.read(123)["post"]["tag_string"])
        self.assertNotIn("smile",h.read(123).get("manual_tags",[]))


    def test_original_bytes_dimensions_default_output_and_explicit_sample(self):
        import hashlib
        buf = BytesIO()
        Image.new("RGB", (1200, 900), (10, 20, 30)).save(buf, "PNG")
        full = buf.getvalue()
        self.post.update(image_width=1200, image_height=900, md5=hashlib.md5(full).hexdigest())
        h._download = lambda url, **kwargs: full if url == self.post["file_url"] else self.raw
        meta = h.prepare(123)
        self.assertEqual(meta["files"]["original"]["width"], 1200)
        self.assertEqual(meta["files"]["original"]["height"], 900)
        self.assertEqual(h.archive_path(123, meta["files"]["original"]["path"]).read_bytes(), full)
        self.assertEqual(meta["files"]["reference"]["width"], 24)
        original_prompt = self.prompt()
        _, files = h.prepare_prompt(original_prompt)
        self.assertEqual(files, [meta["files"]["original"]["path"]])
        sample_prompt = self.prompt()
        sample_prompt["87"]["inputs"]["node_settings"] = '{"original_resolution":false}'
        _, files = h.prepare_prompt(sample_prompt)
        self.assertEqual(files, [meta["files"]["reference"]["path"]])
        h.record(["123"], "job:original")
        self.assertTrue(h.list_entries()[0]["original_saved"])
        self.assertEqual(h.list_entries()[0]["original_width"], 1200)

    def test_buffered_donmai_response_and_repair_bypass_stale_cache(self):
        import hashlib
        # The real bridge response exposes content/status_code only; it has
        # neither __enter__ nor iter_content. Exercise production _download.
        out = BytesIO()
        Image.new("RGB", (1200, 900), (11, 22, 33)).save(out, "PNG")
        full = out.getvalue()
        self.post.update(image_width=1200, image_height=900,
                         md5=hashlib.md5(full).hexdigest())
        self.db._cdn_cache_path = lambda url: str(self.root.parent / "stale.png")
        (self.root.parent / "stale.png").write_bytes(self.raw)
        calls = []
        class Buffered:
            status_code = 200
            content = full
        def get(url, **kwargs):
            calls.append(url)
            return Buffered()
        self.db._CDN_SESSION = types.SimpleNamespace(get=get)
        h.prepare(123)
        h.record(["123"], "job:buffered")
        before = h.read(123)
        self.assertFalse(h.list_entries()[0]["original_saved"])
        h._download = self.olddownload
        self.assertEqual(h._download(self.post["file_url"]), self.raw)
        result = h.repair_original(123)
        self.assertTrue(result["original_saved"])
        self.assertEqual(calls, [self.post["file_url"]])
        self.assertEqual(h.read(123)["post"]["tag_string"], before["post"]["tag_string"])
        self.assertEqual(h.read(123)["events"], before["events"])
        self.assertEqual(h.archive_path(123, h.read(123)["files"]["original"]["path"]).read_bytes(), full)

    def test_download_reports_http_failure(self):
        self.db._cdn_cache_path = lambda url: str(self.root.parent / "missing.png")
        self.db._CDN_SESSION = types.SimpleNamespace(get=lambda *a, **k:
            types.SimpleNamespace(status_code=403, content=b"blocked"))
        errors = []
        self.assertIsNone(self.olddownload(self.post["file_url"], diagnostics=errors))
        self.assertEqual(errors, ["CDN HTTP 403"])

    def test_missing_or_wrong_resolution_is_not_original_and_repair_preserves_history(self):
        import hashlib
        buf = BytesIO()
        Image.new("RGB", (1200, 900)).save(buf, "PNG")
        full = buf.getvalue()
        self.post.update(image_width=1200, image_height=900, md5=hashlib.md5(full).hexdigest())
        # A CDN response containing only a sample must not be labeled original.
        h._download = lambda url, **kwargs: self.raw
        h.prepare(123)
        h.record(["123"], "job:old")
        h.update_tags(123, ["long_hair"], excluded_tags=["test"])
        before = h.read(123)
        self.assertFalse(h.list_entries()[0]["original_saved"])
        self.assertEqual(h.list_entries()[0]["original_status"], "missing")
        with self.assertRaisesRegex(RuntimeError, "original image unavailable"):
            h.prepare_prompt(self.prompt())
        tag_only = self.prompt()
        tag_only["87"]["inputs"]["selection_data"] = '{"post_id":123,"image_connected":false}'
        self.assertEqual(h.prepare_prompt(tag_only)[1], [])
        with self.assertRaises(RuntimeError):
            h.repair_original(123)
        self.assertEqual(h.read(123), before)
        h._download = lambda url, **kwargs: full if url == self.post["file_url"] else self.raw
        repaired = h.repair_original(123)
        self.assertTrue(repaired["original_saved"])
        after = h.read(123)
        for key in ("manual_tags", "excluded_tags", "manual_revision", "use_count", "events", "classified", "post"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(h.archive_path(123, after["files"]["original"]["path"]).read_bytes(), full)

    def test_blacklist_registration_and_other_default_do_not_bypass_output_filter(self):
        h.prepare(123)
        supplied = ["Local Test Token ZZZ", "censored", "user_blocked"]
        censored_auto = h.editor_state(123, "censored")["tags"][0]["auto_sub_category"]
        censored_category = "other" if censored_auto != "other" else "pose"
        item = h.update_tags(123, supplied, overrides={"censored":censored_category})
        self.assertEqual(item["manual_tags"], ["local_test_token_zzz", "censored", "user_blocked"])
        self.assertEqual(item["tags"], "1girl test")
        self.assertEqual(cfg.snapshot()["mappings"]["local_test_token_zzz"], "other")
        rows = {r["tag"]:r for r in h.editor_state(123, include_existing=True)["tags"]}
        self.assertTrue(rows["censored"]["is_blacklisted"])
        self.assertTrue(rows["user_blocked"]["is_blacklisted"])
        self.assertEqual(rows["local_test_token_zzz"]["current_override"], "other")
        p = self.prompt()
        h.prepare_prompt(p)
        snapshot = json.loads(p["87"]["inputs"]["selection_data"])["_archive"]["123"]["groups"]
        self.assertNotIn("censored", snapshot["all"])
        self.assertNotIn("user_blocked", snapshot["all"])
        self.assertIn("local_test_token_zzz", snapshot["general"])
        h.update_tags(123, overrides={"local_test_token_zzz":None})
        self.assertNotIn("local_test_token_zzz", cfg.snapshot()["mappings"])
        h.update_tags(123, ["censored"], mode="remove")
        self.assertEqual(cfg.snapshot()["mappings"]["censored"], censored_category)
        h.update_tags(123, ["long_hair"], overrides={"long_hair":"pose"})
        h.update_tags(123, overrides={"long_hair":"body_features"})
        self.assertNotIn("long_hair", cfg.snapshot()["mappings"])

    def test_video_reference_is_not_misrepresented_as_raster_original(self):
        self.post.update(file_ext="mp4")
        meta=h.prepare(123)
        self.assertFalse(h._list_entry(meta)["original_saved"])
        self.assertEqual(h._list_entry(meta)["original_status"], "video")
        self.assertEqual(h.choose_image(meta, True), meta["files"]["reference"])


if __name__ == "__main__":
    unittest.main()

