import json
import os
import re
import unittest
from unittest import mock

from helpers import ROOT, Workspace
from cforge_lib import config, logic, sexpr, spice
from cforge_lib.common import ForgeError, check_expectation, format_number, parse_number


class Numbers(unittest.TestCase):
    def test_spice_suffixes(self):
        for text, value in (("10k", 1e4), ("4.7u", 4.7e-6), ("1meg", 1e6), ("1m", 1e-3), ("2.5e-9", 2.5e-9),
                            ("100nF", 1e-7), ("-3", -3), ("5\u00b5", 5e-6)):
            self.assertAlmostEqual(parse_number(text) / value, 1, places=9)
        with self.assertRaises(ForgeError):
            parse_number("lots")

    def test_format(self):
        self.assertEqual(format_number(2.5e-11, "s"), "25ps")
        self.assertEqual(format_number(0), "0")

    def test_expectations(self):
        self.assertTrue(check_expectation(5e-11, "< 100p"))
        self.assertFalse(check_expectation(2e-10, "< 100p"))
        self.assertTrue(check_expectation(1.8, "1.7..1.9"))
        self.assertFalse(check_expectation(2.0, "1.7..1.9"))
        self.assertTrue(check_expectation(5.04, "= 5 +- 1%"))
        self.assertFalse(check_expectation(5.06, "= 5 +- 1%"))
        with self.assertRaises(ForgeError):
            check_expectation(1, "about 5")


class Verdicts(unittest.TestCase):
    def test_only_an_explicit_pass_passes(self):
        self.assertEqual(logic.verdict("PASS\n", 0), "pass")
        self.assertEqual(logic.verdict("all done\n", 0), "none")
        self.assertEqual(logic.verdict("", 0), "none")

    def test_any_failure_wins(self):
        self.assertEqual(logic.verdict("PASS\nFAIL at 3\n", 0), "fail")
        self.assertEqual(logic.verdict("PASS\nERROR: tb.v:3: wrong\n", 0), "fail")
        self.assertEqual(logic.verdict("PASS\n", 1), "fail")

    def test_zero_errors_is_not_a_failure(self):
        self.assertEqual(logic.verdict("PASS: 0 errors\n", 0), "pass")
        self.assertEqual(logic.verdict("errors: 0\nPASSED\n", 0), "pass")
        self.assertEqual(logic.verdict("PASS with 10 errors\n", 0), "fail")


class Settings(Workspace):
    def test_everything_is_on_by_default(self):
        self.assertTrue(all(t["enabled"] for t in config.DEFAULTS["tools"].values()))

    def test_project_file_overrides_and_is_found_from_subfolders(self):
        self.write("circuitforge.json", {"pcb": {"track_mm": 0.3}})
        os.mkdir("deep")
        settings, used = config.load("deep")
        self.assertEqual(settings["pcb"]["track_mm"], 0.3)
        self.assertEqual(settings["pcb"]["via_mm"], config.DEFAULTS["pcb"]["via_mm"])
        self.assertTrue(used[-1].endswith("circuitforge.json"))

    def test_mistakes_are_refused(self):
        for bad in ({"pcb": {"trak_mm": 1}}, {"pcb": {"track_mm": "wide"}}, {"pcb": {"router": "magic"}},
                    {"tools": {"kicad": {"enabled": "yes"}}}, {"pcb": 3}):
            self.write("circuitforge.json", bad)
            with self.assertRaises(ForgeError):
                config.load()

    def test_set_and_get(self):
        self.assertEqual(self.cforge("config", "set", "pcb.router", "builtin")[0], 0)
        self.assertIn("builtin", self.cforge("config", "get", "pcb.router")[1])
        code, text = self.cforge("config", "set", "pcb.router", "magic")
        self.assertEqual(code, 2)
        self.assertEqual(json.load(open("circuitforge.json"))["pcb"]["router"], "builtin")

    def test_a_disabled_tool_is_not_used(self):
        self.cforge("config", "set", "tools.icarus.enabled", "false")
        self.write("a.v", "module a; endmodule\n")
        code, text = self.cforge("logic", "lint", "a.v")
        self.assertEqual(code, 2)
        self.assertIn("turned off", text)


class Files(Workspace):
    def test_sexpr_round_trip(self):
        text = '(a "x \\"y\\"" (b 1.5 -2) (c "" d))'
        self.assertEqual(sexpr.parse(sexpr.dump(sexpr.parse(text))), sexpr.parse(text))
        with self.assertRaises(ValueError):
            sexpr.parse("(a (b)")

    def test_new_never_overwrites(self):
        self.assertEqual(self.cforge("new", "logic", "thing")[0], 0)
        code, text = self.cforge("new", "logic", "thing")
        self.assertEqual(code, 2)
        self.assertIn("already exists", text)

    def test_a_folder_blocked_by_a_sandbox_is_explained(self):
        blocked = PermissionError(13, "Access is denied", "/home/me/.circuitforge/tools")
        with mock.patch("cforge_lib.setup_tools.os.makedirs", side_effect=blocked):
            code, text = self.cforge("setup", "klayout")
        self.assertEqual(code, 2)
        for part in (".circuitforge/tools", "CIRCUITFORGE_HOME", "approve"):
            self.assertIn(part, text)

    def test_deck_without_analysis_is_refused(self):
        with self.assertRaises(ForgeError):
            spice._with_control("title\nr1 a 0 1k\n.end\n", "x.raw")


class Packaging(unittest.TestCase):
    def test_manifests_agree(self):
        repo = os.path.dirname(os.path.dirname(ROOT))

        def load(*parts):
            with open(os.path.join(*parts), encoding="utf-8") as handle:
                return json.load(handle)
        claude, codex = load(ROOT, ".claude-plugin", "plugin.json"), load(ROOT, ".codex-plugin", "plugin.json")
        for key in ("name", "version", "description", "license"):
            self.assertEqual(claude[key], codex[key])
        from cforge_lib import __version__
        self.assertEqual(claude["version"], __version__)
        for market in ((".claude-plugin",), (".agents", "plugins")):
            data = load(repo, *market, "marketplace.json")
            source = data["plugins"][0]["source"]
            path = source if isinstance(source, str) else source["path"]
            self.assertTrue(os.path.samefile(os.path.join(repo, path), ROOT))

    def test_licence_is_shipped_and_klayout_files_are_marked(self):
        repo = os.path.dirname(os.path.dirname(ROOT))
        texts = [open(os.path.join(folder, "LICENSE"), encoding="utf-8").read() for folder in (ROOT, repo)]
        self.assertEqual(texts[0], texts[1])
        for folder in (os.path.join(ROOT, "scripts", "cforge_lib"), os.path.join(ROOT, "tests")):
            for name in (n for n in os.listdir(folder) if n.endswith(".py")):
                with open(os.path.join(folder, name), encoding="utf-8") as handle:
                    text = handle.read()
                uses = bool(re.search(r"^\s*(import|from) klayout", text, re.M))
                self.assertEqual(uses, text.startswith("# SPDX-License-Identifier: GPL-3.0-or-later"), name)

    def test_skills_are_well_formed(self):
        folder = os.path.join(ROOT, "skills")
        names = os.listdir(folder)
        self.assertGreaterEqual(len(names), 5)
        for name in names:
            with open(os.path.join(folder, name, "SKILL.md"), encoding="utf-8") as handle:
                text = handle.read()
            self.assertTrue(text.startswith("---\nname: %s\ndescription: Use when" % name), name)
            description = text.split("description: ", 1)[1].split("\n", 1)[0]
            self.assertLess(len(description), 1024)
            self.assertNotIn(": ", description, "%s: a colon would break the YAML header" % name)
            # Claude Code fills in its path variable; Codex does not, so every skill also gives a relative path.
            self.assertIn("In Codex, the program is `../../scripts/cforge.py`", text, name)
            self.assertTrue(os.path.isfile(os.path.join(folder, name, "..", "..", "scripts", "cforge.py")))


if __name__ == "__main__":
    unittest.main()
