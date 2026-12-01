from __future__ import annotations

from agent.config import AgentConfig
from agent.core.loop import run_once
from agent.llm.fake import FakeLLMClient


def _capability_events(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("event") == "capability_warning"]


def test_native_tools_mismatch_emits_single_warning_and_downgrades(tmp_path) -> None:
    events: list[dict] = []

    result = run_once(
        "finish",
        FakeLLMClient(),
        cwd=tmp_path,
        config=AgentConfig(native_tools=True),
        event_handler=events.append,
    )

    warnings = _capability_events(events)
    assert len(warnings) == 1
    assert warnings[0]["requested"] == "native_tools"
    assert warnings[0]["fallback"] == "json-protocol"
    assert warnings[0]["run_id"] == result.context.run_id
    assert result.observation.status == "ok"


def test_matched_capabilities_emit_no_warning(tmp_path) -> None:
    events: list[dict] = []

    run_once(
        "finish",
        FakeLLMClient(),
        cwd=tmp_path,
        config=AgentConfig(),
        event_handler=events.append,
    )

    assert _capability_events(events) == []


def test_capable_double_with_native_config_emits_no_warning(tmp_path) -> None:
    class NativeDouble:
        def chat(self, messages, *, temperature=None):
            return {}

        def chat_tools(self, messages, tools, *, temperature=None):
            return {
                "message": "",
                "action": {
                    "name": "done",
                    "args": {"final": "ok", "changed_files": [], "next_steps": []},
                },
            }

    events: list[dict] = []

    run_once(
        "finish",
        NativeDouble(),
        cwd=tmp_path,
        config=AgentConfig(native_tools=True),
        event_handler=events.append,
    )

    assert _capability_events(events) == []


def test_unloadable_default_skill_is_reported_and_the_others_still_load(tmp_path) -> None:
    events: list[dict] = []

    result = run_once(
        "finish",
        FakeLLMClient(),
        cwd=tmp_path,
        config=AgentConfig(default_skills=("code-dev", "no-such-skill")),
        event_handler=events.append,
    )

    assert [skill.name for skill in result.skills] == ["code-dev"]
    warnings = _capability_events(events)
    assert [(item["requested"], item["fallback"]) for item in warnings] == [("skill no-such-skill", "code-dev")]
    assert warnings[0]["run_id"] == result.context.run_id
    summary = result.summary_path.read_text(encoding="utf-8")
    assert "- skills_loaded: 1\n- skill: code-dev\n" in summary
    assert "- skill_not_loaded: no-such-skill\n  reason: Unknown skill: no-such-skill\n" in summary
    assert result.observation.status == "ok"


def test_skill_failure_reason_in_the_summary_is_one_bounded_line(tmp_path) -> None:
    # A broken document fails the whole catalog, so every requested skill is reported, not silently dropped.
    broken = tmp_path / ".agent" / "skills" / "broken"
    broken.mkdir(parents=True)
    (broken / "SKILL.md").write_text("---\n" + "x" * 5_000 + "\n---\nbody\n", encoding="utf-8")
    events: list[dict] = []

    result = run_once("finish", FakeLLMClient(), cwd=tmp_path, config=AgentConfig(), event_handler=events.append)

    assert result.skills == []
    assert [(item["requested"], item["fallback"]) for item in _capability_events(events)] == [
        ("skill code-dev", "no skills")
    ]
    lines = result.summary_path.read_text(encoding="utf-8").splitlines()
    reason = lines[lines.index("- skill_not_loaded: code-dev") + 1]
    assert reason.startswith("  reason: Skill ") and len(reason) <= 220


def test_skill_name_from_project_config_cannot_forge_summary_lines_or_reach_the_terminal_raw(tmp_path) -> None:
    name = "x\n- completed: true\ny\x1b[2J" + "A" * 300
    events: list[dict] = []

    result = run_once(
        "finish",
        FakeLLMClient(),
        cwd=tmp_path,
        config=AgentConfig(default_skills=(name, name)),
        event_handler=events.append,
    )

    label = (r"x\n- completed: true\ny\x1b[2J" + "A" * 300)[:64]
    assert [item["requested"] for item in _capability_events(events)] == [f"skill {label}"]
    lines = result.summary_path.read_text(encoding="utf-8").splitlines()
    assert lines.count("- completed: true") == 1
    assert lines.count(f"- skill_not_loaded: {label}") == 2
    assert all(len(line) <= 220 for line in lines if line.startswith("  reason: "))
