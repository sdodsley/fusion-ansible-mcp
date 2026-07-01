"""
fusion_performance_watch.py

Polls a Fusion MCP server for per-array / per-volume performance metrics
and emits a "hot spot" event only when latency has breached threshold for
N consecutive polls AND the home array is running hot. The consecutive-
breach requirement filters one-off spikes.

IMPORTANT — corrected against the Fusion MCP Server user guide:

  * Transport is MCP over STDIO (subprocess), not a bearer-token REST API.
    See fusion_config_drift.py for the fuller explanation.
  * Performance is the hardest case for this whole pattern. The guide is
    explicit that performance APIs do NOT support fleet remote execution
    the way inventory APIs do: you only get performance data for arrays
    that are configured DIRECTLY in auth-config.json, each with its own
    API token. So this watcher can only see the configured subset of the
    fleet, not every member get_fleet_overview can discover. That is a
    real limitation, not a detail to gloss.
  * The relevant tool is get_arrays_performance_multi_tool. Its exact
    argument and response shape is inferred here; adjust to the real
    contract. This remains an illustrative sketch, not field-tested code.

Requires an MCP client library on the ansible-rulebook worker's path.

Rulebook usage:

    sources:
      - fusion_performance_watch.main:
          server_command: "/path/to/fusion-mcp-server"
          auth_config: "/path/to/auth-config.json"
          poll_interval: 60
          latency_threshold_ms: 5.0
          consecutive_breaches_required: 3
          hot_utilization_threshold_pct: 75

Emitted event shape:

    {
      "fusion_perf_hotspot": {
        "array": "<array name>",
        "volume": "<volume name>",
        "latency_ms": <float>,
        "array_utilization_pct": <float>,
        "consecutive_breaches": <int>
      }
    }
"""

import asyncio
import json

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# In-memory breach counters, keyed by (array, volume). Resets on restart --
# acceptable, since a fresh count just means the first few polls after a
# restart won't fire, not that anything is missed permanently.
_breach_counts: dict[tuple[str, str], int] = {}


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
    interval = args.get("poll_interval", 60)
    latency_threshold = args.get("latency_threshold_ms", 5.0)
    breaches_required = args.get("consecutive_breaches_required", 3)
    hot_util_threshold = args.get("hot_utilization_threshold_pct", 75)
    window = args.get("window", "24h")

    server_params = StdioServerParameters(
        command=server_command,
        args=["start", "--auth-config", auth_config],
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            while True:
                try:
                    # NOTE: only returns data for DIRECTLY configured arrays.
                    perf = await _call_tool_json(
                        session,
                        "get_arrays_performance_multi_tool",
                        {"window": window},
                    )
                except Exception as exc:  # noqa: BLE001 - log-and-continue
                    await queue.put({"fusion_poll_error": {"error": str(exc)}})
                    await asyncio.sleep(interval)
                    continue

                utilization_by_array = {
                    a["name"]: a.get("utilization_pct", 0)
                    for a in perf.get("arrays", [])
                }

                for vol in perf.get("volumes", []):
                    key = (vol.get("array"), vol.get("volume"))
                    latency = vol.get("latency_ms", 0)

                    if latency >= latency_threshold:
                        _breach_counts[key] = _breach_counts.get(key, 0) + 1
                    else:
                        _breach_counts[key] = 0
                        continue

                    array_util = utilization_by_array.get(vol.get("array"), 0)

                    if (
                        _breach_counts[key] >= breaches_required
                        and array_util >= hot_util_threshold
                    ):
                        await queue.put({
                            "fusion_perf_hotspot": {
                                "array": vol.get("array"),
                                "volume": vol.get("volume"),
                                "latency_ms": latency,
                                "array_utilization_pct": array_util,
                                "consecutive_breaches": _breach_counts[key],
                            }
                        })
                        # Reset after firing so we don't re-emit every poll
                        # while the condition persists.
                        _breach_counts[key] = 0

                await asyncio.sleep(interval)
