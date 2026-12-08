"""Tests for enterprise delivery features: Markdown/PDF runbook chunking, LangGraph workflow, Dify OpenAPI."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from opspilot.agent import Agent
from opspilot.doc_parser import chunk_text, load_runbooks_dir, parse_markdown_file
from opspilot.ingest import ROOT, ingest
from opspilot.langgraph_agent import LangGraphOpsPilot
from opspilot.tool_agent import ModelConfig


def test_chunk_text_splits_with_overlap():
    text = " ".join(f"word{i}" for i in range(120))
    chunks = chunk_text(text, chunk_size=120, overlap=30)
    assert len(chunks) >= 4
    # Adjacent chunks should share overlapping words
    assert any(w in chunks[1] for w in chunks[0].split()[-4:])


def test_markdown_runbook_parser_extracts_sections_and_ids():
    docs = load_runbooks_dir(ROOT / "kb/runbooks", chunk_size=300, overlap=50)
    assert len(docs) >= 5
    assert all(d["id"].startswith("D:rb_") for d in docs)
    titles = {d["title"] for d in docs}
    assert any("TLB" in t for t in titles)


def test_langgraph_agent_completes_grounded_multi_turn_workflow(tmp_path):
    bgl_sample = tmp_path / "bgl_mini.log"
    bgl_sample.write_text(
        "KERNDTLB 1117838571 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.51.111111 R02-M1-N0-C:J12-U11 RAS KERNEL FATAL data TLB error interrupt\n"
        "- 1117838572 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.52.111111 R02-M1-N0-C:J12-U11 RAS KERNEL INFO parity check ok\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "lg.sqlite"
    ingest(db=db_path, dataset="bgl", source_path=bgl_sample)
    agent = Agent(db=db_path, embedding="lsa")

    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append(body)
        if len(calls) == 1:
            tcs = [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "search_logs", "arguments": json.dumps({"query": "TLB error", "k": 2})},
                },
                {
                    "id": "call_2",
                    "type": "function",
                    "function": {"name": "search_docs", "arguments": json.dumps({"query": "TLB interrupt", "k": 2})},
                },
            ]
        else:
            tool_msgs = [json.loads(m["content"]) for m in body["messages"] if m["role"] == "tool"]
            log_id = tool_msgs[0]["items"][0]["id"]
            doc_id = tool_msgs[1]["items"][0]["id"]
            tcs = [
                {
                    "id": "call_3",
                    "type": "function",
                    "function": {
                        "name": "finish_investigation",
                        "arguments": json.dumps(
                            {
                                "answerable": True,
                                "summary": "Observed kernel data TLB error interrupt on L1.",
                                "hypotheses": ["Possible MMU or compute card TLB fault."],
                                "next_checks": ["Inspect adjacent node RAS events."],
                                "citations": [log_id, doc_id],
                            }
                        ),
                    },
                }
            ]
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "tool_calls": tcs}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 40},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = LangGraphOpsPilot(agent, ModelConfig("test_key_1234", "deepseek-chat"), client=client).run(
            "Investigate TLB fault"
        )

    assert res["status"] == "completed"
    assert res["mode"] == "langgraph"
    assert res["usage"]["api_calls"] == 2
    assert len(res["answer"]["citations"]) == 2


def test_dify_openapi_schema_is_valid_json():
    schema_path = ROOT / "integrations/dify_opspilot_openapi.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert schema["openapi"] == "3.1.0"
    assert "/diagnose" in schema["paths"]
    assert "/logs" in schema["paths"]

    dsl_path = ROOT / "integrations/dify_opspilot_workflow.yml"
    dsl_text = dsl_path.read_text(encoding="utf-8")
    assert "gateway_scan" in dsl_text and "opspilot_diagnose" in dsl_text


def test_langchain_structured_tools_adapter_if_installed(tmp_path):
    try:
        import langchain_core  # noqa: F401
    except ImportError:
        return

    from opspilot.langchain_tools import build_langchain_tools

    bgl_sample = tmp_path / "lc_bgl.log"
    bgl_sample.write_text(
        "KERNDTLB 1117838571 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.51.111111 R02-M1-N0-C:J12-U11 RAS KERNEL FATAL data TLB error interrupt\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "lc.sqlite"
    ingest(db=db_path, dataset="bgl", source_path=bgl_sample)
    tools = build_langchain_tools(Agent(db=db_path, embedding="lsa"))
    assert [t.name for t in tools] == ["search_logs", "search_docs", "get_context", "log_stats"]
    out = json.loads(tools[0].invoke({"query": "TLB error", "k": 1}))
    assert len(out) == 1

