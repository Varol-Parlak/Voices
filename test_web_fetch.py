import socket
import time
import unittest

from web_fetch import destination, fetch_hop, origin, public_address


def answer(host, port, *_):
    return [(socket.AF_INET, ("93.184.216.34", port))]


class DocumentationFetchTests(unittest.TestCase):
    def call(self, url, transport, resolver=answer, limit=50):
        return fetch_hop(url, time.monotonic() + 1, lambda: None, output_limit=limit,
                         resolver=resolver, transport=transport)

    def test_rejects_nonpublic_and_mixed_answers_before_connecting(self):
        def fail(*_):
            self.fail("Attempted a connection")
        for address in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "100.64.1.2", "224.0.0.1",
                        "::ffff:127.0.0.1", "fe80::1", "64:ff9b::7f00:1"):
            with self.subTest(address=address):
                self.assertFalse(public_address(address))
        for url in ("http://example.com", "https://localhost", "https://example.com@evil.example/",
                    "https://example.com\\@evil.example/", "https://[2001:4860::1]junk"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                destination(url)
        with self.assertRaisesRegex(ValueError, "public DNS"):
            self.call("https://example.com", fail,
                      lambda host, port, *_: answer(host, port) + [(socket.AF_INET, ("127.0.0.1", port))])

    def test_redirect_is_returned_as_a_separate_destination(self):
        result = self.call("https://DOCS.example:443/a#ignored",
                           lambda *_: (302, "//reference.example/guide", "", b"", False))
        self.assertEqual(result["redirect"], "https://reference.example/guide")
        self.assertEqual(origin(result["redirect"]), "https://reference.example")

    def test_html_is_bounded_and_labelled_untrusted(self):
        result = self.call("https://example.com/",
                           lambda *_: (200, "", "text/html", b"<style>bad</style><p>Hello<script>x</script> world</p>", False),
                           limit=9)
        self.assertTrue(result["untrusted"])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["text"], "\nHello wo")
