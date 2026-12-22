"""Prove labs can call Claude through canopy: ``manage.py claude_through_canopy``.

Makes a few example calls with ``ai.claude.canopy_client()`` and checks each answer: plain text,
streaming, structured output, a tool round trip, an image, and a request Anthropic refuses. Every
input is invented here; nothing is read from labs' data. Exits non-zero if any example fails.
"""

import base64
import json
import struct
import time
import zlib

from django.core.management.base import BaseCommand, CommandError

from connect_labs.ai import claude

MODEL = "claude-sonnet-5-6"
TOOL = {
    "name": "get_visits",
    "description": "How many visits a made-up worker did this week.",
    "input_schema": {
        "type": "object",
        "properties": {"worker": {"type": "string"}},
        "required": ["worker"],
        "additionalProperties": False,
    },
}
VERDICT = {
    "type": "object",
    "properties": {"score": {"type": "integer"}, "reason": {"type": "string"}},
    "required": ["score", "reason"],
    "additionalProperties": False,
}


def red_square(side: int = 64) -> str:
    """A plain red PNG, base64."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = (b"\x00" + b"\xff\x00\x00" * side) * side
    header = struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    return base64.b64encode(png).decode()


def text_of(message) -> str:
    return "".join(block.text for block in message.content if block.type == "text").strip()


def ask(client, model, content, **extra):
    messages = content if isinstance(content, list) else [{"role": "user", "content": content}]
    return client.messages.create(model=model, max_tokens=2000, messages=messages, **extra)


def plain(client, model):
    answer = ask(client, model, "What is 17 + 25? Reply with the number only.")
    return "42" in text_of(answer), text_of(answer), answer


def streamed(client, model):
    began, first = time.monotonic(), None
    prompt = "Count from 1 to 20 in words, separated by commas."
    with client.messages.stream(
        model=model, max_tokens=2000, messages=[{"role": "user", "content": prompt}]
    ) as stream:
        pieces = 0
        for _ in stream.text_stream:
            first = first or time.monotonic() - began
            pieces += 1
        answer = stream.get_final_message()
    said = text_of(answer)
    return pieces > 1 and "twenty" in said.lower(), f"{pieces} pieces, first after {first or 0:.2f}s", answer


def structured(client, model):
    answer = ask(
        client,
        model,
        "Score this invented proposal from 0 to 10 for clarity: 'We will train 40 workers in 3 months.'",
        output_config={"format": {"type": "json_schema", "schema": VERDICT}},
    )
    verdict = json.loads(text_of(answer))
    return set(verdict) == {"score", "reason"} and isinstance(verdict["score"], int), json.dumps(verdict), answer


def tool(client, model):
    question = {"role": "user", "content": "Use get_visits to find how many visits Worker A did this week."}
    asked = ask(client, model, [question], tools=[TOOL])
    use = next((block for block in asked.content if block.type == "tool_use"), None)
    if use is None:
        return False, f"no tool call ({asked.stop_reason}): {text_of(asked)}", asked
    result = {"type": "tool_result", "tool_use_id": use.id, "content": "37"}
    history = [question, {"role": "assistant", "content": asked.content}, {"role": "user", "content": [result]}]
    answer = ask(client, model, history, tools=[TOOL])
    return "37" in text_of(answer), f"called {use.name}({json.dumps(use.input)}), then: {text_of(answer)}", answer


def image(client, model):
    source = {"type": "base64", "media_type": "image/png", "data": red_square()}
    content = [
        {"type": "image", "source": source},
        {"type": "text", "text": "What colour is this square? One word."},
    ]
    answer = ask(client, model, [{"role": "user", "content": content}])
    return "red" in text_of(answer).lower(), text_of(answer), answer


def refused(client, model):
    """Anthropic's own error comes back as the SDK's own exception."""
    import anthropic

    try:
        ask(client, "claude-no-such-model", "Hello")
    except anthropic.APIStatusError as exc:
        return exc.status_code in (400, 404), f"{type(exc).__name__} (HTTP {exc.status_code}): {exc.message}", None
    return False, "an unknown model was accepted", None


EXAMPLES = {f.__name__: f for f in (plain, streamed, structured, tool, image, refused)}


class Command(BaseCommand):
    help = "Make example Claude calls through canopy, with invented inputs, and check the answers."

    def add_arguments(self, parser):
        parser.add_argument("--model", default=MODEL)
        parser.add_argument("--only", choices=sorted(EXAMPLES), action="append", help="run just this example")

    def handle(self, *args, model, only, **options):
        client = claude.canopy_client()
        self.stdout.write(f"{client.base_url} · {model}")
        failed = []
        for name in only or EXAMPLES:
            began = time.monotonic()
            try:
                good, said, answer = EXAMPLES[name](client, model)
            except Exception as exc:  # noqa: BLE001 - every example gets its line
                good, said, answer = False, f"{type(exc).__name__}: {exc}", None
            took = time.monotonic() - began
            usage = (
                f" · {answer.model}, {answer.usage.input_tokens} in, {answer.usage.output_tokens} out"
                if answer
                else ""
            )
            self.stdout.write(f"{'PASS' if good else 'FAIL'} {name} {took:.2f}s{usage}\n     {said[:400]}")
            if not good:
                failed.append(name)
        if failed:
            raise CommandError(f"failed: {', '.join(failed)}")
