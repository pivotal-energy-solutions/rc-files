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


if __name__ == "__main__":
    unittest.main()
