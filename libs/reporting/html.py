"""HTML report generator for validation results."""

import os
import html
from datetime import datetime
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote
from ..utils.files import REPORT_NAME
from ..validation.constants import SEVERITY_ERROR, SEVERITY_HINT, SEVERITY_WARNING
from ..validation.suppress import muted_note


CATEGORY_DESCRIPTIONS = {
    "Variables": (
        "<strong>Errors:</strong> Variable referenced but not defined, or defined but never used. "
        "Both block Kodi repo submission."
    ),
    "Includes": (
        "<strong>Errors:</strong> Include referenced but not defined, or defined but never used. "
        "Both block Kodi repo submission."
    ),
    "Maps": (
        "<strong>Errors:</strong> $MAP[] naming a map that is not defined, a map or entry Kodi "
        "silently skips, a broken or circular <code>ref</code>, or a map nothing uses. "
        "Skin maps need Kodi 22 (Piers)."
    ),
    "Labels": (
        "<strong>Errors:</strong> Label id with no string in the language files. Kodi shows empty text. "
        "<strong>Warnings:</strong> Hardcoded text, a possible add-on id, or an InfoLabel missing its "
        "$INFO[] wrapper. Kodi shows these, but they cannot be translated."
    ),
    "Fonts": (
        "<strong>Errors:</strong> Missing font file, undefined font, missing required tag, or no fontset "
        "with unicode. "
        "<strong>Warnings:</strong> Filename case mismatches, unused fonts, fonts missing from some "
        "fontsets, duplicate names in a fontset, a fontset without font13, and non-TTF files."
    ),
    "IDs": (
        "<strong>Errors:</strong> Window or control id that is not defined. "
        "<strong>Warnings:</strong> A Kodi window referenced by number, which works, where its name is "
        "preferred."
    ),
    "Images": (
        "<strong>Errors:</strong> Image file not found, so Kodi shows nothing; a special://skin/media/ "
        "path, which a repo install cannot find; or a case mismatch on a path Textures.xbt never "
        "covers, which fails on Linux. "
        "<strong>Warnings:</strong> Case mismatch, or the file exists at a different path. Packed "
        "textures (Textures.xbt) still load with a case mismatch; loose files fail on Linux."
    ),
    "XML Validation": (
        "<strong>Errors:</strong> Invalid value (color, number or fixed choice), unknown control type, "
        "empty or unbalanced condition, or an empty action that needs <code>noop</code>. "
        "<strong>Warnings:</strong> Tags or attributes Kodi does not read in that place, and tags "
        "repeated where Kodi reads only one. Kodi ignores these."
    ),
    "Kodi Repo": (
        "<strong>Warnings</strong> for what the Kodi repo's add-on checker rejects: addon.xml schema, "
        "artwork, language files and file types. A skin that never goes to the Kodi repo can ignore them."
    ),
    "File Integrity": (
        "<strong>Errors:</strong> BOM, Windows or Mac line endings, 16-bit PNGs TexturePacker cannot "
        "pack, and file names that differ only by case. "
        "<strong>Warnings</strong> marked Kodi repo apply only to skins submitted there."
    ),
}


def _rule_pill(issue) -> str:
    """Pill text for the issue's rule: the problem part of its id, in capitals."""
    return (issue.get("rule") or "").partition(".")[2].replace("-", " ").upper()


def generate_html_report(all_issues, skin_name, skin_path, server_port, output_path=None,
                         progress_callback=None, hide_include_warnings=True):
    """Generate the HTML report of the issues by check name; returns the path it wrote."""
    if output_path is None:
        output_path = os.path.join(skin_path, REPORT_NAME)

    if progress_callback:
        progress_callback("Calculating statistics...")

    normal_issues = {category: issues for category, issues in all_issues.items() if issues}
    total_normal_issues = sum(len(issues) for issues in normal_issues.values())

    normal_categories = {name: len(issues) for name, issues in normal_issues.items() if issues}

    if progress_callback:
        progress_callback(f"Grouping {total_normal_issues} issues...")

    issues_by_file = defaultdict(list)
    for category, issues in normal_issues.items():
        for issue in issues:
            file_path = issue.get("file", "Unknown")
            issues_by_file[file_path].append({**issue, "category": category})

    if progress_callback:
        progress_callback(f"Generating HTML report ({len(normal_categories)} categories, {len(issues_by_file)} files)...")

    html_content = _generate_html_template(
        skin_name, skin_path,
        normal_categories, normal_issues, issues_by_file, server_port, progress_callback,
        hide_include_warnings
    )

    if progress_callback:
        progress_callback("Writing report to disk...")

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html_content)

    if progress_callback:
        progress_callback("Report generation complete!")

    return output_path


def _generate_html_template(skin_name, skin_path,
                            categories, all_issues, issues_by_file, server_port, progress_callback=None,
                            hide_include_warnings=True):
    """Generate the complete HTML report page, its category and file sections included."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    inc_hidden_js = "true" if hide_include_warnings else "false"
    inc_btn_active = "" if hide_include_warnings else " active"
    total_errors, total_warnings, total_hints, total_muted = _severity_totals(all_issues)
    hidden_js = '["hint"]' if total_hints else ""
    hint_button = ""
    if total_hints:
        hint_button = ('<button class="sev-toggle" data-severity="hint" '
                       'onclick="toggleSeverity(this.dataset.severity, this)" '
                       f'title="Findings that break nothing in Kodi but may be a mistake">&#x2139; Hints ({total_hints})'
                       '</button>')
    hint_stat = (f"""
                <div class="stat-box stat-box-hint">
                    <div class="stat-number stat-number-hint">{total_hints}</div>
                    <div class="stat-label">Hints</div>
                </div>""" if total_hints else "")
    hint_header = "\n                        <th>Hints</th>" if total_hints else ""

    muted_button = ""
    if total_muted:
        muted_button = ('<button class="sev-toggle active" data-filter="muted" '
                        'onclick="toggleMuted(this)" '
                        'title="Findings a kdk-ignore comment mutes">Muted</button>')
    muted_stat = (f"""
                <div class="stat-box stat-box-muted">
                    <div class="stat-number stat-number-muted">{total_muted}</div>
                    <div class="stat-label">Muted</div>
                </div>""" if total_muted else "")
    muted_header = "\n                        <th>Muted</th>" if total_muted else ""

    category_sections = _category_sections(all_issues, server_port, progress_callback, len(categories))
    file_sections = _file_sections(issues_by_file, server_port, progress_callback)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Validation Report - {html.escape(skin_name)}</title>
    <style>
        {_get_css_styles()}
    </style>
    <script>
        fetch('http://localhost:{server_port}/ping')
            .then(response => {{
                if (response.ok) {{
                    document.getElementById('server-status').innerHTML =
                        '<span style="color: #4CAF50;">● Connected</span> - Click any file link to open in Sublime Text';
                }}
            }})
            .catch(() => {{
                document.getElementById('server-status').innerHTML =
                    '<span style="color: #ff9800;">⚠ Server not running</span> - Start Sublime Text to enable direct file opening';
            }});

        function showNotification(fileName, lineNumber) {{
            const existing = document.getElementById('file-notification');
            if (existing) {{
                existing.remove();
            }}

            const platform = navigator.platform.toLowerCase();
            let hintMessage = 'Switch to Sublime Text to view the file';

            if (platform.includes('win')) {{
                hintMessage = 'Check your taskbar for the flashing Sublime Text icon';
            }} else if (platform.includes('mac')) {{
                hintMessage = 'Sublime Text should now be in focus';
            }} else if (platform.includes('linux')) {{
                hintMessage = 'Sublime Text window has been activated';
            }}

            const notification = document.createElement('div');
            notification.id = 'file-notification';
            notification.innerHTML = `
                <div style="display: flex; align-items: center; gap: 12px;">
                    <div style="font-size: 28px;">📂</div>
                    <div style="flex: 1;">
                        <div style="font-weight: bold; margin-bottom: 4px;">File Opened in Sublime Text</div>
                        <div style="font-size: 0.9em; opacity: 0.9;">
                            ${{fileName}}:${{lineNumber}}
                        </div>
                        <div style="font-size: 0.85em; opacity: 0.7; margin-top: 4px;">
                            ${{hintMessage}}
                        </div>
                    </div>
                    <button onclick="this.parentElement.parentElement.remove()"
                            style="background: none; border: none; color: white; font-size: 20px; cursor: pointer; opacity: 0.7; padding: 0 8px;">
                        ✕
                    </button>
                </div>
            `;

            notification.style.cssText = `
                position: fixed;
                bottom: 40px;
                right: 40px;
                background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                color: white;
                padding: 20px 24px;
                border-radius: 12px;
                box-shadow: 0 8px 32px rgba(102, 126, 234, 0.4);
                z-index: 10000;
                min-width: 400px;
                max-width: 500px;
                animation: slideInUp 0.3s ease-out;
                margin: 0;
            `;

            document.body.appendChild(notification);

            setTimeout(() => {{
                if (notification.parentElement) {{
                    notification.style.animation = 'slideOutDown 0.3s ease-in';
                    setTimeout(() => notification.remove(), 300);
                }}
            }}, 5000);
        }}

        document.addEventListener('DOMContentLoaded', function() {{
            const fileLinks = document.querySelectorAll('a.file-link');
            fileLinks.forEach(link => {{
                link.addEventListener('click', function(e) {{
                    const fileName = this.textContent.trim();
                    const href = this.getAttribute('href');
                    const lineMatch = href.match(/line=(\\d+)/);
                    const lineNumber = lineMatch ? lineMatch[1] : '?';

                    showNotification(fileName, lineNumber);
                }});
            }});
        }});

        const hiddenSeverities = new Set({hidden_js});
        let includeWarningsHidden = {inc_hidden_js};
        let mutedHidden = false;

        function toggleSeverity(severity, btn) {{
            if (hiddenSeverities.has(severity)) {{
                hiddenSeverities.delete(severity);
                btn.classList.add('active');
            }} else {{
                hiddenSeverities.add(severity);
                btn.classList.remove('active');
            }}
            applyFilters();
        }}

        function toggleIncludeWarnings(btn) {{
            includeWarningsHidden = !includeWarningsHidden;
            btn.classList.toggle('active', !includeWarningsHidden);
            applyFilters();
        }}

        function toggleMuted(btn) {{
            mutedHidden = !mutedHidden;
            btn.classList.toggle('active', !mutedHidden);
            applyFilters();
        }}

        function elementHidden(el) {{
            if (mutedHidden && el.classList.contains('muted')) return true;
            for (const severity of hiddenSeverities) {{
                if (el.classList.contains('severity-' + severity)) return true;
            }}
            if (includeWarningsHidden && el.classList.contains('from-include')) return true;
            return false;
        }}

        function updateExportLink() {{
            const link = document.getElementById('export-link');
            if (!link) return;
            const params = new URLSearchParams();
            if (hiddenSeverities.size) params.set('hidesev', Array.from(hiddenSeverities).join(','));
            if (includeWarningsHidden) params.set('hideinc', '1');
            if (mutedHidden) params.set('hidemuted', '1');
            const qs = params.toString();
            link.href = 'http://localhost:{server_port}/export' + (qs ? '?' + qs : '');
        }}

        function applyFilters() {{
            document.querySelectorAll('.severity-error, .severity-warning, .severity-hint').forEach(el => {{
                el.style.display = elementHidden(el) ? 'none' : '';
            }});

            let totalErrors = 0;
            let totalWarnings = 0;
            let totalHints = 0;
            let totalMuted = 0;
            const isMuted = tr => tr.classList.contains('muted');
            const counted = (rows, cls) =>
                rows.filter(tr => !isMuted(tr) && tr.classList.contains(cls)).length;

            document.querySelectorAll('.category-section').forEach(section => {{
                const rows = Array.from(section.querySelectorAll('tbody tr'))
                    .filter(tr => tr.style.display !== 'none');
                const badge = section.querySelector('h3 .badge');
                if (badge) badge.textContent = rows.length;
                section.style.display = rows.length === 0 ? 'none' : '';
                totalErrors += counted(rows, 'severity-error');
                totalWarnings += counted(rows, 'severity-warning');
                totalHints += counted(rows, 'severity-hint');
                totalMuted += rows.filter(isMuted).length;
            }});

            document.querySelectorAll('.summary-table tbody tr').forEach(row => {{
                const link = row.querySelector('a[href^="#cat-"]');
                if (!link) return;
                const catId = link.getAttribute('href').substring(1);
                const section = document.getElementById(catId);
                if (!section) return;
                const visibleRows = Array.from(section.querySelectorAll('tbody tr'))
                    .filter(tr => tr.style.display !== 'none');
                const errCount = counted(visibleRows, 'severity-error');
                const warnCount = counted(visibleRows, 'severity-warning');
                const hintCount = counted(visibleRows, 'severity-hint');
                const mutedCount = visibleRows.filter(isMuted).length;
                const errBadge = row.querySelector('.badge-error');
                const warnBadge = row.querySelector('.badge-warning');
                const hintBadge = row.querySelector('.badge-hint');
                const mutedBadge = row.querySelector('.badge-muted');
                if (errBadge) errBadge.textContent = errCount;
                if (warnBadge) warnBadge.textContent = warnCount;
                if (hintBadge) hintBadge.textContent = hintCount;
                if (mutedBadge) mutedBadge.textContent = mutedCount;
                row.style.display = visibleRows.length === 0 ? 'none' : '';
            }});

            document.querySelectorAll('.file-section').forEach(section => {{
                const items = section.querySelectorAll('li');
                const visible = Array.from(items).filter(li => li.style.display !== 'none').length;
                const badge = section.querySelector('h3 .badge');
                if (badge) badge.textContent = visible;
                section.style.display = visible === 0 ? 'none' : '';
            }});

            const errorStat = document.querySelector('.stat-number-error');
            const warningStat = document.querySelector('.stat-number-warning');
            const hintStat = document.querySelector('.stat-number-hint');
            const mutedStat = document.querySelector('.stat-number-muted');
            if (errorStat) errorStat.textContent = totalErrors;
            if (warningStat) warningStat.textContent = totalWarnings;
            if (hintStat) hintStat.textContent = totalHints;
            if (mutedStat) mutedStat.textContent = totalMuted;

            updateExportLink();
        }}

        document.addEventListener('DOMContentLoaded', applyFilters);
    </script>
    <style>
        @keyframes slideInUp {{
            from {{
                transform: translateY(100px);
                opacity: 0;
            }}
            to {{
                transform: translateY(0);
                opacity: 1;
            }}
        }}

        @keyframes slideOutDown {{
            from {{
                transform: translateY(0);
                opacity: 1;
            }}
            to {{
                transform: translateY(100px);
                opacity: 0;
            }}
        }}

        #file-notification button:hover {{
            opacity: 1 !important;
        }}
    </style>
</head>
<body>
    <div class="container">
        <header>
            <div style="display: flex; justify-content: space-between; align-items: flex-start;">
                <div>
                    <h1>🔍 Kodi Skin Validation Report</h1>
                    <div class="meta">
                        <p><strong>Skin:</strong> {html.escape(skin_name)}</p>
                        <p><strong>Path:</strong> <code>{html.escape(skin_path)}</code></p>
                        <p><strong>Generated:</strong> {timestamp}</p>
                        <p id="server-status" style="margin-top: 10px; padding: 8px; background: rgba(255,255,255,0.1); border-radius: 4px;">
                            <span style="color: #ccc;">● Checking connection...</span>
                        </p>
                    </div>
                </div>
                <div style="margin-top: 10px; display: flex; flex-direction: column; gap: 8px; align-items: flex-end;">
                    <a id="export-link" href="http://localhost:{server_port}/export" class="export-button" download="validation_report.txt">
                        📥 Export to Text
                    </a>
                    <div class="severity-filters">
                        <span style="font-size: 0.85em; color: rgba(255,255,255,0.7); margin-right: 6px;">Filter:</span>
                        <button class="sev-toggle active" data-severity="error" onclick="toggleSeverity('error', this)">&#x2716; Errors</button>
                        <button class="sev-toggle active" data-severity="warning" onclick="toggleSeverity('warning', this)">&#x26A0; Warnings</button>
                        {hint_button}
                        <button class="sev-toggle{inc_btn_active}" data-filter="include" onclick="toggleIncludeWarnings(this)" title="Warnings sourced from &lt;include&gt; content (mostly educational)">&#x26A0; Include warnings</button>
                        {muted_button}
                    </div>
                </div>
            </div>
        </header>

        <section class="summary">
            <h2>Summary</h2>
            <div class="stats">
                <div class="stat-box stat-box-error">
                    <div class="stat-number stat-number-error">{total_errors}</div>
                    <div class="stat-label">Errors</div>
                </div>
                <div class="stat-box stat-box-warning">
                    <div class="stat-number stat-number-warning">{total_warnings}</div>
                    <div class="stat-label">Warnings</div>
                </div>{hint_stat}{muted_stat}
                <div class="stat-box">
                    <div class="stat-number">{len(categories)}</div>
                    <div class="stat-label">Categories</div>
                </div>
                <div class="stat-box">
                    <div class="stat-number">{len(issues_by_file)}</div>
                    <div class="stat-label">Files Affected</div>
                </div>
            </div>


            {_generate_severity_legend(bool(total_muted), bool(total_hints))}

            <h3>Issues by Category</h3>
            <table class="summary-table">
                <thead>
                    <tr>
                        <th>Category</th>
                        <th>Errors</th>
                        <th>Warnings</th>{hint_header}{muted_header}
                        <th>Link</th>
                    </tr>
                </thead>
                <tbody>
                    {_generate_category_summary_rows(all_issues, bool(total_muted), bool(total_hints))}
                </tbody>
            </table>
        </section>

        <nav class="toc">
            <h2>Table of Contents</h2>
            <ul>
                <li><a href="#by-category">Issues by Category</a></li>
                <li><a href="#by-file">Issues by File</a></li>
            </ul>
        </nav>

        <section id="by-category">
            <h2>Issues by Category</h2>
            {''.join(category_sections)}
        </section>

        <section id="by-file">
            <h2>Issues by File</h2>
            {''.join(file_sections)}
        </section>

        <footer>
            <p>Generated by KodiDevKit</p>
        </footer>
    </div>
</body>
</html>"""


def _severity_totals(all_issues):
    """Error, warning and hint counts of the unmuted issues, then the muted count."""
    flat = [issue for issues in all_issues.values() for issue in issues]
    counted = Counter(issue.get("severity", SEVERITY_WARNING) for issue in flat if not issue.get("muted"))
    muted = len(flat) - sum(counted.values())
    return counted[SEVERITY_ERROR], counted[SEVERITY_WARNING], counted[SEVERITY_HINT], muted


def _category_sections(all_issues, server_port, progress_callback, total):
    """Sections of the non-empty categories, largest first, with progress every second one."""
    ordered = sorted([(cat, issues) for cat, issues in all_issues.items() if issues],
                     key=lambda x: -len(x[1]))
    sections = []
    for count, (category, issues) in enumerate(ordered, 1):
        if progress_callback and count % 2 == 0:
            progress_callback(f"Building category sections... ({count}/{total})")
        sections.append(_generate_category_section(category, issues, server_port))
    return sections


def _file_sections(issues_by_file, server_port, progress_callback):
    """Sections of the files by path, with progress at the start, every third one and the last."""
    total = len(issues_by_file)
    if progress_callback:
        progress_callback(f"Building file sections... (0/{total})")
    sections = []
    for count, file_path in enumerate(sorted(issues_by_file.keys()), 1):
        if progress_callback and (count % 3 == 0 or count == total):
            progress_callback(f"Building file sections... ({count}/{total})")
        sections.append(_generate_file_section(file_path, issues_by_file[file_path], server_port))
    return sections


def _generate_severity_legend(with_muted=False, with_hints=False):
    """Generate a severity level legend box, with hint and muted rows when asked."""
    hint_row = ""
    if with_hints:
        hint_row = """
                <div class="legend-row">
                    <span class="legend-indicator legend-hint"></span>
                    <div class="legend-content">
                        <strong>Hint</strong> - Breaks nothing in Kodi, but may be a mistake.
                        <div class="legend-note">Hidden until the Hints button is turned on.
                        Hints are not counted as errors or warnings.</div>
                    </div>
                </div>"""
    muted_row = ""
    if with_muted:
        muted_row = """
                <div class="legend-row">
                    <span class="legend-indicator legend-muted"></span>
                    <div class="legend-content">
                        <strong>Muted</strong> - The skin marks it as intended.
                        <div class="legend-note">A kdk-ignore comment in the skin covers it.
                        The row gives the comment's line and its reason.
                        Muted rows are not counted as errors or warnings.</div>
                    </div>
                </div>"""
    return """
            <div class="severity-legend">
                <div class="legend-row">
                    <span class="legend-indicator legend-error"></span>
                    <div class="legend-content">
                        <strong>Error</strong> - Must fix.
                        <div class="legend-note">Will cause visible problems in Kodi (blank images, empty labels, broken controls) or will be rejected during repo PR review. Unused variables and includes are errors because the repo review process requires clean definitions with no dead code.</div>
                    </div>
                </div>
                <div class="legend-row">
                    <span class="legend-indicator legend-warning"></span>
                    <div class="legend-content">
                        <strong>Warning</strong> - Skin still works.
                        <div class="legend-note">Kodi silently ignores unknown XML tags and skips unrecognized attributes. Textures.xbt resolves filenames case-insensitively, but skins without packed textures use direct filesystem paths and case mismatches will fail on Linux.</div>
                    </div>
                </div>""" + hint_row + muted_row + """
            </div>"""


def _generate_category_summary_rows(all_issues, with_muted=False, with_hints=False):
    """Generate the category summary rows: errors, warnings, then hints and muted when asked."""
    rows = []
    for category, issues in sorted(all_issues.items(), key=lambda x: -len(x[1])):
        category_id = category.lower().replace(" ", "-")
        counted = [i for i in issues if not i.get("muted")]
        error_count = sum(1 for i in counted if i.get("severity") == SEVERITY_ERROR)
        warning_count = sum(1 for i in counted if i.get("severity") == SEVERITY_WARNING)
        muted_count = len(issues) - len(counted)
        hint_cell = ""
        if with_hints:
            hint_count = sum(1 for i in counted if i.get("severity") == SEVERITY_HINT)
            hint_cell = f'<td><span class="badge badge-hint">{hint_count}</span></td>'
        muted_cell = ""
        if with_muted:
            muted_cell = f'<td><span class="badge badge-muted">{muted_count}</span></td>'
        rows.append(f"""
                    <tr>
                        <td><strong>{html.escape(category)}</strong></td>
                        <td><span class="badge badge-error">{error_count}</span></td>
                        <td><span class="badge badge-warning">{warning_count}</span></td>
                        {hint_cell}{muted_cell}
                        <td><a href="#cat-{category_id}">View →</a></td>
                    </tr>""")
    return ''.join(rows)


def _generate_category_section(category, issues, server_port):
    """Generate HTML section for a category, its issues as table rows."""
    category_id = category.lower().replace(" ", "-")
    issue_rows = [_category_row(issue, server_port) for issue in issues]

    desc = CATEGORY_DESCRIPTIONS.get(category, "")
    desc_html = f'\n            <p class="category-desc">{desc}</p>' if desc else ""

    return f"""
        <div class="category-section" id="cat-{category_id}">
            <h3>{html.escape(category)} <span class="badge">{len(issues)}</span></h3>{desc_html}
            <table class="issue-table">
                <thead>
                    <tr>
                        <th>Severity</th>
                        <th>File</th>
                        <th>Line</th>
                        <th>Message</th>
                        <th>Type</th>
                    </tr>
                </thead>
                <tbody>
                    {''.join(issue_rows)}
                </tbody>
            </table>
        </div>"""


def _category_row(issue, server_port):
    """Table row of one issue in a category section."""
    file_path = issue.get("file", "Unknown")
    line = issue.get("line", 0)
    message = issue.get("message", "No message")
    issue_type = issue.get("type", "")
    severity = issue.get("severity", "warning")

    has_valid_file = file_path and file_path != "Unknown" and os.path.isabs(file_path)

    if has_valid_file:
        localhost_url = _open_url(server_port, file_path, line)
        file_display = f'<a href="{localhost_url}" class="file-link" target="_blank" title="Open in Sublime Text at line {line}: {html.escape(file_path)}">{html.escape(os.path.basename(file_path))}</a>{_alt_file_link(file_path)}'
    else:
        file_display = html.escape(file_path) if file_path else "N/A"

    source_html = _include_source_link(issue, server_port) if has_valid_file else ""

    sev_class = f"severity-{severity}"
    inc_class = " from-include" if issue.get("include_name") and severity != SEVERITY_ERROR else ""
    subtype = _rule_pill(issue)
    subtype_html = f'<span class="subtype-tag">{html.escape(subtype)}</span>' if subtype else ""
    muted_class, muted_tag, note_html = _muted_parts(issue)
    subtype_html += muted_tag
    type_html = f"<code>{html.escape(issue_type)}</code>" if issue_type else ""
    return f"""
                    <tr class="{sev_class}{inc_class}{muted_class}">
                        <td><span class="sev-badge {sev_class}">{html.escape(severity)}</span>{subtype_html}</td>
                        <td>{file_display}</td>
                        <td class="line-number">{line if line else "N/A"}</td>
                        <td>{html.escape(message)}{source_html}{note_html}</td>
                        <td>{type_html}</td>
                    </tr>"""


def _alt_file_link(file_path):
    """`[file]` link opening the file outside Sublime Text; empty when it has no file URI."""
    try:
        file_url = Path(file_path).as_uri()
    except (ValueError, OSError):
        return ""
    return (f'<small style="margin-left: 8px;"><a href="{file_url}" class="alt-link" '
            f'title="Open file: {html.escape(file_path)}">[file]</a></small>')


def _muted_parts(issue):
    """Row class, tag and note marking an issue a `kdk-ignore` comment mutes; empty otherwise."""
    if not issue.get("muted"):
        return "", "", ""
    return (" muted", '<span class="subtype-tag muted-tag">muted</span>',
            f'<div class="muted-note">{html.escape(muted_note(issue))}</div>')


def _open_url(server_port, file_path, line):
    """Report-server link that opens the file at the line in Sublime Text."""
    return f"http://localhost:{server_port}/open?file={quote(file_path)}&line={line}"


def _include_source_link(issue, server_port):
    """Link to the include line a per-call issue came from, or to the first call of a merged one."""
    if issue.get("include_file") and issue.get("include_line"):
        target, line, arrow = issue["include_file"], issue["include_line"], "\u2192"
    elif issue.get("call_file") and issue.get("call_line"):
        target, line, arrow = issue["call_file"], issue["call_line"], "\u2190 first call"
    else:
        return ""
    basename = os.path.basename(target)
    return (f' <a href="{_open_url(server_port, target, line)}" class="file-link inc-source"'
            f' target="_blank" title="Open {basename} at line {line}">'
            f'{arrow} {html.escape(basename)}:{line}</a>')


def _generate_file_section(file_path, issues, server_port):
    """Generate HTML section for a file, its issues grouped by category."""
    has_valid_file = file_path and file_path != "Unknown" and os.path.isabs(file_path)
    file_name = os.path.basename(file_path) if has_valid_file else (file_path or "Unknown")

    by_category = defaultdict(list)
    for issue in issues:
        by_category[issue["category"]].append(issue)

    category_groups = []
    for category in sorted(by_category.keys()):
        cat_issues = by_category[category]
        issue_items = [_file_row(issue, file_path, server_port) for issue in cat_issues]
        category_groups.append(f"""
                <div class="file-category">
                    <h5>{html.escape(category)} ({len(cat_issues)})</h5>
                    <ul class="issue-list">
                        {''.join(issue_items)}
                    </ul>
                </div>""")

    first_line = issues[0].get("line", 1) if issues else 1
    header_localhost_url = _open_url(server_port, file_path, first_line)

    file_link_html = _alt_file_link(file_path) if has_valid_file else ""
    count = f"{len(issues)} issue" + ("" if len(issues) == 1 else "s")

    return f"""
        <div class="file-section">
            <h4>
                <a href="{header_localhost_url}" class="file-link" target="_blank" title="Open in Sublime Text at line {first_line}">{html.escape(file_name)}</a>
                {file_link_html}
                <span class="badge">{count}</span>
            </h4>
            <div class="file-path"><code>{html.escape(file_path)}</code></div>
            {''.join(category_groups)}
        </div>"""


def _file_row(issue, file_path, server_port):
    """List item of one issue in a file section, linking to its line in that file."""
    line = issue.get("line", 0)
    message = issue.get("message", "No message")
    severity = issue.get("severity", "warning")
    localhost_url = _open_url(server_port, file_path, line)
    source_html = _include_source_link(issue, server_port)

    sev_class = f"severity-{severity}"
    inc_class = " from-include" if issue.get("include_name") and severity != SEVERITY_ERROR else ""
    subtype = _rule_pill(issue)
    subtype_html = f' <span class="subtype-tag">{html.escape(subtype)}</span>' if subtype else ""
    muted_class, muted_tag, note_html = _muted_parts(issue)
    subtype_html += muted_tag
    return f"""
                        <li class="{sev_class}{inc_class}{muted_class}">
                            <span class="sev-badge {sev_class}">{html.escape(severity)}</span>{subtype_html}
                            <a href="{localhost_url}" class="file-link" target="_blank" title="Open in Sublime Text at line {line}">
                                <span class="line-number">Line {line}:</span>
                            </a>
                            {html.escape(message)}{source_html}{note_html}
                        </li>"""


def _get_css_styles():
    """Get the CSS the report page inlines in its style tag."""
    return """
        * {
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }

        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, Cantarell, sans-serif;
            line-height: 1.6;
            color: #333;
            background: #f5f5f5;
        }

        .container {
            max-width: 1400px;
            margin: 0 auto;
            padding: 20px;
            background: white;
            box-shadow: 0 2px 4px rgba(0,0,0,0.1);
        }

        header {
            background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
            color: white;
            padding: 30px;
            border-radius: 8px;
            margin-bottom: 30px;
        }

        header h1 {
            font-size: 2.5em;
            margin-bottom: 15px;
        }

        .meta {
            opacity: 0.95;
        }

        .meta p {
            margin: 5px 0;
        }

        .meta code {
            background: rgba(255,255,255,0.2);
            padding: 2px 6px;
            border-radius: 3px;
        }

        .export-button {
            display: inline-block;
            background: rgba(255,255,255,0.2);
            color: white;
            padding: 12px 24px;
            border-radius: 6px;
            text-decoration: none;
            font-weight: 600;
            font-size: 0.95em;
            border: 2px solid rgba(255,255,255,0.3);
            transition: all 0.3s ease;
        }

        .export-button:hover {
            background: rgba(255,255,255,0.3);
            border-color: rgba(255,255,255,0.5);
            transform: translateY(-2px);
            box-shadow: 0 4px 8px rgba(0,0,0,0.2);
        }

        .summary {
            margin-bottom: 40px;
        }

        .summary h2 {
            color: #667eea;
            margin-bottom: 20px;
            padding-bottom: 10px;
            border-bottom: 2px solid #667eea;
        }

        .stats {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 20px;
            margin: 20px 0;
        }

        .stat-box {
            background: #f8f9fa;
            padding: 20px;
            border-radius: 8px;
            text-align: center;
            border-left: 4px solid #667eea;
        }

        .stat-number {
            font-size: 3em;
            font-weight: bold;
            color: #667eea;
        }

        .stat-label {
            color: #666;
            margin-top: 5px;
            text-transform: uppercase;
            font-size: 0.9em;
            letter-spacing: 1px;
        }

        .summary-table, .issue-table {
            width: 100%;
            border-collapse: collapse;
            margin: 20px 0;
            background: white;
            box-shadow: 0 1px 3px rgba(0,0,0,0.1);
        }

        .summary-table th, .issue-table th {
            background: #667eea;
            color: white;
            padding: 12px;
            text-align: left;
            font-weight: 600;
        }

        .summary-table td, .issue-table td {
            padding: 12px;
            border-bottom: 1px solid #e0e0e0;
        }

        .summary-table tr:hover, .issue-table tr:hover {
            background: #f8f9fa;
        }

        .badge {
            background: #667eea;
            color: white;
            padding: 4px 12px;
            border-radius: 12px;
            font-size: 0.9em;
            font-weight: bold;
        }

        .toc {
            background: #f8f9fa;
            padding: 20px;
            border-radius: 8px;
            margin-bottom: 30px;
        }

        .toc h2 {
            margin-bottom: 15px;
            color: #667eea;
        }

        .toc ul {
            list-style: none;
        }

        .toc li {
            margin: 8px 0;
        }

        .toc a {
            color: #667eea;
            text-decoration: none;
            font-weight: 500;
        }

        .toc a:hover {
            text-decoration: underline;
        }

        section {
            margin-bottom: 40px;
        }

        section h2 {
            color: #667eea;
            margin-bottom: 20px;
            padding-bottom: 10px;
            border-bottom: 2px solid #667eea;
        }

        .category-section {
            margin-bottom: 30px;
            background: white;
            border-radius: 8px;
            overflow: hidden;
            box-shadow: 0 1px 3px rgba(0,0,0,0.1);
        }

        .category-section h3 {
            background: #f8f9fa;
            padding: 15px 20px;
            color: #333;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        .file-section {
            margin-bottom: 25px;
            background: white;
            border-radius: 8px;
            padding: 20px;
            box-shadow: 0 1px 3px rgba(0,0,0,0.1);
        }

        .file-section h4 {
            color: #333;
            margin-bottom: 10px;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }

        .file-path {
            color: #666;
            margin-bottom: 15px;
            font-size: 0.9em;
        }

        .file-category {
            margin: 15px 0;
            padding-left: 15px;
            border-left: 3px solid #667eea;
        }

        .file-category h5 {
            color: #667eea;
            margin-bottom: 10px;
        }

        .issue-list {
            list-style: none;
            padding-left: 0;
        }

        .issue-list li {
            padding: 8px 0;
            border-bottom: 1px solid #f0f0f0;
        }

        .issue-list li:last-child {
            border-bottom: none;
        }

        .line-number {
            color: #999;
            font-family: 'Courier New', monospace;
            font-size: 0.9em;
            font-weight: bold;
        }

        .issue-list li a .line-number {
            color: #667eea;
            text-decoration: none;
        }

        .issue-list li a:hover .line-number {
            text-decoration: underline;
        }

        .file-link {
            color: #667eea;
            text-decoration: none;
            font-weight: 500;
        }

        .file-link:hover {
            text-decoration: underline;
        }

        .alt-link {
            color: #999;
            font-size: 0.85em;
            text-decoration: none;
        }

        .alt-link:hover {
            color: #667eea;
            text-decoration: underline;
        }

        code {
            background: #f4f4f4;
            padding: 2px 6px;
            border-radius: 3px;
            font-family: 'Courier New', monospace;
            font-size: 0.9em;
        }

        footer {
            text-align: center;
            padding: 20px;
            color: #999;
            border-top: 1px solid #e0e0e0;
            margin-top: 40px;
        }

        footer a {
            color: #667eea;
            text-decoration: none;
        }

        footer a:hover {
            text-decoration: underline;
        }

        .sev-badge {
            display: inline-block;
            padding: 2px 8px;
            border-radius: 4px;
            font-size: 0.75em;
            font-weight: bold;
            text-transform: uppercase;
            letter-spacing: 0.5px;
        }

        .subtype-tag {
            display: inline-block;
            margin-top: 3px;
            padding: 1px 6px;
            border-radius: 3px;
            font-size: 0.65em;
            font-weight: 600;
            text-transform: uppercase;
            letter-spacing: 0.3px;
            background: #e8eaf6;
            color: #3949ab;
            white-space: nowrap;
        }

        /* In table cells, stack badge + subtype vertically */
        td .subtype-tag {
            display: block;
            margin-top: 3px;
            width: fit-content;
        }

        .sev-badge.severity-error {
            background: #ffebee;
            color: #c62828;
        }

        .sev-badge.severity-warning {
            background: #fff3e0;
            color: #e65100;
        }

        tr.severity-error {
            border-left: 3px solid #c62828;
        }

        tr.severity-warning {
            border-left: 3px solid #e65100;
        }

        .sev-badge.severity-hint {
            background: #e3f2fd;
            color: #1565c0;
        }

        tr.severity-hint {
            border-left: 3px solid #1565c0;
        }

        .severity-filters {
            display: flex;
            align-items: center;
            gap: 4px;
        }

        .sev-toggle {
            padding: 5px 14px;
            border: 2px solid rgba(255,255,255,0.3);
            border-radius: 4px;
            background: rgba(255,255,255,0.08);
            color: rgba(255,255,255,0.4);
            cursor: pointer;
            font-size: 0.8em;
            font-weight: bold;
            transition: all 0.15s;
            text-decoration: line-through;
        }

        .sev-toggle.active {
            background: rgba(255,255,255,0.25);
            color: white;
            border-color: rgba(255,255,255,0.7);
            text-decoration: none;
        }

        .sev-toggle:hover {
            background: rgba(255,255,255,0.3);
        }

        .inc-source {
            font-size: 0.85em;
            opacity: 0.85;
            margin-left: 4px;
            color: #667eea;
        }

        .stat-box-error {
            border-left-color: #c62828;
        }

        .stat-box-warning {
            border-left-color: #e65100;
        }

        .stat-number-error {
            color: #c62828;
        }

        .stat-number-warning {
            color: #e65100;
        }

        .badge-error {
            background: #c62828;
        }

        .badge-warning {
            background: #e65100;
        }

        .stat-box-hint { border-left-color: #1565c0; }
        .stat-number-hint { color: #1565c0; }
        .badge-hint { background-color: #1565c0; }
        .legend-hint { background-color: #1565c0; }

        .stat-box-muted { border-left-color: #757575; }
        .stat-number-muted { color: #757575; }
        .badge-muted { background-color: #757575; }
        tr.muted, li.muted { opacity: 0.7; }
        .muted-tag { background-color: #eeeeee; color: #616161; }
        .muted-note { margin-top: 3px; font-size: 0.85em; font-style: italic; color: #616161; }

        .severity-legend {
            background: #f8f9fa;
            border: 1px solid #e0e0e0;
            border-radius: 8px;
            padding: 16px 20px;
            margin: 20px 0;
        }

        .legend-row {
            display: flex;
            align-items: flex-start;
            gap: 10px;
            padding: 8px 0;
            font-size: 0.92em;
            color: #444;
        }

        .legend-row + .legend-row {
            border-top: 1px solid #e8e8e8;
        }

        .legend-content {
            flex: 1;
        }

        .legend-note {
            margin-top: 6px;
            padding: 8px 12px;
            background: #eef0f5;
            border-radius: 4px;
            font-size: 0.88em;
            color: #555;
            line-height: 1.5;
        }

        .legend-indicator {
            display: inline-block;
            width: 12px;
            height: 12px;
            border-radius: 2px;
            flex-shrink: 0;
            margin-top: 4px;
        }

        .legend-error {
            background: #c62828;
        }

        .legend-warning {
            background: #e65100;
        }

        .legend-muted { background-color: #757575; }

        .category-desc {
            padding: 8px 20px 12px;
            font-size: 0.88em;
            color: #666;
            line-height: 1.5;
        }

        @media (max-width: 768px) {
            .container {
                padding: 10px;
            }

            header h1 {
                font-size: 1.8em;
            }

            .stats {
                grid-template-columns: 1fr;
            }

            .summary-table, .issue-table {
                font-size: 0.9em;
            }
        }
    """
