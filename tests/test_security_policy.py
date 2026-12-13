"""Run without importing ComfyUI: python tests/test_security_policy.py."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("security_policy", Path(__file__).resolve().parents[1] / "py" / "security_policy.py")
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)


class SecurityPolicyTests(unittest.TestCase):
    def test_service_urls(self):
        for url in ("https://danbooru.donmai.us/posts.json", "https://cdn.donmai.us/x.png", "https://img3.gelbooru.com/a.jpg"):
            self.assertEqual(policy.require_https(url), url)

    def test_rejected_urls(self):
        for url in ("http://danbooru.donmai.us/", "https://localhost/", "https://127.0.0.1/", "https://donmai.us.example.org/", "https://user@donmai.us/", "https://donmai.us:8443/", "file:///etc/passwd"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                policy.require_https(url)

    def test_raster_signatures(self):
        self.assertEqual(policy.raster_type(b"\x89PNG\r\n\x1a\n"), "image/png")
        self.assertEqual(policy.raster_type(b"\xff\xd8\xff"), "image/jpeg")
        for value in (b"<html>", b"<svg>", b"{}", b""):
            with self.assertRaises(ValueError):
                policy.raster_type(value)

    def test_image_boundary(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(policy.image_path(root, "a.png").name, "a.png")
            for name in ("../a.png", "/a.png", "a.html", "a\\b.png"):
                with self.assertRaises(ValueError):
                    policy.image_path(root, name)
            (Path(root) / "link.png").symlink_to("/etc/passwd")
            with self.assertRaises(ValueError):
                policy.image_path(root, "link.png")


if __name__ == "__main__":
    unittest.main()
