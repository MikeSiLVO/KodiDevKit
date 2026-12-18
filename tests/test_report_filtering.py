"""Tests for the HTML report and the text-export filters that mirror its toggles."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from libs.reporting import text as T
from libs.reporting import html as H


def _report():
    return {
        "skin_name": "skin.test",
        "skin_path": "/skin",
        "timestamp": "now",
        "all_issues": {
            "XML Validation": [
                {"file": "/skin/16x9/Home.xml", "line": 10, "message": "plain error", "severity": "error"},
                {"file": "/skin/16x9/Home.xml", "line": 11, "message": "plain warning", "severity": "warning"},
                {"file": "/skin/16x9/Home.xml", "line": 12, "message": "tag (from include 'X')",
                 "severity": "warning", "include_name": "X"},
                {"file": "/skin/16x9/Home.xml", "line": 13, "message": "include error",
                 "severity": "error", "include_name": "X"},
            ],
        },
    }


def _count(txt):
    """Count the issue rows in the text report."""
    return sum(1 for line in txt.splitlines() if line.strip().startswith(("ERROR ", "WARNING ", "HINT ")))


class TestExportFiltering(unittest.TestCase):
    def test_no_filters_exports_everything(self):
        self.assertEqual(_count(T.generate_text_report(_report())), 4)

    def test_hide_warnings_keeps_only_errors(self):
        txt = T.generate_text_report(_report(), hidden_severities={"warning"})
        self.assertEqual(_count(txt), 2)
        self.assertNotIn("plain warning", txt)

    def test_hide_include_warnings_drops_only_include_warning(self):
        """Hiding include warnings drops the include warning but keeps the include error."""
        txt = T.generate_text_report(_report(), hide_include_warnings=True)
        self.assertEqual(_count(txt), 3)
        self.assertNotIn("from include 'X'", txt)
        self.assertIn("include error", txt)

    def test_combined_filters(self):
        txt = T.generate_text_report(
            _report(), hidden_severities={"warning"}, hide_include_warnings=True
        )
        self.assertEqual(_count(txt), 2)

    def test_filter_note_present_when_filtering(self):
        """The filter note shows only when something is filtered."""
        txt = T.generate_text_report(_report(), hidden_severities={"warning"})
        self.assertIn("Filters:", txt)
        self.assertNotIn("Filters:", T.generate_text_report(_report()))

    def test_issue_visible_predicate(self):
        inc_warn = {"severity": "warning", "include_name": "X"}
        self.assertFalse(T.issue_visible(inc_warn, frozenset(), True))
        self.assertTrue(T.issue_visible(inc_warn, frozenset(), False))
        inc_err = {"severity": "error", "include_name": "X"}
        self.assertTrue(T.issue_visible(inc_err, frozenset(), True))


class TestHtmlIncludeTagging(unittest.TestCase):
    def test_include_warning_rows_tagged_and_toggle_present(self):
        import tempfile
        out = os.path.join(tempfile.mkdtemp(), "r.html")
        H.generate_html_report(_report()["all_issues"], "skin.test", "/skin", output_path=out, server_port=48273)
        doc = open(out, encoding="utf-8").read()
        # Include warning tagged on its category row and file list item (2 elements).
        self.assertEqual(doc.count('from-include"'), 2)
        self.assertIn("toggleIncludeWarnings(this)", doc)
        self.assertIn('id="export-link"', doc)

    def test_default_toggle_states(self):
        """Errors + Warnings shown by default; include warnings hidden."""
        import tempfile
        out = os.path.join(tempfile.mkdtemp(), "r.html")
        H.generate_html_report(_report()["all_issues"], "skin.test", "/skin", output_path=out, server_port=48273)
        doc = open(out, encoding="utf-8").read()
        self.assertIn("const hiddenSeverities = new Set();", doc)
        self.assertIn("let includeWarningsHidden = true;", doc)
        self.assertIn('class="sev-toggle active" data-severity="warning"', doc)
        self.assertIn('class="sev-toggle" data-filter="include"', doc)


class TestQuickPanelFiltering(unittest.TestCase):
    """`InfoProvider` applies the include-warning filter the panel has no render step for."""

    def _provider(self, hide):
        from libs.infoprovider.provider import InfoProvider

        provider = InfoProvider()
        provider.settings = {"hide_include_warnings": hide}
        provider.check_variables = lambda *a, **k: _report()["all_issues"]["XML Validation"]
        return provider

    def test_include_warning_hidden_by_default(self):
        rows = self._provider(True).get_check_listitems("variable")
        self.assertEqual([r["message"] for r in rows],
                         ["plain error", "plain warning", "include error"])

    def test_setting_off_keeps_everything(self):
        rows = self._provider(False).get_check_listitems("variable")
        self.assertEqual(len(rows), 4)


def _muted_report():
    """Report whose second warning a `kdk-ignore` comment on the line above mutes."""
    report = _report()
    rows = report["all_issues"]["XML Validation"]
    rows[1] = {**rows[1], "muted": {"line": 10, "reason": "debug overlay"}}
    return report


def _html(all_issues):
    """HTML report text for the issues."""
    import tempfile
    out = os.path.join(tempfile.mkdtemp(), "r.html")
    H.generate_html_report(all_issues, "skin.test", "/skin", output_path=out, server_port=48273)
    with open(out, encoding="utf-8") as f:
        return f.read()


class TestMutedRows(unittest.TestCase):
    """Muted rows, counted apart in both reports and kept out of the quick panel."""

    def test_text_export_lists_muted_row_under_its_note(self):
        """The row stays under its note after the counted rows, and the totals count it apart."""
        txt = T.generate_text_report(_muted_report())
        self.assertEqual(_count(txt), 4)
        self.assertIn("File: /skin/16x9/Home.xml  (1 muted warning)", txt)
        rows = [line.strip() for line in txt.splitlines() if line.strip()]
        note = rows.index("Muted by kdk-ignore at line 10: debug overlay")
        self.assertTrue(rows[note - 1].startswith("ERROR    line 13 "))
        self.assertTrue(rows[note + 1].startswith("WARNING  line 11    plain warning"))
        self.assertIn("Total Issues: 3", txt)
        self.assertIn("Muted: 1", txt)

    def test_text_export_hides_muted_when_asked(self):
        """The muted filter drops the row and says so."""
        txt = T.generate_text_report(_muted_report(), hide_muted=True)
        self.assertEqual(_count(txt), 3)
        self.assertNotIn("plain warning", txt)
        self.assertIn("muted issues hidden", txt)

    def test_html_marks_muted_row_and_counts_it_apart(self):
        """Rows carry the class and note, with a separate total and a legend row."""
        doc = _html(_muted_report()["all_issues"])
        self.assertEqual(doc.count(' muted"'), 2)
        self.assertEqual(doc.count("Muted by kdk-ignore at line 10: debug overlay"), 2)
        self.assertIn('<div class="stat-number stat-number-muted">1</div>', doc)
        self.assertIn('<div class="stat-number stat-number-warning">1</div>', doc)
        self.assertIn("toggleMuted(this)", doc)
        self.assertIn("<strong>Muted</strong>", doc)

    def test_html_without_muted_rows_has_no_muted_controls(self):
        """A report with nothing muted shows no muted button, total, column or legend row."""
        doc = _html(_report()["all_issues"])
        self.assertNotIn("toggleMuted(this)", doc)
        self.assertNotIn('class="stat-number stat-number-muted"', doc)
        self.assertNotIn("<th>Muted</th>", doc)
        self.assertNotIn("<strong>Muted</strong>", doc)

    def test_quick_panel_drops_muted_rows(self):
        """Muted rows stay out of the quick panel, the skinner's own view."""
        from libs.infoprovider.provider import InfoProvider

        provider = InfoProvider()
        provider.settings = {"hide_include_warnings": False}
        provider.check_variables = lambda *a, **k: _muted_report()["all_issues"]["XML Validation"]
        rows = provider.get_check_listitems("variable")
        self.assertNotIn("plain warning", [r["message"] for r in rows])
        self.assertEqual(len(rows), 3)


def _hint_report():
    """Report with one hint beside the error and warning rows."""
    report = _report()
    report["all_issues"]["XML Validation"].append(
        {"file": "/skin/16x9/Home.xml", "line": 14, "message": "redundant tag", "severity": "hint"})
    return report


class TestHints(unittest.TestCase):
    """Hint rows: counted apart, hidden by default in the HTML report, filtered in the export."""

    def test_html_hides_hints_by_default_and_counts_them_apart(self):
        """The hint filter starts off, with its own total, column, legend row and badge style."""
        doc = _html(_hint_report()["all_issues"])
        self.assertIn('const hiddenSeverities = new Set(["hint"]);', doc)
        self.assertIn('class="sev-toggle" data-severity="hint"', doc)
        self.assertIn("&#x2139; Hints (1)</button>", doc)
        self.assertIn('<div class="stat-number stat-number-hint">1</div>', doc)
        self.assertIn('<div class="stat-number stat-number-warning">2</div>', doc)
        self.assertIn("<th>Hints</th>", doc)
        self.assertIn("<strong>Hint</strong>", doc)
        self.assertIn(".sev-badge.severity-hint", doc)

    def test_html_without_hints_has_no_hint_controls(self):
        """A report with no hint shows no hint button, total, column or legend row."""
        doc = _html(_report()["all_issues"])
        self.assertNotIn('data-severity="hint"', doc)
        self.assertNotIn('class="stat-number stat-number-hint"', doc)
        self.assertNotIn("<th>Hints</th>", doc)
        self.assertNotIn("<strong>Hint</strong>", doc)

    def test_text_export_hides_hints_when_asked(self):
        """The export lists the hint, and drops it and says so when hints are hidden."""
        self.assertEqual(_count(T.generate_text_report(_hint_report())), 5)
        txt = T.generate_text_report(_hint_report(), hidden_severities={"hint"})
        self.assertEqual(_count(txt), 4)
        self.assertIn("hints hidden", txt)


class TestHtmlRows(unittest.TestCase):
    """Cells and counts the HTML report shows per issue and per file."""

    def test_issue_without_a_type_has_an_empty_type_cell(self):
        """An issue with no type leaves its type cell blank, without an empty <code> element."""
        doc = _html({"Kodi Repo": [{"file": "/skin/addon.xml", "line": 3, "message": "m", "severity": "warning"}]})
        self.assertNotIn("<code></code>", doc)

    def test_file_with_one_issue_says_issue(self):
        """A file's badge counts one issue in the singular and more in the plural."""
        doc = _html(_report()["all_issues"])
        self.assertIn('<span class="badge">4 issues</span>', doc)
        one = _html({"XML Validation": _report()["all_issues"]["XML Validation"][:1]})
        self.assertIn('<span class="badge">1 issue</span>', one)


if __name__ == "__main__":
    unittest.main()
