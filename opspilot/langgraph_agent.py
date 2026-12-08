"""
LangGraph Stateful Investigation Workflow for OpsPilot.

Implements the same evidence-first, read-only investigation harness using LangGraph's
explicit StateGraph architecture:

    START -> llm_decide --(tool_calls)--> execute_tools -> llm_decide
                        --(plain_text)--> enforce_finish -> llm_decide
                        --(done/limit)--> finalize -> END

Reuses OpsPilot's read-only tools, strict Pydantic validation, indirect-injection scanner,
and grounding checks so teams can compare the custom bounded loop vs. LangGraph orchestration.
"""

from __future__ import annotations

import json
import time
from typing import Any, Literal, TypedDict
from urllib.parse import urlparse

import httpx

from .ingest import redact
from .tool_agent import ModelConfig, ToolAgent, _build_system_prompt, definitions


class OpsPilotGraphState(TypedDict, total=False):
    question: str
    messages: list[dict[str, Any]]
    pending_tool_calls: list[dict[str, Any]]
    evidence: dict[str, Any]
    logs: dict[str, Any]
    docs: dict[str, Any]
    stats: list[dict[str, Any]]
    contexts: list[dict[str, Any]]
    trace: list[dict[str, Any]]
    seen_ids: set[str]
    seen_signatures: set[tuple[str, str]]
    flagged_ids: set[str]
    usage: dict[str, Any]
    unknown_usage: bool
    round_no: int
    calls: int
    status: str
    error: str | None
    answer: dict[str, Any] | None
    started: float


class LangGraphOpsPilot:
    """
    Explicit multi-node state-graph orchestrator built on LangGraph (`StateGraph`).
    Falls back to a deterministic local graph runner if `langgraph` is not installed yet.
    """

    def __init__(
        self,
        agent,
        config: ModelConfig | None = None,
        client: httpx.Client | None = None,
        max_rounds: int = 6,
        max_calls: int = 12,
        timeout: int = 90,
        max_tokens: int = 48000,
        defense_mode: Literal["none", "delimiter", "delimiter_and_scanner"] = "delimiter_and_scanner",
    ) -> None:
        self.tool_agent = ToolAgent(
            agent=agent,
            config=config,
            client=client,
            max_rounds=max_rounds,
            max_calls=max_calls,
            timeout=timeout,
            max_tokens=max_tokens,
            defense_mode=defense_mode,
        )
        self.agent = agent
        self.config = self.tool_agent.config
        self.client = client
        self.max_rounds = max_rounds
        self.max_calls = max_calls
        self.timeout = timeout
        self.max_tokens = max_tokens

    def _node_llm_decide(self, state: OpsPilotGraphState, client: httpx.Client) -> OpsPilotGraphState:
        round_no = state["round_no"] + 1
        state["round_no"] = round_no
        state["pending_tool_calls"] = []

        if round_no > self.max_rounds:
            state["status"] = "round_limit"
            return state
        remaining = self.timeout - (time.monotonic() - state["started"])
        if remaining <= 0:
            state["status"] = "time_limit"
            return state
        if state["usage"]["total_tokens"] >= self.max_tokens:
            state["status"] = "token_limit"
            return state
        if len(json.dumps(state["messages"], ensure_ascii=False)) > 50000:
            state["status"] = "context_limit"
            return state

        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": state["messages"],
            "tools": definitions(),
            "tool_choice": "auto",
            "max_tokens": 1400,
            "temperature": 0,
        }
        if urlparse(self.config.base_url).hostname == "api.deepseek.com":
            payload["thinking"] = {"type": "disabled"}

        state["usage"]["api_calls"] += 1
        try:
            resp = client.post(
                self.config.base_url.rstrip("/") + "/chat/completions",
                headers={"Authorization": "Bearer " + self.config.api_key},
                json=payload,
                timeout=min(30, remaining),
            )
            if resp.status_code != 200:
                state["status"] = "provider_error"
                state["error"] = f"Provider HTTP {resp.status_code}; response body withheld"
                state["unknown_usage"] = True
                return state
            data = resp.json()
            msg = data["choices"][0]["message"]
            u = data.get("usage", {})
            if not isinstance(u.get("prompt_tokens"), int) or not isinstance(u.get("completion_tokens"), int):
                state["unknown_usage"] = True
            for k in ("prompt_tokens", "completion_tokens"):
                state["usage"][k] += max(0, u.get(k, 0)) if isinstance(u.get(k), int) else 0
            state["usage"]["total_tokens"] = state["usage"]["prompt_tokens"] + state["usage"]["completion_tokens"]
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            state["status"] = "provider_error"
            state["error"] = "Provider unavailable or invalid response; details withheld"
            state["unknown_usage"] = True
            return state

        tool_calls = msg.get("tool_calls")
        if not isinstance(tool_calls, list) or not tool_calls:
            state["messages"].append({"role": "assistant", "content": str(msg.get("content", ""))[:3000]})
            state["messages"].append(
                {
                    "role": "user",
                    "content": "Return your answer by calling finish_investigation with evidence citations, or abstain.",
                }
            )
            state["trace"].append({"round": round_no, "node": "llm_decide", "event": "finish_tool_required"})
            return state

        ids = [t.get("id") for t in tool_calls if isinstance(t, dict) and isinstance(t.get("id"), str)]
        if len(ids) != len(tool_calls) or len(set(ids)) != len(ids) or state["seen_ids"].intersection(ids):
            state["status"] = "protocol_error"
            state["error"] = "Malformed or repeated tool call ID"
            return state

        state["seen_ids"].update(ids)
        state["messages"].append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": t["id"],
                        "type": "function",
                        "function": {"name": t["function"]["name"], "arguments": t["function"]["arguments"]},
                    }
                    for t in tool_calls
                ],
            }
        )
        state["pending_tool_calls"] = tool_calls
        return state

    def _node_execute_tools(self, state: OpsPilotGraphState, client: httpx.Client) -> OpsPilotGraphState:
        for tc in state["pending_tool_calls"]:
            if state["calls"] >= self.max_calls:
                state["status"] = "tool_limit"
                break
            if time.monotonic() - state["started"] >= self.timeout:
                state["status"] = "time_limit"
                break
            state["calls"] += 1
            name = tc["function"]["name"]
            raw = tc["function"]["arguments"]
            result, maybe_answer, maybe_status, meta = self.tool_agent._execute_single_tool(
                name=name,
                raw=raw,
                call_index=state["calls"],
                seen_signatures=state["seen_signatures"],
                evidence=state["evidence"],
                logs=state["logs"],
                docs=state["docs"],
                stats=state["stats"],
                contexts=state["contexts"],
                flagged_ids=state["flagged_ids"],
                trace=state["trace"],
                sync_client=client,
            )
            event: dict[str, Any] = {
                "round": state["round_no"],
                "node": "execute_tools",
                "tool": name,
                "call_id": tc["id"],
                "status": "rejected" if meta.get("rejected") else "ok",
                "result": result,
            }
            if "arguments" in meta:
                event["arguments"] = meta["arguments"]
            state["trace"].append(event)
            state["messages"].append(
                {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": self.tool_agent._format_tool_message(result),
                }
            )
            if maybe_answer is not None:
                state["answer"] = maybe_answer
                state["status"] = maybe_status or "completed"
                break
        state["pending_tool_calls"] = []
        return state

    @staticmethod
    def _route_after_llm(state: OpsPilotGraphState) -> str:
        if state["status"] != "running" or state.get("answer") is not None:
            return "end"
        if state.get("pending_tool_calls"):
            return "execute_tools"
        return "llm_decide"

    @staticmethod
    def _route_after_tools(state: OpsPilotGraphState) -> str:
        if state["status"] != "running" or state.get("answer") is not None:
            return "end"
        return "llm_decide"

    def build_compiled_graph(self, client: httpx.Client):
        """Build and compile a native LangGraph StateGraph when `langgraph` is installed."""
        from langgraph.graph import END, START, StateGraph

        graph = StateGraph(OpsPilotGraphState)
        graph.add_node("llm_decide", lambda s: self._node_llm_decide(s, client))
        graph.add_node("execute_tools", lambda s: self._node_execute_tools(s, client))

        graph.add_edge(START, "llm_decide")
        graph.add_conditional_edges(
            "llm_decide",
            self._route_after_llm,
            {"execute_tools": "execute_tools", "llm_decide": "llm_decide", "end": END},
        )
        graph.add_conditional_edges(
            "execute_tools",
            self._route_after_tools,
            {"llm_decide": "llm_decide", "end": END},
        )
        return graph.compile()

    def run(self, question: str) -> dict[str, Any]:
        started = time.monotonic()
        sys_prompt = _build_system_prompt(self.agent.tools.dataset, self.agent.tools.max_line, compact=True)
        state: OpsPilotGraphState = {
            "question": question,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": redact(question)},
            ],
            "pending_tool_calls": [],
            "evidence": {},
            "logs": {},
            "docs": {},
            "stats": [],
            "contexts": [],
            "trace": [],
            "seen_ids": set(),
            "seen_signatures": set(),
            "flagged_ids": set(),
            "usage": {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "api_calls": 0,
                "cost_usd": None,
                "cost_basis": "configured flat-rate estimate",
            },
            "unknown_usage": False,
            "round_no": 0,
            "calls": 0,
            "status": "running",
            "error": None,
            "answer": None,
            "started": started,
        }

        own = self.client is None
        client = self.client or httpx.Client(timeout=30, follow_redirects=False)
        engine = "langgraph"
        try:
            self.config.validate()
            try:
                compiled = self.build_compiled_graph(client)
                state = compiled.invoke(state)
            except ImportError:
                # Deterministic identical state-machine fallback when langgraph package isn't installed
                engine = "stategraph-fallback"
                while state["status"] == "running" and state.get("answer") is None:
                    state = self._node_llm_decide(state, client)
                    nxt = self._route_after_llm(state)
                    if nxt == "end":
                        break
                    if nxt == "execute_tools":
                        state = self._node_execute_tools(state, client)
                        if self._route_after_tools(state) == "end":
                            break
        except ValueError:
            state["status"] = "configuration_required"
            state["error"] = "Configure API key, HTTPS/loopback endpoint and model locally"
        finally:
            if own:
                client.close()

        payload = self.tool_agent._finalize_payload(
            question=question,
            status=state["status"],
            error=state["error"],
            answer=state["answer"],
            logs=state["logs"],
            docs=state["docs"],
            contexts=state["contexts"],
            stats=state["stats"],
            trace=state["trace"],
            usage=state["usage"],
            unknown_usage=state["unknown_usage"],
            flagged_ids=state["flagged_ids"],
            started=started,
        )
        payload["mode"] = "langgraph"
        payload["orchestrator"] = engine
        return payload
