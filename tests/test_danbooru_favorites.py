import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

root=Path(__file__).resolve().parents[1]
pkg=types.ModuleType("favorite_test")
pkg.__path__=[str(root/"py")]
sys.modules[pkg.__name__]=pkg
for name, attrs in {
    "config":{"load_settings":lambda:{}},
    "donmai_client":{"get":lambda *a,**k:None},
    "danbooru_history":{"pid_of":lambda p:str(int(p)), "is_upload_id":lambda p:p>=10**14}
}.items():
    module=types.ModuleType(pkg.__name__+"."+name)
    module.__dict__.update(attrs)
    sys.modules[module.__name__]=module
spec=importlib.util.spec_from_file_location(pkg.__name__+".danbooru_favorites",root/"py/danbooru_favorites.py")
fav=importlib.util.module_from_spec(spec)
spec.loader.exec_module(fav)

class FavoriteTest(unittest.TestCase):
    def test_explicit_actions_and_no_anonymous_fallback(self):
        state=False
        def request(url, **kwargs):
            nonlocal state
            self.assertEqual(kwargs["auth"],("alice","test-key"))
            self.assertFalse(kwargs["auth_fallback"])
            method=kwargs["method"]
            if method=="POST":
                self.assertTrue(url.endswith("/favorites.json"))
                self.assertEqual(kwargs["data"],{"post_id":42})
                state=True
            elif method=="DELETE":
                self.assertTrue(url.endswith("/favorites/42.json"))
                state=False
            return types.SimpleNamespace(status_code=200,json=lambda:[{"user_id":7,"post_id":42}] if state else [])
        with patch.object(fav,"load_settings",return_value={"danbooru_username":"alice","danbooru_api_key":"test-key","danbooru_user_id":"7"}), patch.object(fav,"get",side_effect=request):
            self.assertFalse(fav.favorite(42)["favorited"])
            self.assertTrue(fav.favorite(42,"add")["favorited"])
            self.assertFalse(fav.favorite(42,"remove")["favorited"])
            with self.assertRaises(ValueError):
                fav.favorite(10**14,"add")
        self.assertFalse(fav.favorite(42)["configured"])
        with self.assertRaises(ValueError):
            fav.favorite(42,"add")

if __name__=="__main__":
    unittest.main()
