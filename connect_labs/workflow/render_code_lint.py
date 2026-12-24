"""Write-time check that a workflow's render_code only uses CSS classes that
actually exist in the deployed stylesheet bundles.

**Why.** A workflow's `render_code` lives in the LabsRecord store, not on disk,
so Tailwind's source detection never scans it (see
`connect_labs/labs/tailwind_safelist.py` for the full mechanism). Anything an
author writes that labs' own sources happen not to contain is purged out of the
bundle, and the failure is silent: an invisible chart bar, a zero-height
wrapper, text that inherits near-black. dimagi-internal/connect-labs#1294.

`tailwind/safelist-generated.txt` gives the colour palette and spacing scale a
guaranteed floor. This module covers what a safelist structurally cannot: an
arbitrary-value utility (a bracketed literal), a variant nobody enumerated, a
typo. It answers the question by **reading the built stylesheets**, so it is
not a prediction of what Tailwind will do and it cannot go stale as labs'
own UI changes — the authority is the artifact that is actually served.

**Why this warns rather than rejects.** The extractor is a regex over JSX, so
it cannot be certain every token it pulls out is a CSS class the browser will
apply. `connect_labs/mcp/tools/workflows.py::_validate_render_code` already
carries the repo's lesson here: its policy checks were removed because they
blocked valid modern JS. A false *reject* stops all authoring on that
workflow; a false *warning* costs one line of output. So the finding is
returned alongside a successful write, where the author (human or agent) sees
it at exactly the moment they would otherwise ship an invisible panel.

**Fail-open by design.** The stylesheet bundles are a build artifact
(`npm run build` -> `connect_labs/static/bundles/css/`). They are present in
the deployed image (`Dockerfile`) but NOT in the test/CI environment, which
runs no npm step. When they are missing this returns "no opinion" rather than
warning about everything.
"""

import logging
import re
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

BUNDLE_CSS_RELDIR = Path("connect_labs") / "static" / "bundles" / "css"

# The stylesheets the runner page actually links (`connect_labs/templates/
# base.html`). Deliberately NOT a `*.css` glob of the bundle directory: a build
# can drop a sheet in there that the page never loads (one defining `.btn`,
# `.card`, `.field`, say). Globbing would let a render_code using `btn` read as "available"
# while rendering completely unstyled, which is a MISSED warning of exactly the
# class this module exists to catch.
RUNNER_STYLESHEETS = ("vendors.css", "tailwind.css")

# Cap what we hand back: a render file that fails wholesale (e.g. bundles built
# from a different branch) should not return a thousand-item list.
MAX_REPORTED = 25

# Class attributes in JSX/HTML. Handles class="..." / className="..." /
# className={"..."} / className={`...`} / clsx("...", cond && "...").
_CLASS_ATTR_RE = re.compile(r"""class(?:Name)?\s*=\s*(?P<body>"[^"]*"|'[^']*'|\{(?:[^{}]|\{[^{}]*\})*\})""")

# String literals inside a className={...} expression.
_STRING_LITERAL_RE = re.compile(r"""(?:"([^"]*)"|'([^']*)'|`([^`]*)`)""")

# A `${...}` interpolation inside a template literal: its contents are code,
# not classes. It is replaced with a sentinel rather than split on, because the
# fragments on either side are partial tokens (`text-${c}-500` must not yield
# a candidate named `text-`) and the sentinel makes any token containing it
# fail _UTILITY_TOKEN_RE.
_INTERPOLATION_RE = re.compile(r"\$\{[^}]*\}")
_INTERPOLATION_SENTINEL = "\x00"

# A token we are willing to have an opinion about. Deliberately conservative:
# must start with a lowercase letter, may carry `variant:` prefixes, may carry
# an arbitrary `[...]` value or a `/opacity` suffix. Anything with an unexpected
# character (a leftover interpolation fragment, a URL, a template placeholder)
# is skipped rather than guessed at.
_UTILITY_TOKEN_RE = re.compile(r"^(?:[a-z][a-z0-9._-]*:)*-?[a-z][a-zA-Z0-9._-]*(?:\[[^\]\s]+\])?(?:/[0-9.]+)?$")

# Single-word utilities with no `-`, `:` or `/` to identify them by. Any OTHER
# hyphen-free token is ignored, because the dominant idiom in this repo's render
# code puts non-class string literals inside a className expression:
#
#     className={'px-2 py-1 ' + (session.status === 'completed' ? ... : ...)}
#
# `completed` is a comparison operand, not a class. Measured over the 34 render
# templates in connect_labs/workflow/templates/, that shape yields 15 distinct
# bogus candidates at 19 sites (`completed`, `pass`, `red`, `error`, `match`,
# `date_range`, ...), plus `t("Total visits")` -> `visits` and
# `styles["card-body"]` -> `card-body`. Warning about ~0.6 non-classes per
# template would make this noise an author learns to skip, which costs exactly
# the signal labs#1294 needs. Every one of those 19 is hyphen-free, and every
# utility the issue measured as purged is not.
_HYPHEN_FREE_UTILITIES = frozenset("""
    block inline flex grid contents hidden table isolate static fixed absolute relative sticky
    visible invisible collapse truncate italic underline overline uppercase lowercase capitalize
    border rounded shadow blur grayscale invert sepia transform transition resize container
    antialiased outline ring filter snap prose flex-1 grow shrink basis-0
    """.split())


def _is_judgeable(token: str) -> bool:
    """Whether we are confident enough that `token` is meant to be a CSS class.

    Fail-open in both directions: a hyphen-free utility we forgot is silently
    skipped (a missed warning), never wrongly reported.
    """
    if not _UTILITY_TOKEN_RE.match(token):
        return False
    # A token left dangling by string concatenation — `"text-" + colour` yields
    # `text-`, the same partial-token problem the ${...} sentinel solves for
    # template literals.
    if token.endswith(("-", ":")):
        return False
    if "-" in token or ":" in token or "/" in token or "[" in token:
        return True
    return token in _HYPHEN_FREE_UTILITIES


# Class selectors in a compiled stylesheet, including CSS-escaped characters
# (`.bg-emerald-500\/20`, `.min-w-\[52px\]`, `.hover\:bg-blue-500`).
_CSS_CLASS_RE = re.compile(r"\.((?:\\.|[A-Za-z0-9_-])+)")

_UNESCAPE_RE = re.compile(r"\\(.)")

# Single key, published as one tuple so a reader never sees a half-written entry.
_cache: dict[str, tuple] = {}


def _bundle_dir() -> Path:
    return Path(settings.BASE_DIR) / BUNDLE_CSS_RELDIR


def _parse_stylesheet_classes(css: str) -> set[str]:
    return {_UNESCAPE_RE.sub(r"\1", match) for match in _CSS_CLASS_RE.findall(css)}


def available_classes(bundle_dir: Path | None = None) -> frozenset[str] | None:
    """Every class selector defined across the built stylesheet bundles.

    Returns None when the bundles are not on disk (nothing has been built),
    which callers must treat as "no opinion", never as "everything is missing".
    """
    directory = Path(bundle_dir) if bundle_dir is not None else _bundle_dir()
    try:
        sheets = [p for p in (directory / name for name in RUNNER_STYLESHEETS) if p.is_file()]
    except OSError:
        return None
    if not sheets:
        return None

    # Cheap staleness key so a rebuild is picked up without a restart.
    try:
        key = (str(directory), tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in sheets))
    except OSError:
        return None
    # Read once into a local: publishing `key` and `classes` as two writes left
    # a window where another thread saw a matching key with no classes yet
    # (KeyError) or with the previous build's classes. Under gunicorn gthread
    # that is a live race.
    cached = _cache.get("state")
    if cached is not None and cached[0] == key:
        return cached[1]

    classes: set[str] = set()
    for sheet in sheets:
        try:
            classes |= _parse_stylesheet_classes(sheet.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            logger.warning("Could not read stylesheet bundle %s", sheet)
    result = frozenset(classes)
    _cache["state"] = (key, result)
    return result


def extract_class_candidates(source: str) -> set[str]:
    """Pull the CSS class tokens out of a JSX/HTML source string."""
    tokens: set[str] = set()
    for match in _CLASS_ATTR_RE.finditer(source or ""):
        body = match.group("body")
        if body[0] in "\"'":
            literals = [body[1:-1]]
        else:
            literals = [g for groups in _STRING_LITERAL_RE.findall(body) for g in groups if g]
        for literal in literals:
            # A token touching an interpolation is not a class we can judge.
            masked = _INTERPOLATION_RE.sub(_INTERPOLATION_SENTINEL, literal)
            for token in masked.split():
                if _is_judgeable(token):
                    tokens.add(token)
    return tokens


def find_unresolved_classes(source: str, bundle_dir: Path | None = None) -> list[str]:
    """Classes used by `source` that no built stylesheet defines.

    Empty when everything resolves, when nothing recognisable was found, or
    when the stylesheet bundles are unavailable.
    """
    known = available_classes(bundle_dir)
    if known is None:
        return []
    return sorted(token for token in extract_class_candidates(source) if token not in known)


#: The most render code labs keeps for one workflow, page or data-space artifact.
MAX_RENDER_CODE_BYTES = 512 * 1024  # 512 KB


def render_code_problem(source) -> str | None:
    """Why ``source`` cannot be kept as render code, or None. The write-time check every
    render shares (a workflow's, a page's, a data space artifact's, a template publish):
    not empty, not oversized, it PARSES, and it defines ``WorkflowUI``.

    Until this gate, the browser's Babel was the only syntax check, so a save that did not
    parse was accepted and the workflow drew a blank page for every viewer until someone
    noticed. The parse is tree-sitter's JavaScript grammar (JSX included), over the code
    wrapped exactly as ``compileRenderCode`` (components/workflow/renderCode.tsx) wraps it,
    so what the runner accepts -- a top-level ``return`` included -- is what this accepts.
    Every render labs ships parses under it (``test_render_code_gate.py`` pins that), and
    the error names the line and column. It is a gate on what is obviously broken, never a
    policy check: Babel at render time still has the last word."""
    if not isinstance(source, str) or not source.strip():
        return "render_code is empty"
    if len(source.encode("utf-8")) > MAX_RENDER_CODE_BYTES:
        return (
            f"render_code exceeds {MAX_RENDER_CODE_BYTES // 1024} KB. Split it into helper "
            "workflows or move data to pipelines."
        )
    return render_code_parse_problem(source) or screen_block_problem(source)


def screen_block_problem(source: str) -> str | None:
    """Why the block that says what a screen uses of CommCare HQ isn't right (workspace_core/screen.py)."""
    from connect_labs.workspace_core import screen

    try:
        screen.parse(source)
    except screen.BlockError as exc:
        return f"the labs-screen block at the top of render_code isn't right: {exc.message}"
    return None


# How compileRenderCode wraps render code before Babel sees it: the code is a function
# BODY, which must leave `WorkflowUI` in scope. One line of prefix, so a reported line is
# the parser's line minus one.
_WRAP_PREFIX = "(function(React) {\n"
_WRAP_SUFFIX = "\nreturn WorkflowUI;\n})"
_DEFINES = ("function_declaration", "generator_function_declaration", "class_declaration")
_DECLARES = ("lexical_declaration", "variable_declaration")


def _parser():
    import tree_sitter_javascript
    from tree_sitter import Language, Parser

    global _PARSER
    if _PARSER is None:
        _PARSER = Parser(Language(tree_sitter_javascript.language()))
    return _PARSER


_PARSER = None


def _first_error(node):
    if node.type == "ERROR" or node.is_missing:
        return node
    if not node.has_error:
        return None
    for child in node.children:
        found = _first_error(child)
        if found is not None:
            return found
    return node


def _body_statements(root):
    """The top-level statements of the wrapped code: the wrapper function's body."""
    node = root
    for _ in range(4):  # program > expression_statement > parenthesized_expression > function
        if node is None:
            return []
        if node.type in ("function_expression", "function"):
            body = node.child_by_field_name("body")
            return list(body.named_children) if body is not None else []
        node = node.named_children[0] if node.named_children else None
    return []


def _defines_workflow_ui(statements) -> bool:
    for stmt in statements:
        if stmt.type in _DEFINES:
            name = stmt.child_by_field_name("name")
            if name is not None and name.text == b"WorkflowUI":
                return True
        elif stmt.type in _DECLARES:
            for declarator in stmt.named_children:
                if declarator.type != "variable_declarator":
                    continue
                name = declarator.child_by_field_name("name")
                if name is not None and name.type == "identifier" and name.text == b"WorkflowUI":
                    return True
    return False


def render_code_parse_problem(source: str) -> str | None:
    """Why ``source`` does not parse as render code, or does not define WorkflowUI; or None."""
    wrapped = (_WRAP_PREFIX + source + _WRAP_SUFFIX).encode("utf-8")
    tree = _parser().parse(wrapped)
    if tree.root_node.has_error:
        error = _first_error(tree.root_node)
        row, col = error.start_point
        line = max(row, 1)  # row 0 is the wrapper's own line
        if error.is_missing:
            what = f"missing `{error.type}`"
        else:
            snippet = wrapped[error.start_byte : min(error.end_byte, error.start_byte + 40)]
            snippet = " ".join(snippet.decode("utf-8", "replace").split())
            what = f"unexpected `{snippet}`" if snippet else "unexpected end of code"
        if row >= _WRAP_PREFIX.count("\n") + source.count("\n") + 1:
            where = "at the end of the code (something opened is never closed)"
        else:
            where = f"at line {line}, column {col + 1}"
        return f"render_code does not parse {where}: {what}"
    if not _defines_workflow_ui(_body_statements(tree.root_node)):
        return (
            "render_code must define its component at the top level as `function WorkflowUI(props) {...}` "
            "(or `const WorkflowUI = ...`)"
        )
    return None


def render_code_warning(source: str, bundle_dir: Path | None = None) -> dict | None:
    """A write-response warning payload, or None when there is nothing to say."""
    unresolved = find_unresolved_classes(source, bundle_dir=bundle_dir)
    if not unresolved:
        return None
    shown = unresolved[:MAX_REPORTED]
    return {
        "unresolved_classes": shown,
        "unresolved_class_count": len(unresolved),
        "message": (
            f"{len(unresolved)} CSS class(es) used by this render_code are not defined in any "
            "built stylesheet, so the browser will silently ignore them — a missing colour "
            "renders transparent, a missing size collapses the element to nothing, and nothing "
            "errors. render_code is stored in the database, so Tailwind never scans it and only "
            "ships utilities it saw elsewhere. Fix: use a utility from the generated safelist "
            "(the full colour palette and spacing scale are guaranteed), or set the value with an "
            "inline style={{...}}, which cannot be purged. Unresolved: " + ", ".join(shown)
        ),
    }
