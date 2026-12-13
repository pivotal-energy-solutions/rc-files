"""Tests for bin/check-error-pages.py:  python3 -m unittest discover -s bin -p 'test_*.py'"""

__author__ = "Steven K"
__date__ = "12/08/26 9:45 PM"
__copyright__ = "Copyright 2011-2026 Pivotal Energy Solutions. All rights reserved."
__credits__ = ["Steven K"]

import importlib.util
import json
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(HERE, "..", "usr", "share", "nginx", "html")
RULES = os.path.join(HERE, "..", "tests", "fixtures", "page_rules")
FETCH_SH = os.path.join(HERE, "brand-fetch.sh")
DEFAULT_CONF = os.path.join(HERE, "..", "etc", "nginx", "conf.d", "default.conf")
BASICS_CONF = os.path.join(HERE, "..", "etc", "nginx", "default.d", "basics.conf")

#: host -> the page suffix nginx must pick for it (axis core/sources/sites.csv themes these hosts)
HOSTS = {
    "axis.pivotalenergy.net": "",
    "beta.pivotalenergy.net": "",
    "pivotalenergysolutions.com": "",
    "10.0.1.12": "",
    "neea.pivotalenergy.net": "-neea",
    "neea.beta.pivotalenergy.com": "-neea",
    "homeinnovation.pivotalenergy.com": "-home-innovation",
    "homeinnovation.staging.pivotalenergy.net": "-home-innovation",
    "apex.pivotalenergy.net": "-apex",
    "apex.beta.pivotalenergy.com": "-apex",
    "www.neea-example.com": "",
}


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


class SkinTests(unittest.TestCase):
    def test_every_skin_has_its_three_pages_checked(self):
        for suffix, skin in CHECK.SKINS.items():
            for page_name, source in (("404", "404"), ("50x", "50x"), ("_maintenance", "maintenance")):
                name = f"{page_name}{suffix}.html"
                with self.subTest(name):
                    self.assertIn(name, CHECK.PAGES)
                    self.assertEqual(CHECK.SOURCES[name], f"pages/{skin}/{source}.html")
        self.assertEqual(set(CHECK.SKINS.values()), {"pivotal", "neea", "home-innovation", "apex"})

    def test_brand_fetch_selects_every_page_from_its_source(self):
        with open(FETCH_SH, encoding="utf-8") as f:
            select = re.search(r"--select '([^']+)'", f.read()).group(1)
        pairs = dict(item.split("=")[::-1] for item in select.split(","))
        self.assertEqual(pairs, CHECK.SOURCES)


def brand_suffix_map():
    """The (regex, suffix) pairs of the $brand_page_suffix map in default.conf, and its default."""
    with open(DEFAULT_CONF, encoding="utf-8") as f:
        block = re.search(r"map \$host \$brand_page_suffix \{(.*?)\}", f.read(), re.S).group(1)
    default, rules = None, []
    for key, value in re.findall(r'^\s*(\S+)\s+"([^"]*)";', block, re.M):
        if key == "default":
            default = value
        else:
            rules.append((re.compile(key.removeprefix("~*").removeprefix("~"), re.I), value))
    return default, rules


def suffix_for(host):
    default, rules = brand_suffix_map()
    return next((value for regex, value in rules if regex.search(host)), default)


class HostMapTests(unittest.TestCase):
    def test_each_host_gets_its_skins_pages(self):
        for host, suffix in HOSTS.items():
            with self.subTest(host):
                self.assertEqual(suffix_for(host), suffix)

    def test_every_suffix_the_map_can_pick_has_its_pages(self):
        default, rules = brand_suffix_map()
        for suffix in {default, *(value for _, value in rules)}:
            with self.subTest(suffix):
                self.assertIn(suffix, CHECK.SKINS)

    def test_error_pages_and_maintenance_use_the_hosts_suffix(self):
        with open(BASICS_CONF, encoding="utf-8") as f:
            basics = f.read()
        for page_name in ("404", "50x"):
            self.assertIn(f"try_files /{page_name}$brand_page_suffix.html /{page_name}.html =404;", basics)
        with open(DEFAULT_CONF, encoding="utf-8") as f:
            conf = f.read()
        self.assertEqual(conf.count("try_files /maintenance$brand_page_suffix.html /maintenance.html @default;"), 2)
        self.assertNotIn("try_files /maintenance.html @default;", conf)


class CopyTests(unittest.TestCase):
    def test_50x_says_error_500_or_50x(self):
        self.assertEqual(problems(page("<h1>Error 500</h1>")), [])
        self.assertEqual(problems(page("<h1>50x</h1>").replace(b"Error 500", b"Oops")), [])

    def test_a_bare_50_is_not_enough(self):
        data = page("<p>Back in 50 minutes</p>").replace(b"Error 500", b"Oops")
        self.assertTrue(any("does not say" in p for p in problems(data)), problems(data))


class PageRuleFixtureTests(unittest.TestCase):
    """The vendored brand-fetch.py's page rules reproduce the brand package's shared fixture exactly."""

    def test_rules_equal_the_fixture(self):
        with open(os.path.join(RULES, "rules.json"), encoding="utf-8") as f:
            self.assertEqual(CHECK.BF.PAGE_RULES, json.load(f))

    def test_cases(self):
        with open(os.path.join(RULES, "cases.json"), encoding="utf-8") as f:
            cases = json.load(f)["cases"]
        self.assertGreater(len([c for c in cases if c["expect"] == "reject"]), 90)
        for case in cases:
            if "body_file" in case:
                with open(os.path.join(RULES, case["body_file"]), "rb") as f:
                    data = f.read()
            elif "body_hex" in case:
                data = bytes.fromhex(case["body_hex"])
            else:
                data = case["body"].encode("utf-8")
            with self.subTest(case["name"]):
                expected = [] if case["expect"] == "accept" else case["problems"]
                self.assertEqual(CHECK.BF.page_problems(case["path"], data), expected)


class PageRuleCheckTests(unittest.TestCase):
    """The checker applies those rules to each page, without its GENERATED header."""

    def assert_fails(self, data, what):
        found = problems(data)
        self.assertTrue(any(what in p for p in found), (data, found))

    def test_active_content_fails(self):
        self.assert_fails(page("<script>void 0</script>"), "the tag <script> is not allowed")
        self.assert_fails(page('<a href="/" onclick="void 0">x</a>'), "the attribute onclick on <a> is not allowed")

    def test_any_meta_http_equiv_fails(self):
        for meta in (
            '<meta http-equiv="refresh" content="0; url=https://evil.example/">',
            '<meta http-equiv="refresh" content="30; url=/">',
            '<meta http-equiv="Cache-Control" content="no-store">',
        ):
            self.assert_fails(page("", head=meta), "no <meta http-equiv> is allowed")

    def test_links_off_the_site_fail(self):
        self.assert_fails(page('<a href="https://evil.example/">x</a>'), "leaves the site")

    def test_the_support_link_local_links_and_favicons_pass(self):
        body = (
            '<a href="https://support.pivotalenergysolutions.com">s</a>'
            '<a href="/">h</a><a href="">r</a><a href="#x">t</a>'
        )
        head = '<link rel="icon" type="image/png" sizes="32x32" href="/favicon-32x32.png">'
        self.assertEqual(problems(page(body, head=head)), [])

    def test_the_generated_header_is_stripped_first(self):
        bf = CHECK.BF
        headed = bf.add_generated_header("pages/pivotal/50x.html", page("<h1>Error 500</h1>"), "0.2.0")
        self.assertIn(b"<!--", headed)
        self.assertEqual(problems(headed), [])


if __name__ == "__main__":
    unittest.main()
