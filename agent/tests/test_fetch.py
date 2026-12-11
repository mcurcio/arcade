import io
import unittest

from arcade_agent import fetch
from tests.helpers import CabinetTest


class ArcadeConf(CabinetTest):
    def test_default_without_the_file(self):
        self.assertEqual(fetch.profile_url(self.paths), "file:///boot/firmware/profile.json")

    def test_reads_the_profile_line(self):
        self.write("boot/firmware/arcade.conf", "# comment\n\nother=1\nprofile = http://nas.example/p.json\n")
        self.assertEqual(fetch.profile_url(self.paths), "http://nas.example/p.json")

    def test_byte_order_mark_is_ignored(self):
        (self.root / "boot/firmware").mkdir(parents=True)
        (self.root / "boot/firmware/arcade.conf").write_bytes(b"\xef\xbb\xbfprofile=http://nas.example/p.json\n")
        self.assertEqual(fetch.profile_url(self.paths), "http://nas.example/p.json")

    def test_profile_with_a_byte_order_mark_parses(self):
        from arcade_agent import profile
        self.assertEqual(profile.parse(b'\xef\xbb\xbf{"release": "v0.1.0"}'), {"release": "v0.1.0"})

    def test_empty_value_keeps_default(self):
        self.write("boot/firmware/arcade.conf", "profile=\n")
        self.assertEqual(fetch.profile_url(self.paths), fetch.DEFAULT_PROFILE_URL)


class Fetch(CabinetTest):
    def test_file_url_reads_under_root(self):
        self.write("boot/firmware/profile.json", "{}")
        self.assertEqual(fetch.fetch("file:///boot/firmware/profile.json", self.paths), b"{}")

    def test_missing_file(self):
        with self.assertRaises(fetch.FetchError):
            fetch.fetch("file:///boot/firmware/profile.json", self.paths)

    def test_remote_file_url_refused(self):
        with self.assertRaises(fetch.FetchError):
            fetch.fetch("file://nas.example/p.json", self.paths)

    def test_unsupported_scheme(self):
        with self.assertRaises(fetch.FetchError):
            fetch.fetch("ftp://nas.example/p.json", self.paths)

    def test_http_through_opener(self):
        seen = {}

        def opener(request, timeout):
            seen["url"], seen["timeout"] = request.full_url, timeout
            return io.BytesIO(b'{"release": "v1.0.0"}')

        data = fetch.fetch("http://nas.example/p.json", self.paths, opener=opener)
        self.assertEqual(data, b'{"release": "v1.0.0"}')
        self.assertEqual(seen, {"url": "http://nas.example/p.json", "timeout": fetch.TIMEOUT_SECONDS})

    def test_network_error_becomes_fetch_error(self):
        def opener(request, timeout):
            raise OSError("connection refused")

        with self.assertRaises(fetch.FetchError):
            fetch.fetch("https://nas.example/p.json", self.paths, opener=opener)

    def test_size_limit(self):
        with self.assertRaises(fetch.FetchError):
            fetch.fetch("http://x.example/p", self.paths,
                        opener=lambda r, timeout: io.BytesIO(b" " * (fetch.MAX_PROFILE_BYTES + 1)))


if __name__ == "__main__":
    unittest.main()
