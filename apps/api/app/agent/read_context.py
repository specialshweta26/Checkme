"""Reduce the model's schema list during a validated connector read.

The graph keeps its normal tool registry. Only the per-call view is smaller,
and expansion can only restore tools already permitted by outer middleware.
"""

from langchain.agents.middleware import AgentMiddleware
from langchain_core.tools import StructuredTool

from app.agent import semantic_plans, tool_scope

EXPAND = "expand_read_context"
READ_TOOLS = frozenset(
    {
        "call_tool",
        "get_tool_schema",
        "search_tools",
        "inspect_result",
        "aggregate_result",
        "aggregate_connector_reads",
        "ask_user",
        "report_incomplete",
        "use_tools",
        EXPAND,
    }
)


def eligible(ctx):
    state = getattr(ctx, "routing", {}).get("semantic")
    if not state or not state.get("selected") or state.get("failed") or state.get("expanded"):
        return False
    if ctx.pending or getattr(ctx, "injections", None) or getattr(ctx, "confirmations", None):
        return False
    if state["epoch"] != ctx.routing.get("epoch", 0) or state["rev"] != semantic_plans.fingerprint(ctx):
        return False
    steps = state["plans"][state["selected"]]["steps"]
    return all(semantic_plans.allowed(ctx, step) for step in steps)


def expand_tool(ctx):
    async def expand_read_context() -> str:
        """Restore the usual authorized tools if this plan is insufficient or another capability is needed."""
        ctx.routing["semantic"]["expanded"] = True
        return "Regular tool selection restored. Continue from existing results."

    return StructuredTool.from_function(coroutine=expand_read_context, name=EXPAND)


class ReadContext(AgentMiddleware):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx

    def scoped(self, request):
        tools = list(request.tools or [])
        normal = [t for t in tools if tool_scope._tool_name(t) != EXPAND]
        state = self.ctx.routing.get("semantic")
        try:
            if eligible(self.ctx):
                steps = state["plans"][state["selected"]]["steps"]
                calls = [c.get("name") for m in request.messages for c in getattr(m, "tool_calls", None) or []]
                # Include the first request and the response after successful reads.
                # Unknown tools, retries, discovery, or missing observations restore normal scope.
                if (
                    all(name == "call_tool" for name in calls)
                    and len(calls) <= len(steps)
                    and len(calls) == len(state["seen"])
                    and all(s in steps for s in state["seen"])
                    and {"call_tool", EXPAND} <= {tool_scope._tool_name(t) for t in tools}
                ):
                    scoped = [t for t in tools if tool_scope._tool_name(t) in READ_TOOLS]
                    state["info"]["schemas_omitted"] = len(tools) - len(scoped)
                    return request.override(tools=scoped)
        except Exception:
            # Context reduction is optional. Preserve normal execution on metadata drift.
            pass
        if state:
            state["expanded"] = True
        return request.override(tools=normal)

    def wrap_model_call(self, request, handler):
        return handler(self.scoped(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self.scoped(request))
