"""The Settings page: `/labs/settings/<scope type>/<key>/`.

One section per namespace. Each shows what is in effect here and where each value
came from ("labs default", "organisation Dimagi", "this program"); its members can
change this scope's own layer, see its history and undo any change. Someone who
cannot use the scope gets a 404 -- the same as any labs page for a scope they are
not in.
"""

from __future__ import annotations

import json
import logging
import re

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404, HttpResponseBadRequest, HttpResponseRedirect
from django.utils.decorators import method_decorator
from django.views.generic import TemplateView

from connect_labs.labs.access.scopes import Caller
from connect_labs.labs.chrome import NOT_USED, page_chrome
from connect_labs.scope_config import service
from connect_labs.scope_config.merge import diff_patch
from connect_labs.scope_config.namespaces import all_namespaces
from connect_labs.scope_config.scopes import Scope

logger = logging.getLogger(__name__)

SOURCE_LABELS = {"default": "labs default"}


def _number(post, key: str, default=None) -> int:
    """A whole number from the form, or ValueError naming the field (the caller answers 400)."""
    raw = post.get(key)
    if raw in (None, "") and default is not None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a whole number") from None


def _caller(request) -> Caller:
    return Caller(user=request.user, request=request)


def _scope(kwargs) -> Scope:
    try:
        return Scope.of(kwargs["scope_type"], kwargs["scope_key"])
    except ValueError as exc:
        raise Http404(str(exc)) from None


def _rows(value, provenance, own_label) -> list[dict]:
    rows = []
    for path in sorted(provenance):
        cursor = value
        for part in path.split("."):
            cursor = cursor.get(part) if isinstance(cursor, dict) else None
        source = provenance[path]
        rows.append(
            {
                "path": path,
                "value": json.dumps(cursor),
                "source": (
                    "this " + own_label.split(" ", 1)[0] if source == own_label else SOURCE_LABELS.get(source, source)
                ),
            }
        )
    return rows


def _supply_tabs(got) -> list[dict]:
    """Supply's tabs as a reader sees them: built-in ones in order, then added ones."""
    from connect_labs.supply_chain.config import HOME, slug_of
    from connect_labs.supply_chain.navigation import SUPPLY_TABS

    tabs = got["value"].get("tabs") or {}
    own = (got["data"].get("tabs") or {}) if got["settable_here"] else {}

    own_label = got["scope"]["label"]

    def setter(key):
        sources = {v for p, v in got["provenance"].items() if p.startswith(f"tabs.{key}.") or p == f"tabs.{key}"}
        # This scope's own layer reads "this program", as the rows elsewhere on the page do.
        named = {"this " + own_label.split(" ", 1)[0] if s == own_label else s for s in sources}
        return ", ".join(sorted(named)) or "labs default"

    out = []
    for name, label in SUPPLY_TABS:
        tab = tabs.get(name) or {}
        out.append(
            {
                "key": name,
                "label": tab.get("label") or label,
                "builtin_label": label,
                "shown": not tab.get("hidden"),
                "can_hide": name != HOME,
                "fill": tab.get("fill"),
                "slug": slug_of(name, tab) if tab.get("fill") else "",
                "set_by": setter(name),
                "own": name in own,
            }
        )
    for key, tab in tabs.items():
        if key in dict(SUPPLY_TABS):
            continue
        out.append(
            {
                "key": key,
                "label": tab.get("label") or key,
                "builtin_label": "",
                "shown": not tab.get("hidden"),
                "can_hide": True,
                "fill": tab.get("fill"),
                "slug": slug_of(key, tab),
                "set_by": setter(key),
                "own": key in own,
            }
        )
    return out


def _supply_landing(got, scope, tabs: list[dict]) -> str:
    """The sentence under Supply's tabs saying which one /supply/ opens on, and why."""
    from connect_labs.supply_chain.landing import FIELD_LANDING, holds_stock_in_the_field

    labels = {tab["key"]: tab["label"] for tab in tabs}
    from connect_labs.supply_chain.navigation import canonical_tab

    landing = canonical_tab(got["value"].get("landing"), None)
    if landing:
        source = got["provenance"].get("landing", "")
        source = "this " + source.split(" ", 1)[0] if source == got["scope"]["label"] else source
        return f"Supply opens on {labels.get(landing, landing)} (set by {source}, as `landing`)."
    field = labels.get(FIELD_LANDING, "Workers")
    if scope.type == "program":
        try:
            in_field = holds_stock_in_the_field(int(scope.key))
        except (TypeError, ValueError):
            in_field = False
        if in_field:
            return f"Supply opens on {field}, because this program's workers hold stock. Set `landing` to change it."
        return "Supply opens on Overview: no worker in this program holds stock. Set `landing` to change it."
    return (
        f"Each program opens on {field} if its workers hold stock, otherwise on Overview. "
        "Set `landing` to choose one tab for them all."
    )


def _home_picker(request, scope, got) -> dict:
    """The `labs` section's home picker: this scope's pages (workflow/page_manager.py), and which is home here."""
    from connect_labs.workflow.page_manager import list_pages
    from connect_labs.workflow.page_views import pages_url

    try:
        pages = list_pages(request, scope)["pages"]
    except Exception:  # noqa: BLE001 -- Connect unreachable: the JSON below still sets a home
        logger.warning("Settings: could not list %s's pages", scope, exc_info=True)
        pages = None
    fill = (got["data"].get("home") or {}).get("fill") or {}
    current = ""
    for page in pages or []:
        if fill and int(fill.get("workflow") or 0) == page["id"] and page["is_home"]:
            current = f"{page['owner'].token}:{page['id']}"
    choices = [
        {"value": f"{p['owner'].token}:{p['id']}", "label": f"{p['name']} · {p['owner'].label}"} for p in pages or []
    ]
    if fill and not current:
        # Set to a page not in this list (kept elsewhere, or unreadable here): keep it choosable.
        current = "keep"
        choices.insert(0, {"value": "keep", "label": f"Page {fill.get('workflow')} (as set)"})
    inherited = not fill and bool((got["value"].get("home") or {}).get("fill"))
    return {
        "choices": choices,
        "current": current,
        "inherited": inherited,
        "inherited_from": got["provenance"].get("home.fill.workflow", ""),
        "unavailable": pages is None,
        "pages_url": pages_url(scope),
    }


def _set_home(request, scope, choice: str, version: int) -> None:
    """Settings' home picker: "<owner type>:<owner key>:<page id>", "" for none, "keep" for unchanged."""
    from connect_labs.workflow import page_manager

    if choice == "keep":
        return
    if not choice:
        page_manager.set_home(request, scope, None, None, version=version)
        return
    token, _, page_id = choice.rpartition(":")
    owner = page_manager.owner_from_token(request, scope, token, service.tree_for(_caller(request)))
    if owner is None or not page_id.isdigit():
        raise service.Invalid("choose one of this scope's pages")
    label = next((p["name"] for p in page_manager.list_pages(request, scope)["pages"] if p["id"] == int(page_id)), "")
    page_manager.set_home(request, scope, owner, int(page_id), label=label, version=version)


#: The JSON Schema types a settings form can show as one field each.
_FIELD_TYPES = ("string", "integer", "number", "boolean")


def _fields(namespace, got) -> list[dict] | None:
    """A namespace whose settings are all plain values (text, a number, yes/no) as form
    fields, from its schema: label (``title``), help (``description``), this scope's own
    value and what is in effect. None when any setting is nested (those edit as JSON)."""
    props = (namespace.schema or {}).get("properties") or {}
    if not props or any((spec or {}).get("type") not in _FIELD_TYPES for spec in props.values()):
        return None
    own, value = got["data"] or {}, got["value"] or {}
    fields = []
    for key, spec in props.items():
        fields.append(
            {
                "key": key,
                "label": spec.get("title") or key.replace("_", " ").capitalize(),
                "help": spec.get("description") or "",
                "type": spec["type"],
                "own": own.get(key),
                "effective": value.get(key),
                "max_length": spec.get("maxLength"),
                # A string with a fixed set of values is a choice (a select; empty = inherit).
                "choices": list(spec["enum"]) if spec.get("enum") else None,
            }
        )
    return fields


def _fields_patch(namespace, post) -> dict:
    """The merge patch a fields form posts: each field's value, an emptied one removed.
    Raises service.Invalid naming a number field that is not a number."""
    patch = {}
    for key, spec in ((namespace.schema or {}).get("properties") or {}).items():
        raw = post.get(f"field_{key}")
        kind = spec.get("type")
        if kind == "boolean":
            patch[key] = True if raw == "on" else None
            continue
        text = (raw or "").strip()
        if not text:
            patch[key] = None
        elif kind in ("integer", "number"):
            try:
                patch[key] = int(text) if kind == "integer" else float(text)
            except ValueError:
                raise service.Invalid(f"{spec.get('title') or key}: {text!r} is not a number") from None
        else:
            # Say what the setting takes in words (the schema's own "x-hint"), not a pattern.
            if spec.get("pattern") and not re.fullmatch(spec["pattern"], text):
                hint = spec.get("x-hint") or "it is not in the form this setting takes"
                raise service.Invalid(f"{spec.get('title') or key}: {text!r} is not valid: {hint}")
            patch[key] = text
    return patch


# Settings are for the scope named in the URL, not the labs context (labs/chrome.py).
CONTEXT_NOT_USED = method_decorator(page_chrome(labs_context=NOT_USED), name="dispatch")


@CONTEXT_NOT_USED
class SettingsView(LoginRequiredMixin, TemplateView):
    template_name = "scope_config/settings.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        scope = _scope(self.kwargs)
        caller = _caller(self.request)
        if service.refusal(caller, scope):
            raise Http404("not a scope you can use")
        sections = []
        # Reading and changing differ for a labs-only organisation (service.write_refusal).
        write_note = service.write_refusal(caller, scope, service.tree_for(caller))
        for namespace in all_namespaces():
            if namespace.layers == {"user"} and scope.type != "user":
                continue  # a person's own preferences are not a scope's setup
            got = service.get(namespace.key, scope, caller)
            own_label = got["scope"]["label"]
            supply_tabs = _supply_tabs(got) if namespace.key == "supply" else None
            sections.append(
                {
                    "namespace": namespace,
                    "got": got,
                    "can_write": got["settable_here"] and not write_note,
                    "write_note": (write_note or "")[:1].upper() + (write_note or "")[1:],
                    "rows": _rows(got["value"], got["provenance"], own_label),
                    "own_json": json.dumps(got["data"], indent=2, sort_keys=True),
                    "fields": _fields(namespace, got),
                    "history": service.history(namespace.key, scope, caller, limit=20) if got["settable_here"] else [],
                    "supply_tabs": supply_tabs,
                    "supply_landing": _supply_landing(got, scope, supply_tabs) if supply_tabs else "",
                    "home_picker": (
                        _home_picker(self.request, scope, got)
                        if namespace.key == "labs" and got["settable_here"] and not write_note
                        else None
                    ),
                }
            )
        context.update(scope=scope, scope_label=sections[0]["got"]["scope"]["label"] if sections else str(scope))
        context["sections"] = sections
        context["scope_noun"] = {"organization": "organisation", "program": "program"}.get(scope.type, scope.type)
        return context

    def post(self, request, *args, **kwargs):
        scope = _scope(self.kwargs)
        caller = _caller(request)
        if service.refusal(caller, scope):
            raise Http404("not a scope you can use")
        namespace = request.POST.get("namespace", "")
        action = request.POST.get("action", "")
        try:
            version = _number(request.POST, "version", default=0)
            if action == "undo":
                _number(request.POST, "change_id")
        except ValueError as exc:
            return HttpResponseBadRequest(str(exc))
        try:
            if action == "save":
                current = service.get(namespace, scope, caller)
                try:
                    new = json.loads(request.POST.get("data") or "{}")
                except json.JSONDecodeError as exc:
                    raise service.Invalid(f"that is not valid JSON: {exc.msg} (line {exc.lineno})") from None
                if not isinstance(new, dict):
                    raise service.Invalid("a settings layer is a JSON object")
                service.update(
                    namespace,
                    scope,
                    diff_patch(current["data"], new),
                    caller,
                    expected_version=version,
                    via="settings",
                )
                messages.success(request, "Saved.")
            elif action == "save_fields":
                from connect_labs.scope_config.namespaces import get_namespace

                service.update(
                    namespace,
                    scope,
                    _fields_patch(get_namespace(namespace), request.POST),
                    caller,
                    expected_version=version,
                    via="settings",
                )
                messages.success(request, "Saved.")
            elif action == "undo":
                service.undo(
                    namespace, scope, caller, change_id=_number(request.POST, "change_id"), via="settings:undo"
                )
                messages.success(request, "Undone.")
            elif action == "set_home":
                _set_home(request, scope, request.POST.get("home", ""), version)
                messages.success(request, "Saved.")
            elif action in ("hide_tab", "show_tab"):
                key = request.POST.get("tab", "")
                current = (service.get(namespace, scope, caller)["data"].get("tabs") or {}).get(key) or {}
                if action == "hide_tab":
                    patch = {key: {"hidden": True}}
                else:
                    rest = {k: v for k, v in current.items() if k != "hidden"}
                    patch = {key: {"hidden": None} if rest else None}
                service.update(
                    namespace,
                    scope,
                    {"tabs": patch},
                    caller,
                    expected_version=version,
                    via="settings",
                )
                messages.success(request, "Shown." if action == "show_tab" else "Hidden.")
            else:
                raise service.Invalid(f"unknown action {action!r}")
        except KeyError as exc:
            messages.error(request, str(exc).strip("'\""))
        except service.ConfigError as exc:
            messages.error(request, str(exc))
        return HttpResponseRedirect(request.path + (f"#{namespace}" if namespace else ""))
