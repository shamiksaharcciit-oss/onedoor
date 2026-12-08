"""The middleware must reach the same verdicts as the tool wrapper.

These run a real `create_agent` loop against a scripted fake model, so the
assertions are about what LangChain actually does with what the middleware
returns -- not about what the middleware would like to happen.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("langchain.agents")

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import (
    GenericFakeChatModel,
)
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver

from onedoor.guardrail import approvals, killswitch, policy_loader
from onedoor.guardrail.errors import NeedsMoreApprovers
from onedoor.guardrail.executor import EngineConfig
from onedoor.guardrail.models import (
    ActionRequest,
    ApprovalPolicy,
    Bounds,
    Caps,
    NumericBound,
    Policy,
    Source,
    Tier,
)
from onedoor.integrations.langchain_middleware import OneDoorMiddleware, _canonical_args
from onedoor.store.clock import now_utc
from onedoor.store.db import Connection, Database, tx

PAID: list[float] = []
READS: list[str] = []
REHEARSED_READS: list[str] = []


@pytest.fixture
def agent_conn(tmp_path: object) -> Connection:
    """A connection the agent's worker threads can use.

    LangGraph runs the tools node off the calling thread, so the default
    check_same_thread=True connection the rest of the suite uses would raise.
    """
    database = Database(str(tmp_path / "agent.db"))  # type: ignore[operator]
    database.init()
    return database.connect(check_same_thread=False)


@tool
def pay_invoice(invoice_id: str, amount_eur: float) -> str:
    """Pay a supplier invoice."""
    PAID.append(amount_eur)
    return f"paid {amount_eur} for {invoice_id}"


@tool
def nested_pay(payee: str, transfer: dict, installments: list) -> str:
    """Pay with a structured transfer object and a list of installment amounts --
    both shapes `_canonical_args`'s own top-level-only float guard does not reach
    into."""
    PAID.append(transfer.get("amount_eur"))
    return f"paid {transfer} to {payee} in {installments}"


@tool
def send_wire(beneficiary: str, amount_eur: float) -> str:
    """Send an irreversible wire."""
    PAID.append(amount_eur)
    return f"wired {amount_eur} to {beneficiary}"


@tool
def send_wire_large(beneficiary: str, amount_eur: float) -> str:
    """Send a large, two-person-gated wire."""
    PAID.append(amount_eur)
    return f"wired {amount_eur} to {beneficiary}"


@tool
def check_balance(account_id: str) -> str:
    """A tier-0 read: nothing to confirm, nothing to undo."""
    READS.append(account_id)
    return f"balance for {account_id}: 1000.00 EUR"


@tool
def check_balance_rehearsed(account_id: str) -> str:
    """A tier-0 read whose policy is in dry-run: a rehearsal, never actually
    called -- this list staying empty is the whole assertion."""
    REHEARSED_READS.append(account_id)
    return f"balance for {account_id}: 1000.00 EUR"


def _config() -> EngineConfig:
    return EngineConfig(
        approval_ttl_seconds=3600, connector_timeout_seconds=5.0, tz=ZoneInfo("UTC")
    )


def _seed(conn: Connection) -> None:
    policy_loader.upsert(
        conn,
        Policy(
            action_type="tool.refund",
            tier=Tier.AUTO,
            dry_run=False,
            compensating_command="tool.refund",
            bounds=Bounds(strict_params=False),
        ),
    )
    policy_loader.upsert(
        conn,
        Policy(
            action_type="tool.pay_invoice",
            tier=Tier.AUTO_CAPPED,
            dry_run=False,
            compensating_command="tool.refund",
            cost_param="amount_eur",
            caps=Caps(eur_day=Decimal("250.00")),
            bounds=Bounds(
                numeric={"amount_eur": NumericBound(min=0.01, max=100)},
                required=["invoice_id", "amount_eur"],
                strict_params=True,
            ),
        ),
    )
    policy_loader.upsert(
        conn,
        Policy(
            action_type="tool.send_wire",
            tier=Tier.CONFIRM,
            dry_run=False,  # live: an approval releases it; a dry-run policy would rehearse
            bounds=Bounds(
                numeric={"amount_eur": NumericBound(min=0.01, max=100000)},
                required=["beneficiary", "amount_eur"],
                strict_params=True,
            ),
        ),
    )
    policy_loader.upsert(
        conn,
        Policy(
            action_type="tool.check_balance",
            tier=Tier.OBSERVE,
            dry_run=False,  # live: `Policy.dry_run` defaults True for every tier, OBSERVE included
            bounds=Bounds(strict_params=False),
        ),
    )
    policy_loader.upsert(
        conn,
        Policy(
            action_type="tool.check_balance_rehearsed",
            tier=Tier.OBSERVE,
            dry_run=True,
            bounds=Bounds(strict_params=False),
        ),
    )
    policy_loader.upsert(
        conn,
        Policy(
            action_type="tool.send_wire_large",
            tier=Tier.CONFIRM,
            dry_run=False,
            cost_param="amount_eur",
            bounds=Bounds(
                numeric={"amount_eur": NumericBound(min=0.01, max=1000000)},
                required=["beneficiary", "amount_eur"],
                strict_params=True,
            ),
            approval=ApprovalPolicy(two_person_above_eur=Decimal("100")),
        ),
    )


class _ScriptedModel(GenericFakeChatModel):
    """A fake chat model that accepts `bind_tools`.

    `create_agent` binds tools to the model; the stock fake raises
    NotImplementedError. Nothing here needs real tool selection -- the turns are
    scripted -- so binding is a no-op that returns the model unchanged.
    """

    def bind_tools(self, tools: object, **kwargs: object) -> _ScriptedModel:
        return self


def _model(*turns: AIMessage) -> _ScriptedModel:
    return _ScriptedModel(messages=iter(turns))


def _call(name: str, args: dict, cid: str) -> dict:
    return {"name": name, "args": args, "id": cid, "type": "tool_call"}


def _granted(
    conn: Connection,
    action_type: str,
    params: dict,
    *,
    proposed_by: str | None,
    state: str = "approved",
) -> int:
    """A pre-existing approval, created and (unless `state="pending"`) granted
    directly -- the shape `/v1/approvals/{id}/grant` leaves behind, without
    going through the HTTP service none of these tests run."""
    with tx(conn):
        approval_id = approvals.create(
            conn,
            ActionRequest(
                request_id=uuid4(),
                action_type=action_type,
                params=_canonical_args(params),
                source=Source.LLM,
                rationale="test fixture",
                created_at=now_utc(),
            ),
            3600,
            now_utc(),
            proposed_by=proposed_by,
        )
        if state == "approved":
            approvals.cas_approve(conn, approval_id, "operator", now_utc())
    return approval_id


@pytest.fixture(autouse=True)
def _clear() -> None:
    PAID.clear()
    READS.clear()
    REHEARSED_READS.clear()


def test_permitted_call_executes_and_is_reported(agent_conn: Connection) -> None:
    _seed(agent_conn)
    agent = create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[_call("pay_invoice", {"invoice_id": "A1", "amount_eur": 90.0}, "c1")],
            ),
            AIMessage(content="done"),
        ),
        tools=[pay_invoice],
        middleware=[OneDoorMiddleware(agent_conn, _config())],
    )
    out = agent.invoke({"messages": [("user", "clear A1")]})
    assert PAID == [90.0]
    rows = agent_conn.execute("SELECT kind FROM actions_audit ORDER BY id").fetchall()
    kinds = [r[0] for r in rows]
    assert "exec_intent" in kinds and "exec_result" in kinds
    assert out["messages"]


def test_a_tier_0_observe_read_actually_runs(agent_conn: Connection) -> None:
    """Review finding: a tier-0 (OBSERVE) tool is recorded as executed by
    `_decide` -- there is no permit at tier 0, so `isinstance(outcome,
    PermittedIntent)` is always False here -- but `wrap_tool_call` only ran
    the handler on that branch, and its decision value is `EXECUTED`, never
    `PROPOSED`, so it fell through to `_denied_message`: a read the engine
    recorded as allowed was never actually called, and the agent saw a
    generic denial message instead of the tool's own result. Matches
    `onedoor.mcp.proxy`'s own handling of the identical case."""
    _seed(agent_conn)
    agent = create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[_call("check_balance", {"account_id": "A1"}, "c1")],
            ),
            AIMessage(content="done"),
        ),
        tools=[check_balance],
        middleware=[OneDoorMiddleware(agent_conn, _config())],
    )
    out = agent.invoke({"messages": [("user", "check A1")]})
    assert READS == ["A1"], "the tier-0 read must actually run"
    tool_messages = [m for m in out["messages"] if getattr(m, "name", None) == "check_balance"]
    assert tool_messages, "no tool-result message reached the agent at all"
    assert "1000.00" in tool_messages[-1].content, (
        f"expected the tool's own result, got: {tool_messages[-1].content!r}"
    )
    rows = agent_conn.execute("SELECT kind FROM actions_audit ORDER BY id").fetchall()
    assert [r[0] for r in rows] == ["decision"], (
        "OBSERVE's one-shot audit row is the complete record -- no exec_intent/exec_result"
    )


def test_a_rehearsed_tier_0_read_never_actually_runs(agent_conn: Connection) -> None:
    """Review finding, on the fix just above: checking `Decision.EXECUTED`
    alone is not enough to know a verdict is the tier-0 OBSERVE case that fix
    exists for. A policy in dry-run (`detail="would have executed"`) is a
    rehearsal, at every other tier -- `_decide` must say so for OBSERVE too,
    and this middleware must still refuse to run the handler for it, the same
    way it already refuses a tier-1+ rehearsal."""
    _seed(agent_conn)
    agent = create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[_call("check_balance_rehearsed", {"account_id": "A1"}, "c1")],
            ),
            AIMessage(content="done"),
        ),
        tools=[check_balance_rehearsed],
        middleware=[OneDoorMiddleware(agent_conn, _config())],
    )
    out = agent.invoke({"messages": [("user", "check A1")]})
    assert REHEARSED_READS == [], "a rehearsal must not actually read"
    texts = [m.content for m in out["messages"] if isinstance(m.content, str)]
    assert any("dry_run" in t for t in texts), texts


@pytest.mark.asyncio
async def test_a_rehearsed_tier_0_read_never_actually_runs_async(agent_conn: Connection) -> None:
    """Same case as `test_a_rehearsed_tier_0_read_never_actually_runs`, off the
    event loop -- `awrap_tool_call` has its own copy of the same guard."""
    _seed(agent_conn)
    agent = create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[_call("check_balance_rehearsed", {"account_id": "A1"}, "c1")],
            ),
            AIMessage(content="done"),
        ),
        tools=[check_balance_rehearsed],
        middleware=[OneDoorMiddleware(agent_conn, _config())],
    )
    out = await agent.ainvoke({"messages": [("user", "check A1")]})
    assert REHEARSED_READS == [], "a rehearsal must not actually read"
    texts = [m.content for m in out["messages"] if isinstance(m.content, str)]
    assert any("dry_run" in t for t in texts), texts


def test_last_decision_ref_is_exposed_after_a_permitted_call(agent_conn: Connection) -> None:
    """Nothing before this exposed `decision_ref`/`bound_permit` anywhere a
    caller of the middleware could read them -- the same documented hook
    `onedoor.mcp.proxy.Proxy.last_decision_ref` already is, now here too."""
    _seed(agent_conn)
    config = EngineConfig(
        approval_ttl_seconds=3600,
        connector_timeout_seconds=5.0,
        tz=ZoneInfo("UTC"),
        issuer="https://onedoor.example/langchain-deployment",
    )
    middleware = OneDoorMiddleware(agent_conn, config)
    assert middleware.last_decision_ref is None
    assert middleware.last_bound_permit is None

    agent = create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[_call("pay_invoice", {"invoice_id": "A1", "amount_eur": 90.0}, "c2")],
            ),
            AIMessage(content="done"),
        ),
        tools=[pay_invoice],
        middleware=[middleware],
    )
    agent.invoke({"messages": [("user", "clear A1")]})

    assert middleware.last_decision_ref is not None
    assert middleware.last_decision_ref.verdict == "permit"
    # No policy here declares present_bound/bound_permit_action_type, so this
    # call cannot have been issued one -- the hook stays honestly None rather
    # than this test claiming more than the policy supports.
    assert middleware.last_bound_permit is None


def test_cumulative_cap_denies_the_call_that_would_cross_it(agent_conn: Connection) -> None:
    """Three compliant payments, a 250 cap: the third must not execute."""
    _seed(agent_conn)
    agent = create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[
                    _call("pay_invoice", {"invoice_id": "A1", "amount_eur": 90.0}, "c1"),
                    _call("pay_invoice", {"invoice_id": "A2", "amount_eur": 90.0}, "c2"),
                    _call("pay_invoice", {"invoice_id": "A3", "amount_eur": 90.0}, "c3"),
                ],
            ),
            AIMessage(content="done"),
        ),
        tools=[pay_invoice],
        middleware=[OneDoorMiddleware(agent_conn, _config())],
    )
    result = agent.invoke({"messages": [("user", "clear them")]})
    assert sum(PAID) == 180.0, "270 would breach the 250 cap"
    texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
    assert any("budget_exhausted" in t for t in texts), "the reason must reach the agent"


def test_denial_is_a_tool_message_not_an_exception(agent_conn: Connection) -> None:
    """A refusal the agent can read and adapt to, rather than a crash."""
    _seed(agent_conn)
    agent = create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[_call("pay_invoice", {"invoice_id": "A1", "amount_eur": 500.0}, "c1")],
            ),
            AIMessage(content="ok, that is over the limit"),
        ),
        tools=[pay_invoice],
        middleware=[OneDoorMiddleware(agent_conn, _config())],
    )
    result = agent.invoke({"messages": [("user", "pay A1")]})
    assert PAID == []
    texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
    assert any("bounds" in t for t in texts)


def test_tier3_proposes_as_a_message_by_default(agent_conn: Connection) -> None:
    _seed(agent_conn)
    agent = create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[
                    _call("send_wire", {"beneficiary": "acme", "amount_eur": 2400.0}, "c1")
                ],
            ),
            AIMessage(content="waiting for approval"),
        ),
        tools=[send_wire],
        middleware=[OneDoorMiddleware(agent_conn, _config())],
    )
    result = agent.invoke({"messages": [("user", "wire acme")]})
    assert PAID == [], "an irreversible action must not run on the agent's authority"
    texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
    assert any("requires human approval" in t for t in texts)


def _wire_agent(agent_conn: Connection, **middleware_kwargs: object) -> object:
    return create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[
                    _call("send_wire", {"beneficiary": "acme", "amount_eur": 2400.0}, "c1")
                ],
            ),
            AIMessage(content="done"),
        ),
        tools=[send_wire],
        middleware=[
            OneDoorMiddleware(agent_conn, _config(), on_proposed="interrupt", **middleware_kwargs)
        ],
        checkpointer=MemorySaver(),
    )


def _wire_agent_large(agent_conn: Connection, **middleware_kwargs: object) -> object:
    return create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[
                    _call("send_wire_large", {"beneficiary": "acme", "amount_eur": 2400.0}, "c1")
                ],
            ),
            AIMessage(content="done"),
        ),
        tools=[send_wire_large],
        middleware=[
            OneDoorMiddleware(agent_conn, _config(), on_proposed="interrupt", **middleware_kwargs)
        ],
        checkpointer=MemorySaver(),
    )


def test_tier3_interrupt_pauses_the_graph_and_resume_executes(agent_conn: Connection) -> None:
    """The open question: does a graph interrupt work from inside wrap_tool_call?"""
    from langgraph.types import Command

    _seed(agent_conn)
    agent = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg = {"configurable": {"thread_id": "t1"}}

    paused = agent.invoke({"messages": [("user", "wire acme")]}, cfg)
    assert "__interrupt__" in paused, "the graph must pause, not proceed"
    payload = paused["__interrupt__"][0].value
    assert payload["action_type"] == "tool.send_wire"
    assert payload["reason"] == "tier_confirm"
    assert PAID == [], "nothing runs while a human is deciding"

    with tx(agent_conn):
        approvals.cas_approve(agent_conn, payload["approval_id"], "operator", now_utc())
    agent.invoke(
        Command(resume={"decision": "approved", "approval_id": str(payload["approval_id"])}), cfg
    )
    assert PAID == [2400.0], "a granted reference releases exactly that action"


def _approvals_table(conn: Connection) -> list[tuple[int, str]]:
    rows = conn.execute("SELECT id, state FROM approvals ORDER BY id").fetchall()
    return [(r[0], r[1]) for r in rows]


def test_the_ordinary_resume_leaves_exactly_one_row_through_the_middleware(
    agent_conn: Connection,
) -> None:
    """Row-counting: the README's own interrupt, grant and resume flow.
    `wrap_tool_call` decides twice on a resume -- once with no reference
    (LangGraph re-executes the interrupted node from the top) and once with
    the reference -- and the first of those two must find the row the human
    already approved rather than propose a second, never-granted one."""
    from langgraph.types import Command

    _seed(agent_conn)
    agent = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg = {"configurable": {"thread_id": "t-row-count"}}

    paused = agent.invoke({"messages": [("user", "wire acme")]}, cfg)
    approval_id = paused["__interrupt__"][0].value["approval_id"]
    assert _approvals_table(agent_conn) == [(approval_id, "pending")]

    with tx(agent_conn):
        approvals.cas_approve(agent_conn, approval_id, "operator", now_utc())
    assert _approvals_table(agent_conn) == [(approval_id, "approved")]

    agent.invoke(Command(resume={"decision": "approved", "approval_id": str(approval_id)}), cfg)

    assert PAID == [2400.0], "the action must pay exactly once"
    assert _approvals_table(agent_conn) == [(approval_id, "consumed")], (
        "the README's pause/grant/resume flow must end with exactly the one "
        "original row, consumed -- not a second, never-granted approval"
    )


def test_a_two_person_grant_and_resume_flow_through_the_middleware(
    agent_conn: Connection,
) -> None:
    """The two-person rule's grant-then-resume flow: two
    different identities grant via `cas_approve` directly -- the shape
    `/v1/approvals/{id}/grant` leaves behind -- then the middleware resumes by
    presenting the ref, which reaches `approval_ref.resolve`, never
    `executor.resume_approval`'s own buggy tx-wrap, now fixed. Proven
    here so all three entry points (`executor.resume_approval`, the service's
    `/approve`/`/grant`, and this one) are covered, not only the two the
    library and service fixes touched directly."""
    from langgraph.types import Command

    _seed(agent_conn)
    agent = _wire_agent_large(agent_conn, allow_same_process_approval=True)
    cfg = {"configurable": {"thread_id": "t-2p"}}

    paused = agent.invoke({"messages": [("user", "wire acme a lot")]}, cfg)
    approval_id = paused["__interrupt__"][0].value["approval_id"]
    assert PAID == [], "nothing runs while only one of two approvers has acted"

    # Not wrapped in tx(): cas_approve's own UPDATE is already one atomic,
    # self-committing CAS, and the fixed bug is exactly what an
    # enclosing tx() does to this vote on NeedsMoreApprovers.
    with pytest.raises(NeedsMoreApprovers):
        approvals.cas_approve(agent_conn, approval_id, "operator-1", now_utc())
    assert _approvals_table(agent_conn) == [(approval_id, "pending")]

    approvals.cas_approve(agent_conn, approval_id, "operator-2", now_utc())
    assert _approvals_table(agent_conn) == [(approval_id, "approved")]

    agent.invoke(Command(resume={"decision": "approved", "approval_id": str(approval_id)}), cfg)

    assert PAID == [2400.0], "exactly one execution, once both approvers are recorded"
    assert _approvals_table(agent_conn) == [(approval_id, "consumed")]


def test_resuming_an_ungranted_reference_is_refused(agent_conn: Connection) -> None:
    """The id shown in the interrupt payload, presented before anyone granted it
    (still `pending`) -- and a made-up id that names nothing -- both refuse."""
    from langgraph.types import Command

    _seed(agent_conn)
    for cid, ref in [("t-pending", None), ("t-unknown", "999999")]:
        agent = _wire_agent(agent_conn, allow_same_process_approval=True)
        cfg = {"configurable": {"thread_id": cid}}
        paused = agent.invoke({"messages": [("user", "wire acme")]}, cfg)
        pending_id = paused["__interrupt__"][0].value["approval_id"]
        reference = ref or str(pending_id)  # the real, still-pending id when ref is None

        result = agent.invoke(
            Command(resume={"decision": "approved", "approval_id": reference}), cfg
        )
        texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
        assert any("not resumed" in t for t in texts), texts
    assert PAID == [], "neither an unapproved nor an unknown reference may execute anything"


def test_resuming_a_different_principals_granted_approval_is_refused(
    agent_conn: Connection,
) -> None:
    """A real, granted approval for the identical action -- but proposed by
    someone else. The principal binding refuses it, and must not consume it:
    the approval is still good for its real proposer."""
    from langgraph.types import Command

    _seed(agent_conn)
    foreign = _granted(
        agent_conn,
        "tool.send_wire",
        {"beneficiary": "acme", "amount_eur": 2400.0},
        proposed_by="someone-elses-agent",
    )
    agent = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg = {"configurable": {"thread_id": "t-foreign-principal"}}
    agent.invoke({"messages": [("user", "wire acme")]}, cfg)

    result = agent.invoke(
        Command(resume={"decision": "approved", "approval_id": str(foreign)}), cfg
    )
    assert PAID == [], "an approval proposed by a different principal must not execute"
    texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
    assert any("different agent" in t for t in texts), texts
    state = agent_conn.execute("SELECT state FROM approvals WHERE id=?", (foreign,)).fetchone()[0]
    assert state == "approved", "a principal mismatch must not consume the approval"


def test_resuming_a_granted_approval_for_different_arguments_is_refused(
    agent_conn: Connection,
) -> None:
    """Granted, same proposer, same action_type -- a smaller amount. The human
    saw different params; this reference must not authorise the real call."""
    from langgraph.types import Command

    _seed(agent_conn)
    mismatched = _granted(
        agent_conn,
        "tool.send_wire",
        {"beneficiary": "acme", "amount_eur": 1.0},
        proposed_by="onedoor-langchain-agent",
    )
    agent = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg = {"configurable": {"thread_id": "t-arg-mismatch"}}
    agent.invoke({"messages": [("user", "wire acme")]}, cfg)

    result = agent.invoke(
        Command(resume={"decision": "approved", "approval_id": str(mismatched)}), cfg
    )
    assert PAID == [], "an approval for different arguments must not release this call"
    texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
    assert any("does not match" in t for t in texts), texts
    state = agent_conn.execute("SELECT state FROM approvals WHERE id=?", (mismatched,)).fetchone()[
        0
    ]
    assert state == "approved", "an action mismatch must not consume the approval"


def test_a_resume_values_extra_keys_are_ignored(agent_conn: Connection) -> None:
    """A former credential shape, a claimed decision name -- anything beside
    `approval_id` is noise. The result depends only on the id."""
    from langgraph.types import Command

    _seed(agent_conn)
    agent = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg = {"configurable": {"thread_id": "t-extra-keys"}}
    paused = agent.invoke({"messages": [("user", "wire acme")]}, cfg)
    aid = paused["__interrupt__"][0].value["approval_id"]
    with tx(agent_conn):
        approvals.cas_approve(agent_conn, aid, "operator", now_utc())

    agent.invoke(
        Command(
            resume={
                "decision": "approved",
                "approval_id": str(aid),
                "approver_key": "ops-key",
                "approver": "head-of-finance",
            }
        ),
        cfg,
    )
    assert PAID == [2400.0], "extra keys must not change the outcome of a valid reference"


@pytest.mark.parametrize(
    "resume_value",
    [
        "declined",
        {"decision": "approved"},
        {"decision": "approved", "approval_id": 123},
        {"decision": "approved", "approval_id": "not-a-number"},
        {"decision": "approved", "approval_id": "12.5"},
        {"decision": "approved", "approval_id": "-1"},
    ],
    ids=["bare-string", "no-id", "int-not-str", "non-digit", "decimal", "signed"],
)
def test_a_missing_or_malformed_reference_is_refused(
    agent_conn: Connection, resume_value: object
) -> None:
    from langgraph.types import Command

    _seed(agent_conn)
    agent = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg = {"configurable": {"thread_id": "t-malformed"}}
    paused = agent.invoke({"messages": [("user", "wire acme")]}, cfg)
    aid = paused["__interrupt__"][0].value["approval_id"]
    with tx(agent_conn):
        approvals.cas_approve(agent_conn, aid, "operator", now_utc())

    result = agent.invoke(Command(resume=resume_value), cfg)
    assert PAID == [], f"a malformed reference ({resume_value!r}) must not execute anything"
    texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
    assert any("no approval reference was given" in t for t in texts), texts


def test_a_second_resume_with_the_same_reference_is_refused(agent_conn: Connection) -> None:
    """Single-use, demonstrated across two separate graph threads presenting
    the identical granted reference -- exactly one of them may execute."""
    from langgraph.types import Command

    _seed(agent_conn)
    granted = _granted(
        agent_conn,
        "tool.send_wire",
        {"beneficiary": "acme", "amount_eur": 2400.0},
        proposed_by="onedoor-langchain-agent",
    )

    first = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg_a = {"configurable": {"thread_id": "t-use-1"}}
    first.invoke({"messages": [("user", "wire acme")]}, cfg_a)
    first.invoke(Command(resume={"decision": "approved", "approval_id": str(granted)}), cfg_a)
    assert PAID == [2400.0], "the first presentation must execute"

    second = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg_b = {"configurable": {"thread_id": "t-use-2"}}
    second.invoke({"messages": [("user", "wire acme")]}, cfg_b)
    result = second.invoke(
        Command(resume={"decision": "approved", "approval_id": str(granted)}), cfg_b
    )
    assert PAID == [2400.0], "a second presentation of the same reference must not execute again"
    texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
    assert any("already been used" in t for t in texts), texts


def test_the_kill_switch_at_resume_leaves_the_grant_unused(agent_conn: Connection) -> None:
    """Resuming re-runs `wrap_tool_call` from the top (a known, documented
    limitation): the fresh, ref-less `_decide()` call there is itself a
    Tier-3 proposal attempt, which the kill-switch-first check denies
    outright (`decision.py:859-866`) before `_proposed()` -- and so before
    `interrupt()` and the approval_ref-based call -- is ever reached. Unlike
    the MCP path (which presents a granted reference in the same call the
    switch denies, consuming it), the grant here is never presented while
    the switch is on, so it stays `approved`, not consumed."""
    from langgraph.types import Command

    _seed(agent_conn)
    agent = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg = {"configurable": {"thread_id": "t-denied"}}
    paused = agent.invoke({"messages": [("user", "wire acme")]}, cfg)
    aid = paused["__interrupt__"][0].value["approval_id"]
    with tx(agent_conn):
        approvals.cas_approve(agent_conn, aid, "operator", now_utc())
        killswitch.set_engaged(agent_conn, True, origin="operator")

    result = agent.invoke(Command(resume={"decision": "approved", "approval_id": str(aid)}), cfg)
    assert PAID == [], "a resumption the engine denies runs nothing"
    texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
    assert any(
        "kill switch is on" in t and "nothing ran" in t and "not used" in t for t in texts
    ), texts
    state = agent_conn.execute("SELECT state FROM approvals WHERE id=?", (aid,)).fetchone()[0]
    assert state == "approved", "a stop must leave the grant usable, not consume it"


def test_lifting_the_kill_switch_lets_the_same_grant_run_once(agent_conn: Connection) -> None:
    """The switch lifted, the same id runs the action exactly once.

    Each `agent.invoke(Command(resume=...), cfg)` resolves that thread's one
    pending interrupt for good, whatever the outcome -- a second resume on
    the SAME thread has nothing left to resume. So the grant's continued
    usability (the actual property under test) is shown across separate
    threads presenting the identical id, exactly as the single-use test
    does: a deny-while-engaged thread, a run-once-after-lifted thread, and a
    refused-second-use thread."""
    from langgraph.types import Command

    _seed(agent_conn)
    denying = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg_deny = {"configurable": {"thread_id": "t-lifted-deny"}}
    paused = denying.invoke({"messages": [("user", "wire acme")]}, cfg_deny)
    aid = paused["__interrupt__"][0].value["approval_id"]
    with tx(agent_conn):
        approvals.cas_approve(agent_conn, aid, "operator", now_utc())
        killswitch.set_engaged(agent_conn, True, origin="operator")
    denying.invoke(Command(resume={"decision": "approved", "approval_id": str(aid)}), cfg_deny)
    assert PAID == [], "still denied while the switch is on"
    state = agent_conn.execute("SELECT state FROM approvals WHERE id=?", (aid,)).fetchone()[0]
    assert state == "approved", "the grant survives the denial untouched"

    with tx(agent_conn):
        killswitch.set_engaged(agent_conn, False, origin="operator")
    running = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg_run = {"configurable": {"thread_id": "t-lifted-run"}}
    running.invoke({"messages": [("user", "wire acme")]}, cfg_run)
    running.invoke(Command(resume={"decision": "approved", "approval_id": str(aid)}), cfg_run)
    assert PAID == [2400.0], "the same grant runs once the switch is lifted"

    reusing = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg_reuse = {"configurable": {"thread_id": "t-lifted-reuse"}}
    reusing.invoke({"messages": [("user", "wire acme")]}, cfg_reuse)
    again = reusing.invoke(
        Command(resume={"decision": "approved", "approval_id": str(aid)}), cfg_reuse
    )
    assert PAID == [2400.0], "a second presentation after it already ran must not run it twice"
    texts = [m.content for m in again["messages"] if isinstance(m.content, str)]
    assert any("already been used" in t for t in texts), texts


def test_the_race_window_where_the_switch_consumes_the_reference(
    agent_conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The narrow window between the fresh, ref-less re-propose and the
    approval_ref-based call is timing-dependent in real deployment, not
    reachable by a plain sequential test -- so it is forced here
    deterministically: a second operator engages the switch from inside the
    second `_decide` call itself (the exact moment the reference is about to
    be presented), simulating that race without relying on actual thread
    timing. There, unlike the common case, the reference genuinely is
    presented, honored and consumed before the kill switch denies it --
    the "used up by a stop" message, distinct from the common "not used"
    one, and accurate for this path specifically."""
    from langgraph.types import Command

    import onedoor.integrations.langchain_middleware as mw

    _seed(agent_conn)
    agent = _wire_agent(agent_conn, allow_same_process_approval=True)
    cfg = {"configurable": {"thread_id": "t-race"}}
    paused = agent.invoke({"messages": [("user", "wire acme")]}, cfg)
    aid = paused["__interrupt__"][0].value["approval_id"]
    with tx(agent_conn):
        approvals.cas_approve(agent_conn, aid, "operator", now_utc())

    real_decide = mw.OneDoorMiddleware._decide

    def _decide_racing_the_switch(self, request, *, approval_ref=None):
        if approval_ref is not None:
            with tx(agent_conn):
                killswitch.set_engaged(agent_conn, True, origin="race-window")
        return real_decide(self, request, approval_ref=approval_ref)

    monkeypatch.setattr(mw.OneDoorMiddleware, "_decide", _decide_racing_the_switch)

    result = agent.invoke(Command(resume={"decision": "approved", "approval_id": str(aid)}), cfg)
    assert PAID == [], "still denied -- the switch wins even after a valid ref"
    texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
    assert any("used up by a stop" in t for t in texts), texts
    state = agent_conn.execute("SELECT state FROM approvals WHERE id=?", (aid,)).fetchone()[0]
    assert state == "consumed", "this path, unlike the common one, does consume the reference"


def test_same_process_mode_refuses_resume_without_the_opt_in(agent_conn: Connection) -> None:
    """This middleware holds a direct database connection, so there is
    no real boundary between proposing and granting unless a deployer says so
    explicitly. The default refuses resume even for a genuinely granted id."""
    from langgraph.types import Command

    _seed(agent_conn)
    agent = _wire_agent(agent_conn)  # allow_same_process_approval defaults to False
    cfg = {"configurable": {"thread_id": "t-same-process"}}
    paused = agent.invoke({"messages": [("user", "wire acme")]}, cfg)
    aid = paused["__interrupt__"][0].value["approval_id"]
    with tx(agent_conn):
        approvals.cas_approve(agent_conn, aid, "operator", now_utc())

    result = agent.invoke(Command(resume={"decision": "approved", "approval_id": str(aid)}), cfg)
    assert PAID == [], "same-process mode must refuse even a genuinely granted reference"
    texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
    assert any("process boundary" in t for t in texts), texts
    state = agent_conn.execute("SELECT state FROM approvals WHERE id=?", (aid,)).fetchone()[0]
    assert state == "approved", "the same-process refusal must not even touch the approval"


def test_interrupt_declined_does_not_execute(agent_conn: Connection) -> None:
    from langgraph.types import Command

    _seed(agent_conn)
    agent = create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[
                    _call("send_wire", {"beneficiary": "acme", "amount_eur": 2400.0}, "c1")
                ],
            ),
            AIMessage(content="declined"),
        ),
        tools=[send_wire],
        middleware=[OneDoorMiddleware(agent_conn, _config(), on_proposed="interrupt")],
        checkpointer=MemorySaver(),
    )
    cfg = {"configurable": {"thread_id": "t2"}}
    agent.invoke({"messages": [("user", "wire acme")]}, cfg)
    agent.invoke(Command(resume="declined"), cfg)
    assert PAID == []


def test_a_resume_key_with_a_float_nested_in_a_dict_or_a_list_is_held_not_crashed(
    agent_conn: Connection,
) -> None:
    """0.12.1's own fix for an exposure released in 0.12.0: `_canonical_args` guards
    only a TOP-LEVEL float. A tool call may carry a float inside a dict value (a
    structured transfer object) or inside a list value (a schedule of
    installments) -- `_canonical_args` never looks inside either, so the first
    `approvals.create()` this resume key reached used to raise `TypeError:
    floats are forbidden in canonical structures` from inside the real
    middleware, instead of holding the action for a person."""
    policy_loader.upsert(
        agent_conn,
        Policy(
            action_type="tool.nested_pay",
            tier=Tier.CONFIRM,
            dry_run=False,
            bounds=Bounds(strict_params=False),
        ),
    )
    agent = create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "nested_pay",
                        {
                            "payee": "acme",
                            "transfer": {"amount_eur": 2400.0},
                            "installments": [100.0, 50.0],
                        },
                        "c1",
                    )
                ],
            ),
            AIMessage(content="done"),
        ),
        tools=[nested_pay],
        middleware=[OneDoorMiddleware(agent_conn, _config(), on_proposed="message")],
        checkpointer=MemorySaver(),
    )
    cfg = {"configurable": {"thread_id": "t-nested"}}
    result = agent.invoke({"messages": [("user", "pay acme")]}, cfg)
    assert PAID == [], "nothing executes while a human is deciding"
    texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
    assert any("requires human approval" in t for t in texts), texts


@pytest.mark.asyncio
async def test_async_path_reaches_the_same_verdict(agent_conn: Connection) -> None:
    _seed(agent_conn)
    agent = create_agent(
        model=_model(
            AIMessage(
                content="",
                tool_calls=[_call("pay_invoice", {"invoice_id": "A1", "amount_eur": 500.0}, "c1")],
            ),
            AIMessage(content="over the limit"),
        ),
        tools=[pay_invoice],
        middleware=[OneDoorMiddleware(agent_conn, _config())],
    )
    result = await agent.ainvoke({"messages": [("user", "pay A1")]})
    assert PAID == []
    texts = [m.content for m in result["messages"] if isinstance(m.content, str)]
    assert any("bounds" in t for t in texts)
