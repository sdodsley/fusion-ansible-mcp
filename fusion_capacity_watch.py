"""
fusion_capacity_watch.py

Polls a Fusion MCP server for per-array capacity and emits a "capacity
risk" event when an array crosses a configured utilization threshold. Also
surfaces which other arrays currently have headroom, so a downstream
provisioning workflow has candidate targets without a second lookup.

IMPORTANT — corrected against the Fusion MCP Server user guide:

  * Transport is MCP over STDIO (subprocess), not a bearer-token REST API.
    See fusion_config_drift.py for the fuller explanation.
  * Capacity/inventory data (unlike performance) CAN use fleet remote
    execution: get_fleet_overview discovers fleet members through the
    configured arrays, so capacity visibility is broader than the
    performance watcher's. Fields still depend on what the fleet overview
    returns for each array.
  * There is a real, matching WRITE tool for the downstream step:
    create_placement_recommendation lets Fusion itself choose placement,
    which is a better source of truth than the headroom sort below. That
    tool (and presets_create / presets_update / workloads_deploy) is
    HIDDEN by default and must be enabled with --enable-write-tools, and
    every write is gated behind an explicit MCP elicitation approval step.
    So the candidate_targets list this plugin computes is really just a
    convenience/fallback; the Ansible side should prefer letting Fusion
    recommend placement. This remains an illustrative sketch.

Requires an MCP client library on the ansible-rulebook worker's path.

Rulebook usage:

    sources:
      - fusion_capacity_watch.main:
          server_command: "/path/to/fusion-mcp-server"
          auth_config: "/path/to/auth-config.json"
          poll_interval: 3600
          risk_threshold_pct: 85
          headroom_threshold_pct: 60

Emitted event shape:

    {
      "fusion_capacity_risk": {
        "array": "<array name>",
        "used_pct": <float>,
        "candidate_targets": ["<array name>", ...]
      }
    }
"""

import asyncio
import json

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def _call_tool_json(session: ClientSession, tool: str, arguments: dict):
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
    interval = args.get("poll_interval", 3600)
    risk_threshold = args.get("risk_threshold_pct", 85)
    headroom_threshold = args.get("headroom_threshold_pct", 60)

    server_params = StdioServerParameters(
        command=server_command,
        args=["start", "--auth-config", auth_config],
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            while True:
                try:
                    fleet = await _call_tool_json(
                        session, "get_fleet_overview", {"include_alerts": False}
                    )
                except Exception as exc:  # noqa: BLE001 - log-and-continue
                    await queue.put({"fusion_poll_error": {"error": str(exc)}})
                    await asyncio.sleep(interval)
                    continue

                arrays = fleet.get("arrays", [])

                at_risk = [
                    a for a in arrays
                    if a.get("used_pct", 0) >= risk_threshold
                ]
                candidates = [
                    a["name"] for a in arrays
                    if a.get("used_pct", 100) <= headroom_threshold
                ]
                candidates_sorted = sorted(
                    candidates,
                    key=lambda name: next(
                        a["used_pct"] for a in arrays if a["name"] == name
                    ),
                )

                for array in at_risk:
                    await queue.put({
                        "fusion_capacity_risk": {
                            "array": array["name"],
                            "used_pct": array.get("used_pct"),
                            "candidate_targets": candidates_sorted,
                        }
                    })

                await asyncio.sleep(interval)
