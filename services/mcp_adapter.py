"""Turns registered write operations into MCP tools. Not wired into mcp_server.py yet: there are no production
write operations until a feature (journal, plan, nutrition) registers one.

    tool_list, tools = build_tools(service, operations, transport="mcp-stdio")

Every normal operation becomes one tool that takes its own fields plus an idempotency_key. High-impact operations
become a propose tool (the tool name) and share one `confirm_change` tool. Tools are annotated honestly
(readOnlyHint false; destructiveHint true for high-impact), and errors come back as ValueError so mcp_server.py shows
the model a clear message instead of a crash.
"""

from .errors import WriteError
from .validation import to_json_schema

CONFIRM_TOOL = "confirm_change"


def _wrap(call):
    def run(arguments):
        try:
            return call(arguments or {})
        except WriteError as error:
            raise ValueError(f"{error} ({error.code})")
    return run


def build_tools(service, operations, transport="mcp-stdio"):
    """`transport` is a name, or a function returning the name (so the server can decide at call time)."""
    resolve = transport if callable(transport) else (lambda: transport)
    tool_list, tools = [], {}
    any_high = False
    for op in operations:
        schema = to_json_schema(op.schema)
        if op.high_impact:
            any_high = True
            description = (f"{op.description or op.name} HIGH IMPACT: this only proposes the change and returns a preview and a one-time "
                           f"confirm_token. Show the user, and call confirm_change only after they agree.")
            def call(arguments, op=op):
                return service.propose(op.name, arguments, service.transport_actor(resolve()))
        else:
            schema["properties"]["idempotency_key"] = {"type": "string", "minLength": 8, "maxLength": 64,
                                                       "description": "Unique per logical request; reuse the same key when retrying"}
            schema["required"] = list(schema["required"]) + ["idempotency_key"]
            description = op.description or op.name
            def call(arguments, op=op):
                arguments = dict(arguments)
                key = arguments.pop("idempotency_key", None)
                return service.execute(op.name, arguments, key, service.transport_actor(resolve()))
        tool_name = op.tool_name or op.name.replace(".", "_")
        tool_list.append({"name": tool_name, "title": op.name, "description": description, "inputSchema": schema,
                          "annotations": {"readOnlyHint": False, "destructiveHint": op.high_impact, "idempotentHint": not op.high_impact,
                                          "openWorldHint": False}})
        tools[tool_name] = _wrap(call)
    if any_high:
        tool_list.append({"name": CONFIRM_TOOL, "title": "Confirm a proposed change",
                          "description": "Apply a change that was proposed earlier. Needs the proposal_id and confirm_token from the proposal, and the user's agreement.",
                          "inputSchema": {"type": "object", "additionalProperties": False,
                                          "properties": {"proposal_id": {"type": "string"}, "confirm_token": {"type": "string"}},
                                          "required": ["proposal_id", "confirm_token"]},
                          "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False}})
        tools[CONFIRM_TOOL] = _wrap(lambda a: service.confirm(a.get("proposal_id"), a.get("confirm_token"), service.transport_actor(resolve())))
    return tool_list, tools
