# Fusion MCP → Ansible: Event-Driven Automation Thought Experiment

> **This is a thought experiment, not a working product.**
> None of the code here has been deployed or tested against a real Fusion
> fleet. It exists to make a design conversation concrete, and every file
> flags its own assumptions and gaps. Read it as a sketch of *what it would
> take* to wire read-only storage telemetry into an automation platform —
> not as something to point at a production environment as-is.

## What this is

A set of illustrative [Event-Driven Ansible](https://www.redhat.com/en/technologies/management/ansible/event-driven-ansible)
(EDA) artifacts exploring one question: **could telemetry from the
[Everpure Fusion MCP server](https://github.com/PureStorage-OpenConnect/fusion-mcp-server)
be used to trigger action through Ansible Automation Platform?**

Fusion MCP is read-only and insight-first: it gives an AI agent structured
answers about fleet status, workloads, performance, configuration, and
topology. Ansible Automation Platform is the opposite — it's how something
actually gets *done*. This repo sketches the loop between them:

```
Fusion MCP (read-only telemetry)
  → EDA source plugin polls on an interval
    → rulebook evaluates against policy
      → AAP job/workflow template acts
        → result logged / notified
```

The accompanying write-up walks through the reasoning, the three scenarios,
and where each one lands on the automation-vs-human-oversight spectrum:
[`fusion-mcp-ansible-thought-experiment.md`](./fusion-mcp-ansible-thought-experiment.md).

## Repository contents

| File | What it is |
| --- | --- |
| `fusion_config_drift.py` | EDA source plugin: polls fleet config, emits an event per field that drifts from a baseline |
| `fusion_config_drift_rulebook.yml` | Rulebook: auto-remediates NTP/DNS/LDAP drift, notify-only for SafeMode |
| `fusion_performance_watch.py` | EDA source plugin: polls performance, emits an event on sustained latency hot spots |
| `fusion_rebalance_rulebook.yml` | Rulebook: throttled per-array response to a hot spot (see caveat below) |
| `fusion_capacity_watch.py` | EDA source plugin: polls capacity, emits a risk event with candidate target arrays |
| `fusion_capacity_rulebook.yml` | Rulebook: routes a capacity risk to an approval-gated AAP workflow |
| `fusion-mcp-ansible-thought-experiment.md` | The full write-up this code accompanies |

## The three scenarios, and why they differ

Each scenario polls a different Fusion MCP signal and lands on a different
level of human oversight — which turned out to be the more interesting
finding than the plumbing.

1. **Config drift** — compare per-array settings against a baseline.
   NTP/DNS/LDAP auto-remediate (idempotent, low blast-radius); SafeMode is
   notify-only, because that setting exists precisely to resist unauthorized
   change and should never be auto-corrected.

2. **Performance hot spot** — sustained latency on a volume whose array is
   also running hot. **Caveat:** there is no non-disruptive live-workload-move
   primitive exposed as an Ansible module or a Fusion MCP write tool today,
   so the honest form of this rulebook is *detect and alert a human*, not
   *auto-move*. The rulebook points at an alert template accordingly.

3. **Capacity risk** — an array nearing a utilization threshold. Because
   capacity decisions carry cost/licensing implications, this one routes
   through an AAP **workflow** with a manual approval node rather than
   firing straight through.

## How the connection actually works

This is the part most worth reading before you assume anything about the
code, because the first draft of it got the transport model wrong.

- **Fusion MCP speaks MCP over STDIO.** It is launched as a subprocess
  (`fusion-mcp-server start --auth-config <path>`) and the client talks to
  it over stdin/stdout. There is **no bearer-token REST endpoint to poll.**
  (An HTTP/SSE mode on `localhost:8080/mcp` exists but is documented as a
  local debugging transport.)
- **MCP is request/response**, so polling is not a native capability. The
  source plugins here bolt it on by holding an MCP client session open and
  calling a read-only tool on an interval. That request/response-is-not-
  built-for-polling reality is a core theme of the write-up.
- The plugins call **real Fusion MCP tool names** (`get_fleet_overview`,
  `get_arrays_performance_multi_tool`). The exact **arguments and response
  shapes are still inferred** — the user guide names the tools but doesn't
  publish full schemas. This is the load-bearing unknown to verify against a
  running server.

## Confirmed facts vs. open unknowns

Grounded in the
[Fusion MCP Server user guide](https://github.com/PureStorage-OpenConnect/fusion-mcp-server/blob/main/docs/USER_GUIDE.md):

**Confirmed**
- Transport is STDIO subprocess; write tools are hidden unless
  `--enable-write-tools` is set, and each write is gated behind an explicit
  approval step (MCP elicitation where the agent supports it).
- Performance data does **not** use fleet remote execution — you only get
  metrics for arrays configured directly with their own tokens. The
  performance watcher inherently sees a subset of the fleet.
- Capacity/inventory data **can** use fleet remote execution via
  `get_fleet_overview`, so capacity visibility is broader.
- A real placement-recommendation write tool exists
  (`create_placement_recommendation`), alongside `presets_create`,
  `presets_update`, and `workloads_deploy`.
- Fusion MCP already ships a built-in read-only configuration-audit
  capability — so the drift-*detection* half of scenario 1 partly reinvents
  something the platform does natively. The contribution here is the
  autonomous *trigger*, not the detection.

**Open unknowns**
- Exact request/response shapes for each MCP tool.
- Whether any public API exposes a callable rebalance / live-move action.

## Requirements (if you were to actually try this)

- [ansible-rulebook](https://ansible.readthedocs.io/projects/rulebook/) and
  Ansible Automation Platform (for the job/workflow templates the rulebooks
  reference by name).
- An MCP client library on the rulebook worker's Python path (the source
  plugins assume the `mcp` package's `ClientSession` / `stdio_client`).
- The `fusion-mcp-server` binary and a generated `auth-config.json`
  (see the Fusion MCP user guide's setup section).
- The [`everpure.flasharray`](https://galaxy.ansible.com/) Ansible
  collection for the remediation playbooks the rulebooks would call — its
  Fusion `context` parameter is what lets one connection address any array
  in the fleet.

The job/workflow templates referenced by name (`Fusion - Reapply NTP DNS
Baseline`, `Workflow - Capacity Provisioning Request`, etc.) are
placeholders — the actual narrowly-scoped playbooks are left as an exercise,
by design.

## A note on safety and scope

The whole design deliberately keeps three dials as low as each task allows:
**capability** (which model reasons about the telemetry), **autonomy** (how
much a component can do unattended), and **cost**. Nothing here should be
read as an endorsement of granting an agent broad, unattended write access
to a storage fleet. The guardrails — read-only polling, tightly-scoped job
templates, throttles, and human approval gates for anything cost-bearing —
are the point, not an afterthought.

## Status

Illustrative / exploratory. Issues and discussion welcome; "this would
break because X" feedback is the most useful kind.

## License

_No license specified yet — add one before treating any of this as reusable._
