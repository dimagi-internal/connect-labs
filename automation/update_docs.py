#!/usr/bin/env python3
"""
Per-merge documentation updater.

Triggered by .github/workflows/docs-update.yml on every push to main.
Reads PR metadata from environment/files, determines which feature areas
changed, and uses Claude to update both the GitHub Pages markdown and
the Confluence summary page for each affected area.

Requires env vars:
    CONFLUENCE_API_TOKEN
    CONFLUENCE_EMAIL
    PR_DATA_FILE      (path to JSON file with PR data)
    CHANGED_FILES_FILE (path to newline-separated changed files list)
    DIFF_FILE         (path to truncated PR diff)
"""

import html
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from confluence_client import ConfluenceClient  # isort: skip  # noqa: E402
from labs_ai import Unfinished, ask  # isort: skip  # noqa: E402

# Maps source path prefixes to feature documentation names
PREFIX_TO_FEATURE = {
    "connect_labs/audit/": "Audit & QA Review",
    "connect_labs/workflow/": "Workflow Engine",
    "connect_labs/tasks/": "Task Management",
    "connect_labs/solicitations/": "Solicitations",
    # Simple Microplan (its page is also the in-app help popup on the editor)
    "connect_labs/microplans/simple_": "Simple Microplan",
    "connect_labs/static/microplans/simple_microplan": "Simple Microplan",
    "connect_labs/templates/microplans/simple_": "Simple Microplan",
    "connect_labs/ai/": "AI Features",
    "connect_labs/mcp/": "Connect MCP",
    "docs/MCP_SETUP.md": "Connect MCP",
    "docs/WORKFLOW_EDITOR_QUICKSTART.md": "Connect MCP",
    # Synthetic Data has a help page but no Confluence summary (like Simple
    # Microplan): absent from FEATURE_PAGE_IDS, which main() tolerates.
    "connect_labs/labs/synthetic/": "Synthetic Data",
    # The Data page and data spaces: a help page, no Confluence summary either.
    "connect_labs/labsdata/": "Data Spaces",
    "connect_labs/static/labsdata/": "Data Spaces",
    "connect_labs/templates/labsdata/": "Data Spaces",
    # docs/SAFE_MODE.md is deliberately NOT mapped: Safe Mode is an engineering-only
    # tool and no longer appears on the help site, so a change to it must not trigger
    # a rewrite of a user-facing page.
}

# Confluence page IDs for each feature summary page (created by bootstrap)
FEATURE_PAGE_IDS = {
    "Audit & QA Review": "3927900187",
    "Workflow Engine": "3927801864",
    "Task Management": "3928293395",
    "Solicitations": "3927179271",
    "AI Features": "3928817690",
    # The Confluence page keeps its own title (update_page passes the live one through);
    # this key is only how the updater names the feature area.
    "Connect MCP": "3927801885",
}

# Maps feature names to their GitHub Pages markdown file paths in user_docs/
FEATURE_TO_DOC_FILE = {
    "Audit & QA Review": "user_docs/audit.md",
    "Workflow Engine": "user_docs/workflow-engine.md",
    "Task Management": "user_docs/task-management.md",
    "Solicitations": "user_docs/solicitations.md",
    "Simple Microplan": "user_docs/simple-microplan.md",
    "AI Features": "user_docs/ai-features.md",
    "Connect MCP": "user_docs/connect-mcp.md",
    "Synthetic Data": "user_docs/synthetic-data.md",
    "Data Spaces": "user_docs/data-spaces.md",
}

# Developer documentation: technical pages for engineers on OTHER systems (claims, HTTP,
# code). Written by hand in the same PR as the interface it describes. This updater writes
# plain English for programme staff and must never rewrite one -- it would strip exactly
# what an integrator needs. Refused in update_markdown_file and never mapped above.
DEVELOPER_DOCS_DIR = "user_docs/developers/"


def is_developer_doc(path) -> bool:
    return Path(path).as_posix().startswith(DEVELOPER_DOCS_DIR)


# The help site is served by Labs itself (connect_labs/labs/help_site.py), not GitHub Pages.
GITHUB_PAGES_BASE = "https://labs.connect.dimagi.com/labs/docs/help"

CONFLUENCE_SUMMARY_SYSTEM_PROMPT = """\
You write concise Confluence summary pages for Connect Labs features.
Audience: non-developer program staff who use the app daily for field program management.

Rules:
- Plain English only — no code, no GitHub references, no technical jargon
- 2–3 sentence overview paragraph describing what the feature does and who it is for
- 4–5 bullet points highlighting the key tasks or capabilities users get from this feature
- Return valid JSON with exactly two keys: "paragraph" (string) and "bullets" (array of strings)
- No preamble, no trailing explanation — return only the JSON object
"""

DOC_SYSTEM_PROMPT = """\
You maintain user help documentation for Connect Labs at labs.connect.dimagi.com.
Audience: non-developer program staff who use the app daily for field program management.

You are given a whole page and a change to the app. You answer with edits to single sections of that
page. A section is a heading and everything under it, up to the next heading of any level.

Rules:
- Plain English only — no code, no GitHub references, no technical jargon
- Edit only the section(s) the change affects; every other section is kept as it is
- Prefer editing the most logical existing section to adding a new one
- Describe how the app works now; do not add notes about what used to be wrong
- Keep all existing Mermaid diagrams, tables, admonitions, and formatting of a section you edit
- Write valid MkDocs-flavored Markdown (admonitions use !!! syntax)

Return only a JSON object, with no code fence around it and no other text:
{"edits": [
  {"heading": "<an existing heading line>", "text": "<that heading line, then the section's complete new text>"},
  {"after": "<an existing heading line>", "text": "<a new heading line, then the new section's text>"}
]}
Copy an existing heading line exactly, with its # signs. Return {"edits": []} when the page needs no change.
"""

UI_CHANGE_KEYWORDS = {
    "screen",
    "page",
    "button",
    "display",
    "view",
    "shows",
    "added a",
    "now shows",
    "interface",
    "tab",
    "modal",
    "panel",
    "column",
    "table",
    "dashboard",
    "icon",
    "label",
    "menu",
    "form",
    "filter",
    "toggle",
}


def extract_product_description(pr_body: str) -> str:
    """Extract the ## Product Description section from a PR body."""
    match = re.search(
        r"##\s*Product Description\s*\n(.*?)(?=\n##|\Z)",
        pr_body,
        re.DOTALL | re.IGNORECASE,
    )
    if not match:
        return ""
    text = match.group(1).strip()
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL).strip()
    return text


def affected_features(changed_files: list[str]) -> set[str]:
    """Return set of feature names touched by this PR."""
    features = set()
    for path in changed_files:
        for prefix, feature in PREFIX_TO_FEATURE.items():
            if path.startswith(prefix) or path == prefix:
                features.add(feature)
    return features


def has_user_visible_changes(
    pr_title: str,
    product_description: str,
    diff_excerpt: str,
) -> bool:
    """Ask Claude if this PR has user-visible changes."""
    answer = ask(
        f"PR title: {pr_title}\n\n"
        f"Product description: {product_description or '(empty)'}\n\n"
        f"Diff excerpt:\n{diff_excerpt[:3000]}\n\n"
        "Does this change anything a non-developer user of the web app would notice?",
        "Classify whether a code change has user-visible effects on a web app. Reply only with YES or NO.",
    )
    return answer.upper().startswith("Y")


def has_ui_changes(product_description: str) -> bool:
    """Heuristic: does this PR likely include screenshot-worthy UI changes?"""
    desc_lower = product_description.lower()
    return any(kw in desc_lower for kw in UI_CHANGE_KEYWORDS)


class Refused(ValueError):
    """An edit that would damage the page. The page is left as it was."""


#: A section Claude rewrote may not come back shorter than this share of what it was.
KEPT_SHARE = 0.6
HEADING = re.compile(r"#{1,6} \S")
#: What closes a section: blank lines, and the `---` rule before the next one.
RULE = re.compile(r"(?:\s*\n---)*\s*\Z")


def _fenced_lines(text: str):
    """Each line, and whether it is in a code block."""
    fenced = False
    for line in text.split("\n"):
        fence = line.lstrip().startswith(("```", "~~~"))
        yield line, fenced or fence
        fenced ^= fence


def split_sections(text: str) -> list[str]:
    """The page as its sections, each a heading line and what follows it. Joined with newlines, they are the page."""
    sections = [[]]
    for line, fenced in _fenced_lines(text):
        if not fenced and HEADING.match(line):
            sections.append([])
        sections[-1].append(line)
    return ["\n".join(lines) for lines in sections if lines]


def heading_of(section: str) -> str:
    return section.split("\n", 1)[0].rstrip()


def unfinished(text: str) -> str:
    """Why this Markdown looks cut off, or "" when it does not."""
    text = RULE.sub("", text)
    last = text.rsplit("\n", 1)[-1].strip()
    if text.count("```") % 2:
        return "it ends inside a code block"
    if not last or HEADING.match(last):
        return "it ends with a heading and no text"
    if last.startswith("```"):
        return ""  # a code block, closed
    if last.count("**") % 2 or last.count("`") % 2:
        return f"it ends inside a marked word: …{last[-60:]}"
    if last.startswith(("- ", "* ", "|")) or re.match(r"\d+\. ", last):
        return ""  # an item of a list or a table needs no full stop
    if not re.search(r"""[.!?:)>`…]["'”’*_)]*$""", last):
        return f"it ends mid-sentence: …{last[-60:]}"
    return ""


def apply_edits(page: str, edits: list) -> str:
    """The page with the edited sections, or `Refused`. Every section not named stays as it is, to the letter."""
    sections = split_sections(page)
    for edit in edits:
        if not isinstance(edit, dict) or not isinstance(edit.get("text"), str):
            raise Refused(f"not an edit: {str(edit)[:80]}")
        named, text = edit.get("heading") or edit.get("after"), edit["text"].strip()
        at = [i for i, section in enumerate(sections) if heading_of(section) == str(named).strip()]
        if len(at) != 1:
            raise Refused(f"{named!r} names {len(at)} sections")
        if why := unfinished(text):
            raise Refused(f"the text for {named!r} looks cut off: {why}")
        old = sections[at[0]]
        rule = RULE.search(old).group()
        old = old.removesuffix(rule)
        if edit.get("heading"):
            if heading_of(text) != heading_of(old):
                raise Refused(f"the text for {named!r} starts with {heading_of(text)[:80]!r}")
            if len(text) < KEPT_SHARE * len(old):
                raise Refused(f"{named!r} would shrink from {len(old):,} to {len(text):,} characters")
            sections[at[0]] = text + rule
        else:
            if not HEADING.match(text):
                raise Refused(f"the new section after {named!r} has no heading")
            sections[at[0]] = f"{old}\n\n{text}{rule}"
        sections = split_sections("\n".join(sections))
        headings = [heading_of(section) for section in sections]
        if twice := {h for h in map(heading_of, split_sections(text)) if headings.count(h) > 1}:
            raise Refused(f"the page would have {', '.join(sorted(twice))} twice")
    return "\n".join(sections)


def update_markdown_file(
    feature: str,
    pr_title: str,
    product_description: str,
) -> bool:
    """Update the help page. Returns True if it was changed. Raises, and leaves it alone, on an answer that was cut
    off or an edit that would damage it."""
    doc_path = Path(FEATURE_TO_DOC_FILE[feature])
    if is_developer_doc(doc_path):
        print(f"  [skip] {doc_path} is developer documentation, maintained by hand")
        return False
    if not doc_path.exists():
        print(f"  [warn] {doc_path} not found — skipping markdown update")
        return False

    current_content = doc_path.read_text(encoding="utf-8")

    answer = ask(
        f"## Current documentation for '{feature}'\n\n"
        f"{current_content}\n\n"
        "---\n\n"
        "## New change to incorporate\n\n"
        f"PR title: {pr_title}\n\n"
        f"What changed (plain English):\n{product_description}\n\n"
        "Return the edits to the documentation that reflect this change, as the JSON object described.",
        DOC_SYSTEM_PROMPT,
        whole=True,
    )
    try:
        edits = json.loads(re.sub(r"\A```\w*\n|\n```\Z", "", answer))["edits"]
    except (ValueError, KeyError, TypeError) as exc:
        raise Refused(f"the answer is not the JSON asked for ({type(exc).__name__})") from exc
    if not isinstance(edits, list):
        raise Refused("the answer's edits are not a list")

    new_content = apply_edits(current_content, edits)
    if new_content == current_content:
        return False
    if not doc_path.resolve().is_relative_to(Path("user_docs").resolve()):
        raise ValueError(f"Refusing to write outside user_docs/: {doc_path}")
    doc_path.write_text(new_content, encoding="utf-8")
    return True


def _generate_confluence_body(
    feature: str,
    doc_content: str,
    github_url: str,
    recent_change: str = "",
) -> str:
    """Generate Confluence storage HTML (paragraph + bullets + link) for a feature summary."""
    user_content = f"Feature: {feature}\n\nDocumentation:\n{doc_content[:6000]}"
    if recent_change:
        user_content += f"\n\nRecent change to incorporate: {recent_change}"
    user_content += '\n\nReturn a JSON object with "paragraph" and "bullets" keys.'

    raw = ask(user_content, CONFLUENCE_SUMMARY_SYSTEM_PROMPT, whole=True)

    try:
        # Strip markdown code fences if present
        if raw.startswith("```"):
            raw = re.sub(r"^```[a-z]*\n?", "", raw)
            raw = re.sub(r"\n?```$", "", raw.rstrip())
        data = json.loads(raw)
        paragraph = str(data.get("paragraph", "")).strip()
        bullets = [str(b).strip() for b in data.get("bullets", []) if str(b).strip()]
    except (json.JSONDecodeError, AttributeError):
        print(f"  [warn] Failed to parse JSON for '{feature}' — using raw text as paragraph")
        paragraph = raw
        bullets = []

    parts = []
    if paragraph:
        parts.append(f"<p>{html.escape(paragraph)}</p>")
    if bullets:
        items = "".join(f"<li>{html.escape(b)}</li>" for b in bullets)
        parts.append(f"<ul>{items}</ul>")
    parts.append(
        f'<p><a href="{github_url}">📖 Read the full guide with diagrams and step-by-step instructions →</a></p>'
    )
    parts.append("<p><em>Last updated automatically.</em></p>")
    return "".join(parts)


def update_confluence_summary(
    confluence: ConfluenceClient,
    feature: str,
    product_description: str,
) -> None:
    """Update the Confluence summary page for this feature."""
    page_id = FEATURE_PAGE_IDS[feature]
    doc_path = Path(FEATURE_TO_DOC_FILE[feature])
    doc_slug = doc_path.stem
    github_url = f"{GITHUB_PAGES_BASE}/{doc_slug}/"

    doc_content = doc_path.read_text(encoding="utf-8") if doc_path.exists() else ""
    body = _generate_confluence_body(feature, doc_content, github_url, recent_change=product_description)
    page = confluence.get_page(page_id)
    confluence.update_page(
        page_id=page_id,
        title=page["title"],
        body_storage=body,
        version_number=page["version_number"],
    )


def post_screenshot_comment(pr_number: str, features: list[str]) -> None:
    """Post a single GitHub PR comment listing all features that need screenshot updates."""
    gh_token = os.environ.get("GH_TOKEN", "")
    repo = os.environ.get("GH_REPO", "")
    if not gh_token or not repo or not pr_number or not features:
        return
    import urllib.request

    feature_list = "\n".join(f"- `{f}`" for f in sorted(features))
    body = (
        "📷 **Screenshot update needed**: The following doc pages may need updated "
        "screenshots to reflect UI changes in this PR. See `user_docs/assets/screenshots/`.\n\n"
        f"{feature_list}"
    )
    data = json.dumps({"body": body}).encode()
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/issues/{pr_number}/comments",
        data=data,
        headers={
            "Authorization": f"Bearer {gh_token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=10)
    except Exception as e:
        print(f"  [warn] Could not post GitHub comment: {e}")


def main() -> None:
    # Load inputs
    pr_data_file = os.environ.get("PR_DATA_FILE", "/tmp/pr_data.json")
    changed_files_file = os.environ.get("CHANGED_FILES_FILE", "/tmp/changed_files.txt")
    diff_file = os.environ.get("DIFF_FILE", "/tmp/pr_diff.txt")

    try:
        with open(pr_data_file) as f:
            pr_data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        print(f"Could not read PR data: {e}")
        sys.exit(0)  # Don't fail the workflow for missing PR data

    pr_number = str(pr_data.get("number", ""))
    pr_title = pr_data.get("title", "")
    pr_body = pr_data.get("body") or ""

    product_description = extract_product_description(pr_body)
    if not product_description:
        print("No Product Description found — skipping doc update.")
        return

    changed_files = []
    try:
        changed_files = Path(changed_files_file).read_text().splitlines()
    except FileNotFoundError:
        pass

    diff_excerpt = ""
    try:
        diff_excerpt = Path(diff_file).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        pass

    features = affected_features(changed_files)
    if not features:
        print("No known feature areas affected — skipping doc update.")
        return

    print(f"PR #{pr_number}: {pr_title}")
    print(f"Affected features: {', '.join(sorted(features))}")

    confluence = ConfluenceClient()

    # Validate that all expected Confluence pages are accessible
    missing_pages = []
    for feature in features:
        page_id = FEATURE_PAGE_IDS.get(feature)
        if page_id:
            try:
                confluence.get_page(page_id)
            except Exception:
                missing_pages.append(f"{feature} (id={page_id})")
    if missing_pages:
        print(f"  [error] Confluence pages not accessible: {', '.join(missing_pages)}")
        print("  Cannot update documentation — fix page IDs in FEATURE_PAGE_IDS.")
        sys.exit(1)

    # Single classification call — is this PR user-visible at all?
    if not has_user_visible_changes(pr_title, product_description, diff_excerpt):
        print("Classified as non-user-visible — skipping doc update.")
        return

    print("User-visible changes detected. Updating documentation...")
    ui_flag = has_ui_changes(product_description)
    screenshot_features = []
    refused = []

    for feature in sorted(features):
        print(f"\n  Updating: {feature}")
        try:
            changed = update_markdown_file(feature, pr_title, product_description)
        except (Refused, Unfinished) as exc:
            print(f"::error::{feature} was not updated: {exc}")
            refused.append(feature)
            continue
        if changed:
            print(f"    ✓ Markdown updated: {FEATURE_TO_DOC_FILE[feature]}")
        else:
            print("    — No markdown change needed")

        # Not every help page has a Confluence summary (Simple Microplan has none yet).
        if FEATURE_PAGE_IDS.get(feature) and feature not in [f.split(" (")[0] for f in missing_pages]:
            update_confluence_summary(confluence, feature, product_description)
            print(f"    ✓ Confluence summary updated (page {FEATURE_PAGE_IDS[feature]})")

        if ui_flag:
            screenshot_features.append(feature)

    if screenshot_features and pr_number:
        post_screenshot_comment(pr_number, screenshot_features)
        print(f"\n  ✓ Screenshot reminder posted on PR #{pr_number} for: {', '.join(screenshot_features)}")

    if refused:
        sys.exit(1)  # the job goes red; the pages that were updated are still committed
    print("\nDone.")


if __name__ == "__main__":
    main()
