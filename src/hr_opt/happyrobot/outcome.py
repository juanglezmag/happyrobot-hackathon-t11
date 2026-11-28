"""Turn one call transcript into a scored outcome.

EUR is read from the agent's `create_order` tool call (the Twin `orders` row has no run id, so
it cannot be joined back to a call). The scorer counts the monthly fee of the order, so that is
`revenue_eur`. A call with no successful `create_order` is EUR 0.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field

ORDER_TOOL = "create_order"


class Order(BaseModel):
    plan_id: str = ""
    extra_ids: list[str] = Field(default_factory=list)
    discount_pct: float = 0.0
    setup_waived: bool = False
    final_monthly_fee: float = 0.0


class CallOutcome(BaseModel):
    buyer: str
    run_id: str = ""
    revenue_eur: float = 0.0
    order: Order | None = None
    agent_turns: int = 0
    buyer_turns: int = 0
    max_agent_sentences: int = 0
    transcript: list[dict] = Field(default_factory=list)  # compact: role + text (+ tool calls)
    error: str | None = None

    @property
    def converted(self) -> bool:
        return self.order is not None


def _args(call: dict) -> dict:
    raw = call.get("args")
    if raw is None:
        raw = (call.get("function") or {}).get("arguments")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _name(call: dict) -> str:
    return call.get("name") or (call.get("function") or {}).get("name") or ""


def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _bool(v: Any) -> bool:
    return v is True or str(v).strip().lower() in ("true", "1", "yes")


def _sentences(text: str) -> int:
    import re

    return len([s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()])


def parse_outcome(buyer: str, messages: list[dict], run_id: str = "") -> CallOutcome:
    out = CallOutcome(buyer=buyer, run_id=run_id)
    pending: dict[str, Order] = {}
    for m in messages:
        role = m.get("role")
        text = m.get("content") if isinstance(m.get("content"), str) else ""
        calls = m.get("tool_calls") or []
        if role == "assistant":
            if text.strip():
                out.agent_turns += 1
                out.max_agent_sentences = max(out.max_agent_sentences, _sentences(text))
            for c in calls:
                if _name(c) == ORDER_TOOL:
                    a = _args(c)
                    extras = a.get("extra_ids") or ""
                    if isinstance(extras, str):
                        extras = [e.strip() for e in extras.split(",") if e.strip()]
                    pending[c.get("id", str(len(pending)))] = Order(
                        plan_id=str(a.get("plan_id", "")),
                        extra_ids=list(extras),
                        discount_pct=_num(a.get("discount_pct")),
                        setup_waived=_bool(a.get("setup_waived")),
                        final_monthly_fee=_num(a.get("final_monthly_fee")),
                    )
            names = [_name(c) for c in calls]
            entry = {"role": "agent", "text": text}
            if names:
                entry["tools"] = [
                    {"name": _name(c), "args": _args(c)} for c in calls if _name(c) != "get_catalog"
                ]
            if text.strip() or entry.get("tools"):
                out.transcript.append(entry)
        elif role == "user":
            out.buyer_turns += 1
            out.transcript.append({"role": "buyer", "text": text})
        elif role == "tool" and pending:
            # A tool result after a create_order call: success means the order exists.
            ok = '"success":true' in text.replace(" ", "") or "success" in text.lower()
            if ok:
                out.order = list(pending.values())[-1]
            pending.clear()
    if out.order is None and pending:
        # Order call with no visible result: count it (the Twin write is synchronous).
        out.order = list(pending.values())[-1]
    out.revenue_eur = out.order.final_monthly_fee if out.order else 0.0
    return out
