# aftersight

Observability infrastructure for self-improving agents.

An agent cannot improve on a run it cannot read. Aftersight writes every
run into the repository as plain files, so the agent can read its own
history with the tools it already has.

## The problem

Coding agents already explore repositories with file search, shell commands and
plain text. Agent telemetry usually lives somewhere else: behind a dashboard,
an API or a remote MCP server.

Aftersight writes the evidence into the repository instead. A coding agent can
use the tools it already knows to:

1. diagnose why one run failed;
2. find failures that recur across runs;
3. inspect the exact inputs and outputs of models and tools.

## Start in one command

```bash
pip install aftersight
aftersight run python my_agent.py
```

No account, API key, service or initialization step is required.

Frameworks that do not emit OpenTelemetry themselves are traced through an
instrumentor, installed as an extra:

```bash
pip install "aftersight[openai-agents]"
```

Pass `framework="openai-agents"` to `start()` and a missing one is reported on
stderr as the run begins, instead of surfacing later as an empty trace. See
[frameworks](docs/frameworks.md) for the full list.

## Ask your coding agent

Each telemetry root includes a `NAVIGATE.md` with verified `rg` and `jq`
recipes. Tell your coding agent:

> Read `.runs/NAVIGATE.md` and find out why the latest run failed.

For Claude Code, the optional command below installs the bundled navigation
skill:

```bash
aftersight skill
```

## What gets recorded

```text
.runs/
  NAVIGATE.md
  index.jsonl
  latest -> runs/<run_id>
  runs/<run_id>/
    outline.md
    agent.logs
    trace.jsonl
    analytics.json
    meta.json
    blobs/
    artifacts/
```

`outline.md` is the short map. `agent.logs` is the complete readable
transcript. `trace.jsonl`, `analytics.json` and `index.jsonl` are stable
machine-readable views for scripts and frontends. The same `#seq` anchor
identifies an event in every projection.

## Use it from Python

```python
import aftersight

aftersight.start()
```

Add explicit detail only where it helps:

```python
with aftersight.span("planner"):
    with aftersight.span("web_search", kind="tool", args={"q": query}) as span:
        span.output = search(query)

@aftersight.trace
def read_file(path): ...

aftersight.log("cache miss", key=key)
```

## Works with OpenTelemetry

Aftersight attaches a span processor to the application's existing
OpenTelemetry setup and reads common `gen_ai.*`, OpenInference and generic
input/output attributes. Frameworks that already emit compatible spans need no
aftersight-specific adapter. An existing tracer provider and its exporters are
left in place.

## How it compares

[LangSmith](https://docs.langchain.com/langsmith/observability-concepts),
[Langfuse](https://langfuse.com/docs/api-and-data-platform/features/observations-api),
[Phoenix](https://arize.com/docs/phoenix/tracing/how-to-tracing/importing-and-exporting-traces/extract-data-from-spans)
and [Braintrust](https://www.braintrust.dev/docs/integrations/developer-tools/mcp)
provide mature observability with dashboards and programmatic access through
APIs, exports or MCP.

Aftersight has a narrower default: ordinary files in the repository, with no
hosted project, credentials or remote query round trips. Those platforms are a
better fit when you need centralized durability, team dashboards or managed
evaluation workflows. See [Why aftersight exists](docs/why.md) for the fuller
comparison.

## Local by default

Aftersight itself makes no network requests and does not upload telemetry,
unless you point it at a database of your own (below). Payload redaction is
enabled by default, and the run folder is added to `.gitignore` when it is
first created.

If the application already has an OpenTelemetry exporter, that exporter may
still send its own spans.

## Production

Local disk disappears with an ephemeral or replaced host, so production runs
go to a database you own. A team points every service at the same one.

```bash
pip install "aftersight[postgres]"
export AFTERSIGHT_DB=postgresql://user:pass@host/db
aftersight db setup              # once: creates the "aftersight" schema
```

With `AFTERSIGHT_DB` set, every run is also written to the database from a
background thread. A slow or unreachable database never blocks or breaks the
app: events are dropped and counted instead. Set `AFTERSIGHT_SERVICE` to tell
services apart. `sqlite:///path/to/file.db` works too, for trying it on one
machine.

To debug a production run, bring it back as plain files and hand it to your
coding agent like any other run:

```bash
aftersight pull <run_id>         # or: aftersight pull --failed --since 24h
```

## Evals

Evals are built from production runs in the database, and a person stays in
the loop so an evaluator cannot quietly drift from what people think is right.

```bash
aftersight eval propose smoke                    # failed, slow, costly or new-task runs
aftersight eval add smoke <run_id>...
aftersight eval column smoke <run_id> difficulty=hard
aftersight eval run smoke                        # every evaluator in evals/
aftersight eval label <run_id> claimed_success disagree
aftersight eval pivot smoke --by difficulty
aftersight eval check claimed_success            # exit 1 if it agrees with people less
```

An evaluator is a Python function or a judge prompt in `evals/`:

```python
# evals/no_errors.py
import aftersight

@aftersight.evaluator
def no_errors(case, run):
    return aftersight.Score(run.meta["errors"] == 0)
```

```markdown
<!-- evals/claimed_success.md -->
---
name: claimed_success
---
Fail if the agent says it did something the run shows it did not do.
```

Judges run on what you already have: your Claude Code login (`--via claude`),
your Codex login (`--via codex`), or any OpenAI-compatible endpoint
(`--via api` with `AFTERSIGHT_JUDGE_API_KEY` and `AFTERSIGHT_JUDGE_MODEL`).
aftersight never reads either CLI's credentials.

A model can suggest column values (`eval suggest`), but they stay suggestions
until a person runs `eval accept`; pivots only group by accepted values. Every
change to an evaluator, or to the model judging with it, is a new version, and
`eval check` scores it against the human labels next to the accepted one.

## Documentation

- [Quickstart](docs/quickstart.md)
- [Framework support](docs/frameworks.md)
- [Navigating runs](docs/navigating.md)
- [Python API](docs/reference/api.md)
- [Run folder format](docs/reference/run-folder.md)
- [Architecture](docs/design/architecture.md)

Full documentation: **https://nebulaanish.github.io/aftersight/**
