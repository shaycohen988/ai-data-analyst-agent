# AI data analyst agent

Ask a question in plain English. The agent finds the right tables and business definitions, writes SQL, runs it on a real database, and returns the answer with a chart and the queries behind it. It is built for a small model that runs on a laptop.

The project asks one question: **when does a task need an agent, and when is a fixed pipeline enough?** So it contains three systems that answer the same request, and the tools to compare them.

| System | How it works |
| --- | --- |
| Single call | Search, one model call, final check |
| Fixed pipeline | The same steps in the same order, with up to two repairs |
| Agent | The model picks each step. Code decides what is allowed |

> **Status:** the system is built and runs with Qwen3.5-4B on a laptop. It has not been evaluated yet, so there are no accuracy results.

## Quick start

You need Docker. This starts everything with a small invented shop database and **scripted replies instead of a model**, so it only knows the four example questions:

```sh
docker compose --env-file .env.example -f compose.yaml -f compose.fake.yaml up --build
```

Open http://localhost:8300.

To use a real model, point the project at any server with an OpenAI-compatible chat API that supports tool calls, such as llama.cpp:

```sh
cp .env.example .env    # then set the address and name of the model
docker compose up --build
```

**On Windows with a local Qwen model**, one command starts both the model and the app:

```powershell
winget install ggml.llamacpp
# Put Qwen3.5-4B-Q4_K_M.gguf (2.7 GB) in data\models, from
# https://huggingface.co/unsloth/Qwen3.5-4B-GGUF
.\start.ps1             # stop everything with: .\start.ps1 stop
```

## Architecture

```mermaid
flowchart TD
    page[Web page] -->|POST /ask| agent
    evals[Evaluation] -->|POST /ask| agent
    apps[Other AI apps] -->|MCP| mcp
    agent[Agent service<br/>loop, rules, answers, charts, traces] -->|chat| model[Model server]
    agent -->|search| retrieval[Retrieval service]
    agent -->|SQL| sql[SQL service]
    mcp[MCP server, optional] --> retrieval
    mcp --> sql
    retrieval --> index[(index.db)]
    sql -->|read-only| warehouse[(warehouse.db)]
```

- **The SQL service is the only one that can open the database.** It accepts one read-only `SELECT`, whoever asks. SQLite's authorizer enforces this, not the prompt and not a text filter.
- **The model proposes, code decides.** Step limits, repeated calls, invalid arguments and unsupported numbers are handled by code. Each rule has a test.
- **No answer is better than a wrong one.** Every request ends as answered, declined or failed. The SQL is always shown.

The [design document](docs/SPEC.md) explains the decisions, the evaluation plan and the limits.

## Development

Uses [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run pytest           # no model and no containers needed
uv run ruff check .
```

| Folder | Contents |
| --- | --- |
| `contracts/` | API models, the only code that the services share |
| `services/` | `agent`, `retrieval`, `sql` and the optional `mcp_server` |
| `jobs/` | Build the database and the search index |
| `evals/` | Run, grade and compare the systems |
| `sample/` | The invented shop |

**Other AI apps** can use the database through MCP: run `docker compose --profile mcp up` and connect to `http://localhost:8301/mcp`.

**Traces.** Every step of every request is one JSON line: `docker compose exec agent sh -c 'cat /traces/*.jsonl'`.

## Evaluation

The benchmark is a corrected release of [BIRD Mini-Dev](https://github.com/uiuc-kang-lab/text_to_sql_benchmarks) (CC BY-SA 4.0). Its 11 databases are merged into one warehouse with 76 tables, so finding the right tables is part of the task. The data is downloaded, never committed.

```sh
uv run python -m jobs.download_bird      # about 350 MB, 1.5 GB unpacked
uv run python -m jobs.build bird
DATASET=bird docker compose up -d        # the first start takes a few minutes

uv run python -m evals.run dev --system agent --name agent
uv run python -m evals.grade runs/agent.jsonl
uv run python -m evals.report runs/agent.graded.jsonl
```

These checks need no model:

| Check | Command | Result |
| --- | --- | --- |
| Search finds every needed table | `python -m evals.search dev` | 91.9% of 160 questions |
| Search finds the right definition | `python -m evals.search dev` | 93.8% |
| Safety checks reject a valid query | `python -m evals.false_rejects dev` (and `test`) | 0 of 496 |
| Known answers score 100% through each system | `python -m evals.oracle` | 160 of 160, all three |
