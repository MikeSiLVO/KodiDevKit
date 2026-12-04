"""Plain-text validation report for the export endpoint, free of `sublime`."""

from typing import Container

from ..validation.constants import SEVERITY_ERROR, SEVERITY_WARNING
from ..validation.suppress import muted_note


def issue_visible(issue, hidden_severities, hide_include_warnings, hide_muted=False):
    """True when the issue passes the HTML report's severity, include-warning and muted filters."""
    severity = issue.get("severity", SEVERITY_WARNING)
    if severity in hidden_severities:
        return False
    if hide_muted and issue.get("muted"):
        return False
    if hide_include_warnings and issue.get("include_name") and severity != SEVERITY_ERROR:
        return False
    return True


def generate_text_report(report_data, *, hidden_severities: Container[str] = frozenset(),
                         hide_include_warnings=False, hide_muted=False):
    """Generate the text report, honoring the same filters as the HTML report."""
    shown, hidden = _shown_issues(report_data.get("all_issues", {}), hidden_severities,
                                  hide_include_warnings, hide_muted)
    lines = _heading("KODI SKIN VALIDATION REPORT", "=")
    lines += [f"Skin: {report_data.get('skin_name', 'Unknown')}",
              f"Path: {report_data.get('skin_path', 'Unknown')}",
              f"Generated: {report_data.get('timestamp', 'Unknown')}", ""]
    lines += _heading("SUMMARY", "=")
    lines += _summary(shown, hidden, _describe_filters(hidden_severities, hide_include_warnings, hide_muted))
    lines += _heading("ISSUES BY CATEGORY", "-")
    for category, issues in shown.items():
        lines += _category_lines(category, issues)
    lines += ["", "=" * 80, "END OF REPORT", "=" * 80]
    return "\n".join(lines)


def _heading(title, rule):
    """Lines for a section title between two full-width rules, then a blank."""
    return [rule * 80, title, rule * 80, ""]


def _shown_issues(all_issues, hidden_severities, hide_include_warnings, hide_muted):
    """Issues the filters keep, by category with empty ones dropped, and how many they hid."""
    shown = {}
    hidden = 0
    for category, issues in all_issues.items():
        kept = [issue for issue in issues
                if issue_visible(issue, hidden_severities, hide_include_warnings, hide_muted)]
        hidden += len(issues) - len(kept)
        if kept:
            shown[category] = kept
    return shown, hidden


def _summary(shown, hidden, filter_notes):
    """Summary lines: issue, muted and category counts, then any filters and what they hid."""
    total = sum(len(issues) for issues in shown.values())
    muted = sum(1 for issues in shown.values() for issue in issues if issue.get("muted"))
    lines = [f"Total Issues: {total - muted}"]
    if muted:
        lines.append(f"Muted: {muted}")
    lines.append(f"Categories: {len(shown)}")
    if filter_notes:
        lines += ["", f"Filters: {filter_notes} ({hidden} issue{'s' if hidden != 1 else ''} hidden)"]
    lines.append("")
    return lines


def _category_lines(category, issues):
    """Lines for one category: its heading, then its issues by file in path order."""
    lines = ["", "#" * 60, f"# {category.upper()} ({len(issues)} issues)", "#" * 60, ""]
    by_file = {}
    for issue in issues:
        by_file.setdefault(issue.get("file", "Unknown"), []).append(issue)
    for file_path in sorted(by_file):
        lines += _file_lines(file_path, by_file[file_path])
    return lines


def _file_lines(file_path, issues):
    """Lines for one file's issues, muted ones grouped under the directive that mutes them."""
    lines = [f"  File: {file_path}{_muted_count(issues)}", f"  {'-' * 76}"]
    by_mute = {}
    for issue in issues:
        mute = issue.get("muted")
        if mute:
            by_mute.setdefault((mute["line"], mute.get("reason") or ""), []).append(issue)
        else:
            lines += _row_lines(issue, "    ")
    for key in sorted(by_mute):
        lines.append(f"    {muted_note(by_mute[key][0])}")
        for issue in by_mute[key]:
            lines += _row_lines(issue, "      ")
    return lines


def _row_lines(issue, indent):
    """Lines for one issue: severity, line and message, then any type, then a blank."""
    label = issue.get("severity", SEVERITY_WARNING).upper()
    lines = [f"{indent}{label:<8s} line {issue.get('line', 0):<5d} {issue.get('message', 'No message')}"]
    if issue.get("type"):
        lines.append(f"{indent}{' ' * 20}Type: {issue['type']}")
    lines.append("")
    return lines


def _muted_count(issues):
    """Heading note counting a file's muted issues per severity; empty when none are muted."""
    muted = [issue.get("severity", SEVERITY_WARNING) for issue in issues if issue.get("muted")]
    parts = []
    for sev in (SEVERITY_ERROR, SEVERITY_WARNING):
        count = muted.count(sev)
        if count:
            parts.append(f"{count} muted {sev}{'s' if count != 1 else ''}")
    return f"  ({', '.join(parts)})" if parts else ""


def _describe_filters(hidden_severities, hide_include_warnings, hide_muted=False):
    """Describe the active filters, or return an empty string when none are active."""
    parts = []
    for sev in (SEVERITY_ERROR, SEVERITY_WARNING):
        if sev in hidden_severities:
            parts.append(f"{sev}s hidden")
    if hide_include_warnings:
        parts.append("include warnings hidden")
    if hide_muted:
        parts.append("muted issues hidden")
    return ", ".join(parts)
