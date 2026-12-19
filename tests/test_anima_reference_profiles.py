import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("profiles", Path(__file__).resolve().parents[1] / "py/anima_reference_profiles.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class Ref:
    shape = (1, 64, 64, 3)

class RoutingTests(unittest.TestCase):
    def test_counts(self):
        for prompt, expected in [
            ("1girl, solo", 1), ("1girl, 1boy", 1),
            ("2girls", 2), ("2girls, multiple_girls", 2),
            ("2girls, multiple boys", 2), ("2 girls", 2), ("2_girls", 2),
            ("1girl, multiple boys", 1), ("3girls", 1),
            ("multiple_girls", 1), ("2boys", 1), ("1girl, 1boy", 1),
            ("12girls", 1), ("2girls_only", 1), ("", 1),
        ]:
            with self.subTest(prompt=prompt):
                self.assertEqual(m.main_count(prompt), expected)

    def test_router(self):
        r=m.AnimaCharaPairRouter()
        a=(Ref(),Ref(),"a","outfit a")
        b=(Ref(),Ref(),"b","outfit b")
        for prompt,n in [("1girl,1boy",1),("3girls",1),("multiple_girls",1),
                         ("2boys",1),("2girls,multiple_girls",2),("2 girls",2)]:
            self.assertEqual(r.check_lazy_status(prompt,True,A=a), ["B"] if n==2 else [])
            x=r.route(prompt,A=a,B=b if n==2 else None)
            self.assertIs(x[0],a[0])
            self.assertIs(x[1],b[0] if n==2 else a[1])
            self.assertEqual(x[2],n==2)
            self.assertEqual(x[4],"a, b" if n==2 else "a")

if __name__ == "__main__":
    unittest.main()
