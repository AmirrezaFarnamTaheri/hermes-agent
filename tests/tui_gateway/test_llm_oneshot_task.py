"""The TUI gateway's ``llm.oneshot`` hands the client's ``task`` to the model call as the last
release did: any key, blank meaning ``title_generation``, never refused for being unregistered."""

from tui_gateway import server


def test_llm_oneshot_passes_any_task_key_through(monkeypatch):
    seen = []

    def fake_oneshot(**kwargs):
        seen.append(kwargs["task"])
        return "t"

    monkeypatch.setattr("agent.oneshot.run_oneshot", fake_oneshot)
    replies = [server._methods["llm.oneshot"]("r", {"input": "x", **({"task": task} if task else {})})
               for task in ("my_digest", "  ", None)]
    assert [reply.get("result") for reply in replies] == [{"text": "t"}] * 3, replies
    assert seen == ["my_digest", "title_generation", "title_generation"]


def test_temporary_plan_is_request_scoped(monkeypatch):
    from types import SimpleNamespace
    from agent import oneshot

    seen = []

    def capture(**kwargs):
        seen.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])

    monkeypatch.setattr(oneshot, "call_llm", capture)
    variables = {"draft": "draft", "provider": "openai", "model": "chosen", "effort": "high"}
    oneshot.run_oneshot(template="temporary_plan", variables=variables, task="planner")
    oneshot.run_oneshot(user_input="next", task="planner")
    assert seen[0]["model"] == "chosen" and seen[0]["task"] is None
    assert seen[0]["reasoning_config"]["effort"] == "high"
    assert seen[1]["task"] == "planner" and "model" not in seen[1]
