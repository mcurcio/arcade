import unittest

from arcade_agent import versions


class Tags(unittest.TestCase):
    def test_mapping(self):
        self.assertEqual(versions.package_version("v1.4.0"), "1.4.0")
        self.assertEqual(versions.package_version("v0.1.0-pr.12.34"), "0.1.0~pr12.34")
        self.assertEqual(versions.package_version("v0.1.0-pr.c0123456789ab"), "0.1.0~prc0123456789ab")

    def test_rejects_non_tags(self):
        for bad in ("1.4.0", "v1.4", "v01.0.0", "v1.0.0-rc.1", "v1.0.0-pr.0.1", "v1.0.0/../x",
                    "v0.1.0-pr.c0123456789a", "v0.1.0-pr.c0123456789AB", "v0.1.0-pr.0123456789ab"):
            with self.subTest(bad), self.assertRaises(ValueError):
                versions.package_version(bad)


class Compare(unittest.TestCase):
    def test_debian_ordering(self):
        # A build-id preview (~prc...) sorts above the older ~pr<N>.<R> form and below its release.
        ordered = ["0.1.0~pr3.9", "0.1.0~pr12.2", "0.1.0~pr12.34", "0.1.0~prc0123456789ab", "0.1.0", "0.1.1",
                   "0.10.0", "1:0.0.1"]
        for a, b in zip(ordered, ordered[1:]):
            with self.subTest(a=a, b=b):
                self.assertLess(versions.compare(a, b), 0)
                self.assertGreater(versions.compare(b, a), 0)

    def test_equal_and_revisions(self):
        self.assertEqual(versions.compare("1.0", "1.0"), 0)
        self.assertEqual(versions.compare("1.00", "1.0"), 0)
        self.assertLess(versions.compare("1.0-1", "1.0-2"), 0)
        self.assertLess(versions.compare("2.1+arcade1", "2.1+arcade2"), 0)
        self.assertLess(versions.compare("1.0a", "1.0+"), 0)  # letters sort before other characters


if __name__ == "__main__":
    unittest.main()
