# Audit reviews page (workflow 30017's render code)

The page staff use ("Connect KC Audit Review Portal", workflow 30017). It is Labs workflow render
code: one `WorkflowUI` function that runs in Labs' sandbox and asks this app's API (`../urls.py`,
through the sandbox bridge) for everything it shows. The rules and the data are on the server; the
page only draws them and sends staff decisions back.

## Files

`src/*.jsx` are joined in file-name order into one file, `render.jsx`, which is what Labs runs.

| File                                    | Holds                                                                    |
| --------------------------------------- | ------------------------------------------------------------------------ |
| `000_editor.jsx`, `001_editor_ui.jsx`   | The formatted-text editor for comments and notes (`RichTextEditor`)      |
| `00_core.jsx`                           | Colours, formatting, metric and state helpers                            |
| `10_ui.jsx`                             | Page state, the address (`?tab=…&review=…&call=…`), shared UI pieces      |
| `20_triage.jsx`                         | Triage                                                                   |
| `30_reviews.jsx`                        | The Reviews list                                                         |
| `40_review.jsx`                         | One review: metrics, timeline, actions, comments, close                  |
| `45_calls.jsx`                          | LLO calls: call notes, points, Gemini notes import                       |
| `50_health.jsx`                         | Program health                                                           |
| `60_settings.jsx`                       | Settings                                                                 |
| `90_page.jsx`                           | Tabs and the page frame                                                  |

Prettier and the other formatters skip this folder on purpose (`.prettierignore`), so a local build
can be compared byte for byte with the code live on Labs.

## Build and check

    python build.py                # -> render.jsx (not committed)
    cd smoke && npm ci             # once: @babel/standalone, react, react-test-renderer
    node smoke_v8.js               # must end "V8 SMOKE OK"

`smoke_v8.js` compiles `render.jsx` with Babel as Labs does and renders every tab with React against
`world2.json` / `world3.json` (answers of the real service), with the API mocked. Set `RENDER=<file>`
to check another build. `browser_editor.js` drives the comment editor in headless Chrome
(`CHROME=<path>` if Chrome is elsewhere; it uses `react-dom` from the repo's own `node_modules`).

`make_world2.py` and `make_world3.py` rebuild the two worlds from the service and the cases in
`../tests/test_service.py`, on a throwaway database:
`DJANGO_SETTINGS_MODULE=<settings with a SQLite database> python smoke/make_world2.py smoke/world2.json`.
Rebuild them when the world's shape changes.

## Publish

1. Ship any backend change the page needs first (merge, deploy, migrations).
2. Build and run the smoke test.
3. Push `render.jsx` to workflow 30017. It is too big for one `workflow_update_render_code` call, so
   send `workflow_patch_render_code` patches against the live version: anchor each on text that
   appears once, put new helpers before the code that uses them, and check locally that the patches
   apply in order to give `render.jsx`.
4. Fetch the live render code and check it equals `render.jsx`. Keep the previous live version for a
   rollback (Labs also keeps every version).

Always push the whole build: version 191 went live without the editor files and every review failed
with "RichTextEditor is not defined".
