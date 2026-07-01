"""
fusion_config_drift.py

Custom ansible-rulebook event source that periodically asks a Fusion MCP
server for cross-array configuration data and emits one event per field
that diverges from a supplied baseline.

IMPORTANT — how this connects (corrected against the Fusion MCP Server
user guide):

  * Fusion MCP Server speaks MCP over STDIO by default. It is launched as
    a subprocess ("fusion-mcp-server start --auth-config <path>") and the
    client talks to it over stdin/stdout using the MCP protocol. There is
    NO bearer-token REST surface to poll. (An HTTP/SSE mode on
    localhost:8080/mcp exists, but the guide describes it as a local
    debugging transport, not a production API.)
  * Because MCP is request/response, "polling" is not a native capability.
    This plugin bolts polling on by opening an MCP session and calling a
    read-only tool on an interval. That is exactly the request/response-
    is-not-ideal-for-polling caveat the accompanying blog post describes.

  * Config audit is arguably better served by the server's OWN built-in
    'config' prompt plus fetch_tool + endpoint documentation, which do
    read-only cross-array configuration comparison natively. This plugin
    is the "I want it as an autonomous EDA trigger" version of that same
    idea, and is illustrative rather than field-tested. The exact fields
    exposed (ntp/dns/ldap/safemode) depend on the whitelisted GET
    endpoints embedded in the server — ask the agent "List the whitelisted
    endpoints embedded in the server" to see what is actually available.

Requires an MCP client library (e.g. the `mcp` Python package) on the
ansible-rulebook worker's Python path.

Rulebook usage:

    sources:
      - fusion_config_drift.main:
          server_command: "/path/to/fusion-mcp-server"
          auth_config: "/path/to/auth-config.json"
          poll_interval: 120
          fields: [ntp_servers, dns_servers, ldap_host, safemode]
          baseline:
            ntp_servers: ["10.10.0.1", "10.10.0.2"]
            dns_servers: ["10.10.0.53"]
            ldap_host: "ldap.corp.everpuredata.com"
            safemode: "enabled"

Emitted event shape:

    {
      "fusion_drift": {
        "array": "<array name>",
        "field": "<config field>",
        "actual": <current value>,
        "expected": <baseline value>
      }
    }
"""

import asyncio
import json

# The MCP client entrypoints below follow the standard `mcp` Python
# package. If your installed client exposes a different surface, adjust
# the session/stdio_client calls accordingly -- the tool names and the
# request/response loop are the parts that matter.
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def _normalize(value):
    """Sort lists so set-valued fields (ntp/dns servers) don't false-
    positive on ordering differences returned by the API."""
    if isinstance(value, list):
        return sorted(value)
    return value


async def _call_tool_json(session: ClientSession, tool: str, arguments: dict):
    """Call an MCP tool and parse the first text content block as JSON.

    Fusion MCP tools return structured results as text content; the exact
    envelope may vary, so this is defensive about shape.
    """
    result = await session.call_tool(tool, arguments=arguments)
    for block in getattr(result, "content", []):
        text = getattr(block, "text", None)
        if text:
            try:
                return json.loads(text)
            except (ValueError, TypeError):
                continue
    return {}


async def main(queue: asyncio.Queue, args: dict) -> None:
    server_command = args["server_command"]
    auth_config = args["auth_config"]
    baseline = args["baseline"]
    fields = args.get("fields", list(baseline.keys()))
    interval = args.get("poll_interval", 120)

    server_params = StdioServerParameters(
        command=server_command,
        args=["start", "--auth-config", auth_config],
    )

    # Hold one long-lived MCP session open and re-query it on each cycle,
    # rather than spawning the server subprocess every poll.
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            while True:
                try:
                    # get_fleet_overview discovers fleet members through the
                    # configured arrays and returns inventory/config data.
                    fleet = await _call_tool_json(
                        session, "get_fleet_overview", {"include_alerts": False}
                    )
                except Exception as exc:  # noqa: BLE001 - log-and-continue
                    await queue.put({"fusion_poll_error": {"error": str(exc)}})
                    await asyncio.sleep(interval)
                    continue

                for array in fleet.get("arrays", []):
                    array_name = array.get("name", "unknown")
                    for field in fields:
                        actual = _normalize(array.get(field))
                        expected = _normalize(baseline.get(field))
                        if expected is not None and actual != expected:
                            await queue.put({
                                "fusion_drift": {
                                    "array": array_name,
                                    "field": field,
                                    "actual": array.get(field),
                                    "expected": baseline.get(field),
                                }
                            })

                await asyncio.sleep(interval)
