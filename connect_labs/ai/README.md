# AI App

Every direct AI call labs makes. A direct call is one question and one answer: no tools, no conversation.
Assistants that act for a person are canopy agents (`docs/canopy-agent-panel.md`), not part of this app.

```python
from connect_labs.ai import calls

calls.run("criteria", prompt)                      # -> str
calls.run("area_choice", text, output=AreaChoice)  # -> an AreaChoice (a pydantic model)
calls.run("ors_pack_check", rules, image=jpeg)     # -> str
calls.run_text("docs", prompt)                     # -> (text, whether it is whole or was cut off)
calls.stream("fund_report", prompt)                # -> pieces of text as they arrive
```

Nothing outside this app imports `anthropic`, `openai` or `pydantic_ai`; `tests/test_claude.py` checks it.

| File            | Purpose                                                                                |
| --------------- | -------------------------------------------------------------------------------------- |
| `calls.py`      | `USES` (every call, what it sends, its limits), who can answer it, `run` and `stream`  |
| `claude.py`     | The two Claude clients: labs' own API key, and canopy                                  |
| `checks.py`     | Tries each call with an invented question of the same kind                             |
| `prompts.py`    | Instructions for the two streamed answers                                              |
| `views.py`      | `POST /ai/stream/` `{agent, prompt}`: application feedback and the fund report, as SSE |
| `docs_views.py` | `POST /ai/docs/`: the docs jobs on GitHub ask, by the identity GitHub signs for a job  |
| `tasks.py`      | `check_ai_calls`, every six hours: an error in the log names each call that fails      |

## Who answers a call

Staff choose per call at **Labs Admin › AI calls** (`/labs/admin/ai-calls/`, table `AICallChoice`):

- **Claude through canopy**, on canopy's Claude subscriptions. The default.
- **Claude on labs' API key**, set at Labs Admin › Claude API key. Billed per token.
- **OpenAI**, offered only where `OPENAI_API_KEY` is set.

A choice is read on every call, so it is in force at once. Nothing falls back from one to another by itself.

**Keep personal data and real field photos off canopy.** It does not check what labs sends, and its calls run on a
subscription's data terms, not the API key's. A call that can carry them has `personal=True`, which makes the API key its
default: today the ORS pack check (field photos) and the call notes import (notes that can name workers).

## Adding a call

1. Add a `Use` to `USES`: what it sends in plain words, `max_tokens`, its `kind`, and `personal=True` if it can carry
   personal data.
2. Call `calls.run` or `calls.stream` with its key, from synchronous code.

It is then on the admin page, in the checks and in the log (`ai call: <use> via <route:model>: ok in 2.10s, …`; never
what was said).

## Testing

`pytest connect_labs/ai/`. Elsewhere, stub `calls.run`.
