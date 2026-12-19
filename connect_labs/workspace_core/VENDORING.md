# The shared workspace core — vendoring it

Labs (`dimagi-internal/connect-labs`) is the **canonical home** of the code its custom-screen
workspace shares with the CommCare HQ fork (`dimagi-internal/commcare-hq-workspace`). A change
is made here first; a consumer **copies** the files at a pinned labs commit. There is no package,
no submodule and no live dependency, and nothing whose only job is keeping the copies in
lockstep: the copy is checked against a manifest, that's all.

## What is in it

| Core path (manifest key)         | Labs file                                          | What it is                                                                                                                                                            |
| -------------------------------- | -------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `py/contract.py`                 | `connect_labs/workspace_core/contract.py`          | XForm → `Contract`: compile a form, check and fill answers, build the submission XML (`compile_xform`, `Contract`, `Session`, `casedb`, `canonical`, `ContractError`) |
| `py/xpath.py`                    | `connect_labs/workspace_core/xpath.py`             | The XPath subset the contract evaluates                                                                                                                               |
| `py/direct.py`                   | `connect_labs/workspace_core/direct.py`            | Direct submission over a `Source` (below): forms, describe, cases, submit, fill                                                                                       |
| `py/bindings.py`                 | `connect_labs/workspace_core/bindings.py`          | A screen's form bindings: `load(definition_path, screen)`, `check(binding, forms)`                                                                                    |
| `py/__init__.py`, `py/tests/*`   | same folder                                        | Package rules; tests over a fake `Source` (fixtures: `connect_web/tests/fixtures/direct`)                                                                             |
| `ts/sandbox/routeEngine.ts`      | `components/workspace_core/sandbox/routeEngine.ts` | The sandbox bridge's request check, with the **allowlist supplied by the host**                                                                                       |
| `ts/sandbox/rewrite.ts`          | `components/workspace_core/sandbox/rewrite.ts`     | The compile-time rewrite render code gets in the frame (`location`, `confirm`)                                                                                        |
| `ts/sandbox/routeEngine.test.js` | same folder                                        | Engine tests over a non-labs policy                                                                                                                                   |

Every Python file is **standard library only** and imports other core modules relatively
(`from . import contract`), so the package can sit at any import path. The TS files import
nothing at all.

## The interface (keep it stable)

### Python: `direct`

A host implements `Source` for one user on one released build:

```python
class Source(Protocol):
    build_key: str                      # identifies the build; caches are keyed by it
    def suite_xml(self) -> bytes: ...
    def xform(self, location: str) -> bytes: ...
    def restore(self) -> Restore: ...   # parse_restore(bytes) builds one
    def submit(self, xml: bytes) -> Submitted: ...   # Submitted(accepted, message, form_id)
    def form_names(self) -> dict[tuple[str, str], str]: ...  # {(module, form): xmlns}; {} if unknown
```

and calls `forms(src)`, `describe(src, xmlns)`, `cases(src, case_types=None)`,
`case_with_family(src, case_id)`, `case_list(src, module, form)`,
`submit(src, xmlns, answers, *, case_id, contract_id, meta_location, tz_offset_minutes,
max_answers=500)` and `fill(src, module, form, answers, *, case_id, tz_offset_minutes)`.

Errors: `InvalidInput(message, code)` with `code` one of `INVALID`, `FORM_NOT_DIRECT`,
`CONTRACT_CHANGED`, `CASE_NOT_YOURS`, `FORM_UNKNOWN`; `SourceError` when the host's backend
fails. A host maps these to its own (labs: `connect_web/direct.py`, `_labs_errors`).

Labs' adapter is `connect_labs/connect_web/direct.py` (`LabsSource`: HQ over HTTP with a
labs session, build files cached 24 h, `max_answers=5000`). The HQ fork's is its own, in-process.

### TypeScript: `routeEngine`

```ts
checkFetchWith<C>(policy: RoutePolicy<C>, url, method, ctx: C, body?) -> CheckedRequest  // or throws RouteError
```

`RoutePolicy<C>` carries everything host-specific: `routes` (path regex with named groups,
methods, gate `read`/`own`/`effect`, optional `bodyCheck`/`bodyGate`/`describe`/`perRecord`/…),
`denied` prefixes, `origin(ctx)`, `bind(groupName, value, ctx)`, `queryBindings`,
`scopeParams`, `defaultScope(ctx)`, `stamp(ctx)` and the refusal wording (`subject`, `site`,
`nouns`, `jobRefusal`). The engine guarantees: same origin only, never a denied prefix, a route
matched by path **and** method with every named id bound, bound query parameters checked on
every request, a checked body re-serialised (the frame's own bytes are never sent), and a write
without a scope given the default one. Also exported: `RouteError`, `jsonObjectBody`,
`cleanHeaders`, `PASS_HEADERS`, and the `Gate`, `Route<C>`, `CheckedRequest` types.

Labs' policy is `LABS_ROUTE_POLICY` in `components/workflow/sandbox/routes.ts`; `host.ts`
takes any policy as `routePolicy` (default labs').

## Not in the core yet, and why

- **The host and frame themselves** (`components/workflow/sandbox/host.ts`, `frame.tsx`,
  `protocol.ts`, `SandboxFrame.tsx`): host.ts still reaches into labs' workflow handlers, cache
  warming and run model. Its request check is the core's (above); the rest moves when a second
  host needs it, not before.
- **The render-code loader** (`components/workflow/renderCode.tsx`) is React plus labs' prop
  types; the HQ fork has its own page shell.
- **The CSP and pinned, SRI-checked libraries** (`connect_labs/workflow/sandbox.py`,
  `INTEGRITY`): Django settings and templates; copy the hashes, not the file
  (`tools/sri_hashes.py --check` verifies them).
- **The render-code save gate** (`connect_labs/workflow/render_code_lint.py`): it needs
  tree-sitter, a third-party dependency the core does not take.

## Vendoring, step by step

1. Pick a labs commit on `main`. Copy the files in the table into the consumer (any folders;
   keep the Python files together and the TS files together).
2. Record the manifest of that commit in the consumer:
   `git -C connect-labs show <sha>:tools/workspace_core_manifest.py | python3 - > workspace_core.manifest`
   (or run `python tools/workspace_core_manifest.py` in a labs checkout at that commit), and
   the commit itself next to it.
3. In the consumer's CI, check the copy:
   `python tools/workspace_core_manifest.py --py-dir <py copy> --ts-dir <ts copy> --check workspace_core.manifest`
   (copy the script too, or fetch it; it is stdlib only). It exits 1 naming each file that
   differs, is missing or is extra.
4. A local fix in the consumer is made in labs first, then re-vendored. If it truly cannot wait,
   change the copy **and** the manifest in the same commit and open the labs PR.

To print labs' current manifest: `python tools/workspace_core_manifest.py` (`--json` for JSON).
