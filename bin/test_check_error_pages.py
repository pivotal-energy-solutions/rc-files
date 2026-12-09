"""Tests for bin/check-error-pages.py:  python3 -m unittest discover -s bin -p 'test_*.py'"""

__author__ = "Steven K"
__date__ = "12/08/26 9:45 PM"
__copyright__ = "Copyright 2011-2026 Pivotal Energy Solutions. All rights reserved."
__credits__ = ["Steven K"]

import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(HERE, "..", "usr", "share", "nginx", "html")


def load():
    spec = importlib.util.spec_from_file_location("check_error_pages", os.path.join(HERE, "check-error-pages.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHECK = load()
LOGO = '<svg viewBox="0 0 1 1"><rect width="1" height="1"/></svg>'


def page(body: str, head: str = "") -> bytes:
    return f"<!DOCTYPE html>\n<html><head>{head}<title>Error 500</title></head><body>{LOGO}{body}</body></html>\n".encode()


def problems(data: bytes, name: str = "50x.html") -> list[str]:
    return CHECK.page_problems(name, data, CHECK.PAGES[name])


class CommittedPagesTests(unittest.TestCase):
    def test_the_committed_pages_pass(self):
        self.assertEqual(CHECK.check(os.path.normpath(HTML)), [])


class CopyTests(unittest.TestCase):
    def test_50x_says_error_500_or_50x(self):
        self.assertEqual(problems(page("<h1>Error 500</h1>")), [])
        self.assertEqual(problems(page("<h1>50x</h1>").replace(b"Error 500", b"Oops")), [])

    def test_a_bare_50_is_not_enough(self):
        data = page("<p>Back in 50 minutes</p>").replace(b"Error 500", b"Oops")
        self.assertTrue(any("does not say" in p for p in problems(data)), problems(data))


class MetaRefreshTests(unittest.TestCase):
    def test_a_refresh_to_another_host_fails(self):
        for meta in (
            '<meta http-equiv="refresh" content="0; url=https://evil.example/">',
            "<meta content='5;URL=//evil.example/x' http-equiv='Refresh'>",
        ):
            found = problems(page("", head=meta))
            self.assertTrue(any("refresh" in p for p in found), (meta, found))

    def test_a_local_refresh_passes(self):
        self.assertEqual(problems(page("", head='<meta http-equiv="refresh" content="30">')), [])
        self.assertEqual(problems(page("", head='<meta http-equiv="refresh" content="30; url=/">')), [])


class ActiveContentTests(unittest.TestCase):
    def test_each_kind_of_active_content_fails(self):
        for snippet in (
            "<script>void 0</script>",
            "<SCRIPT src=x.js></SCRIPT>",
            '<a href="#" onclick="void 0">x</a>',
            '<svg onload="void 0"></svg>',
            '<a href="javascript:void(0)">x</a>',
            '<a href="JavaScript:location.reload()">x</a>',
            "<iframe></iframe>",
            "<object></object>",
            "<embed>",
            "<svg><foreignObject></foreignObject></svg>",
            '<iframe srcdoc="x"></iframe>',
        ):
            found = problems(page(snippet))
            self.assertTrue(any("active content" in p for p in found), (snippet, found))

    def test_words_that_merely_contain_on_pass(self):
        data = page('<p class="m3-body" data-content="x">Based on your session, content=ok</p>')
        self.assertEqual(problems(data), [])


class BypassTests(unittest.TestCase):
    """Forms that slipped past the regex scanner: each must fail."""

    def assert_fails(self, data, what):
        found = problems(data)
        self.assertTrue(any(what in p for p in found), (data, found))

    def test_a_quoted_greater_than_does_not_end_the_meta_tag(self):
        meta = '<meta data-x=">" http-equiv="refresh" content="0; url=https://evil.example/">'
        self.assert_fails(page("", head=meta), "refresh")

    def test_content_is_the_attribute_not_a_suffix_of_another(self):
        meta = '<meta http-equiv="refresh" data-content="5" content="0; url=https://evil.example/">'
        self.assert_fails(page("", head=meta), "refresh")

    def test_a_refresh_target_without_url_equals(self):
        meta = '<meta http-equiv="refresh" content="0; https://evil.example/">'
        self.assert_fails(page("", head=meta), "refresh")

    def test_a_quoted_refresh_target(self):
        meta = """<meta http-equiv="refresh" content="0; URL = 'https://evil.example/'">"""
        self.assert_fails(page("", head=meta), "refresh")

    def test_an_unparseable_refresh_fails_closed(self):
        meta = '<meta http-equiv="refresh" content="soon; url=/">'
        self.assert_fails(page("", head=meta), "refresh")

    def test_encoded_javascript_urls(self):
        for href in ("jav&#x61;script:void(0)", "java&#9;script:void(0)", "&#106;avascript:void(0)", " java\nscript:x"):
            self.assert_fails(page(f'<a href="{href}">x</a>'), "active content")

    def test_other_schemes_and_look_alike_hosts(self):
        for href in (
            "mailto:x@example.com",
            "data:text/html,x",
            "http://support.pivotalenergysolutions.com",
            "https://support.pivotalenergysolutions.com.evil.example/",
            "https://support.pivotalenergysolutions.com@evil.example/",
            "/\\evil.example/",
        ):
            self.assert_fails(page(f'<a href="{href}">x</a>'), "external requests")

    def test_an_encoded_css_url_in_a_style_attribute(self):
        self.assert_fails(page('<p style="background:u&#114;l(https://evil.example/x.png)">x</p>'), "external requests")

    def test_duplicate_attributes_imagesrcset_ping_and_backslash_paths(self):
        for snippet in (
            '<meta http-equiv="x" content="1" http-equiv="refresh" content="0; url=https://evil.example/">',
            '<a href="/" HREF="https://evil.example/">x</a>',
            '<link rel="preload" as="image" imagesrcset="https://evil.example/x.png 1x">',
            '<a href="/" ping="https://evil.example/">x</a>',
            '<a href="\\\\\\\\evil.example/">x</a>',
            '<img src="/\\\\evil.example/x.png">',
        ):
            found = problems(page(snippet))
            self.assertTrue(found, snippet)

    def test_the_support_link_and_local_links_still_pass(self):
        body = (
            '<a href="https://support.pivotalenergysolutions.com">s</a>'
            '<a href="https://support.pivotalenergysolutions.com/hc/en-us">s</a>'
            '<a href="/">h</a><a href="">r</a><a href="#x">t</a><link rel="icon" href="/favicon-32x32.png">'
        )
        self.assertEqual(problems(page(body, head='<meta http-equiv="refresh" content="30; url=/">')), [])


if __name__ == "__main__":
    unittest.main()
