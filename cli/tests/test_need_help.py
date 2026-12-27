"""trun report need-help sends the new fields, and an older call with only --note still works."""

from __future__ import annotations

import json

import httpx

from trun_cli.client import Api


def test_report_need_help_sends_steps_reply_and_needs_person():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"run_id": "r", "notice": "ok"})

    api = Api("https://t.example", "tr_live_token_value_123456",
              http=httpx.Client(transport=httpx.MockTransport(handler)))
    api.report_need_help("run_x", "Need a person.", steps="Do this.\n\n1. Run:\n```\ngit push\n```",
                         reply="Pushed.", needs_person=True)
    body = json.loads(seen[0].content)
    assert body["kind"] == "need_help"
    assert body["note"] == "Need a person."
    assert "git push" in body["steps"]
    assert body["reply"] == "Pushed."
    assert body["needs_person"] is True


def test_report_need_help_with_only_a_note_omits_the_new_fields():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"run_id": "r", "notice": "ok"})

    api = Api("https://t.example", "tr_live_token_value_123456",
              http=httpx.Client(transport=httpx.MockTransport(handler)))
    api.report_need_help("run_x", "Which DB?")
    body = json.loads(seen[0].content)
    assert body == {"kind": "need_help", "note": "Which DB?"}
