"""MCP connections (SPEC-19 commits 4 to 6, architecture section 19).

- `transport`: talk to one MCP server over streamable HTTP, with a timeout on every call.
- `registry`: connections, discovered tool descriptions pinned by hash, per-client grants.
- `gateway`: discovery for admins, and allow-listed, pinned, bounded tool calls for actions.
- `rpc`: serves the API's "discover tools" request over a RabbitMQ request/reply queue.

Descriptions and results from an MCP server are untrusted data (rule 14): they are stored and
shown to an admin, never passed to a model unreviewed, and never followed as instructions.
"""
