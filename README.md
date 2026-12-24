# AI data analyst agent

Ask a question about a database in plain English. The agent finds the right tables, writes the SQL, runs it, and answers with a chart and the queries behind it. It is built for a small model that runs on a laptop, so no data has to leave the computer.

![The web page. On the left the answer, a bar chart, the SQL and the rows. On the right each step the agent took.](docs/screenshot.png)

*A real run with Qwen3.5-4B. The first query forgot to join `orders`. The database service said which tables have the missing column, and the agent corrected the query before answering.*

> **Status:** the system is built and runs with Qwen3.5-4B. Its accuracy has not been measured yet, so this page makes no claim about it. [Evaluation](#evaluation) shows what has been checked and what comes next.

## Why this project

It asks one question: **when does a task need an agent, and when is a fixed pipeline enough?** So it contains three systems that answer the same request, and the tools to compare them.

| System | How it works |
| --- | --- |
| Single call | Search, one model call, final check |
| Fixed pipeline | The same steps in the same order, with up to two repairs |
| Agent | The model picks each step. Code decides what is allowed |

There are two kinds of request:

- **Question:** one query answers it. "How many active customers live in Munich?"
- **Investigation:** several queries, where each step depends on the last result. "What separates orders that are returned: product category, or delivery time?"

## Quick start

### Without a model

You need Docker. This starts the app with a small invented shop database and **scripted replies instead of a model**, so it only knows the four example questions on the page:

```sh
docker compose --env-file .env.example -f compose.yaml -f compose.fake.yaml up --build
```

Open http://localhost:8300.

### With a local Qwen model on Windows

One command starts both the model and the app:

```powershell
winget install ggml.llamacpp
# Put Qwen3.5-4B-Q4_K_M.gguf (2.7 GB) in data\models, from
# https://huggingface.co/unsloth/Qwen3.5-4B-GGUF
.\start.ps1             # stop everything with: .\start.ps1 stop
```

### With any other model

Any server with an OpenAI-compatible chat API that supports tool calls will do, local or hosted:

```sh
cp .env.example .env    # then set the address and name of the model
docker compose up --build
```

## Use your own data

Any SQLite database works, and no code has to change.

1. Choose a name, such as `mydata`, and put one or more `.sqlite`, `.sqlite3` or `.db` files in `data/mydata/input/sources/`.
2. Set `DATASET=mydata` in `.env`.
3. Start the app as above. If it does not start, `docker compose logs prepare-data` says why.

**The model describes your data.** At the first start, it writes what every table and column means, and which other words people use for them. This takes about half a minute per table with the local 4B model, and happens only once. The text is in `data/mydata/generated/descriptions.json`. Read it when you like and correct what is wrong: your changes are used at the next start and never overwritten. Delete an entry to have it written again.

**Explain what the model cannot know.** This is optional but worth doing. Without it, the model can only guess what a code such as `A` or a term such as "active customer" means. For a database called `clinic.sqlite`:

`data/mydata/input/definitions.json` explains business terms. `source` is the file name without its ending.

```json
[{"source": "clinic", "text": "regular patient refers to patients.status = 'R'"}]
```

`data/mydata/input/descriptions/clinic/patients.csv` explains the columns of the table `patients`. It replaces what the model wrote about them:

```csv
original_column_name,column_description,value_description
status,kind of patient,"R is regular, N is new, X has left"
```

**Good to know**

- The app works on a copy, and your files are never changed. After changing them, start the app again with `.\start.ps1` or `docker compose up --build --force-recreate`. It notices the change and prepares the data again.
- Several files are merged into one database, so they cannot share a table name.
- Views and full-text indexes are left out.
- Related tables are found through foreign keys, so declare them where you can.
- The model sees example values and query results. With a hosted model, they leave your computer.
- On Linux, run `mkdir -p data/mydata/generated && chmod 777 data/mydata/generated` first, so that the container can save the descriptions there.

## How it works

```mermaid
flowchart TD
    page[Web page] -->|POST /ask| agent
    evals[Evaluation] -->|POST /ask| agent
    agent[Agent service<br/>loop, rules, answers, charts, traces] -->|chat| model[Model server]
    agent -->|search| retrieval[Retrieval service]
    agent -->|SQL| sql[SQL service]
    retrieval --> index[(index.db)]
    sql -->|read-only| warehouse[(warehouse.db)]
```

With the agent system, one question goes like this:

1. The **agent service** receives the question and asks the **retrieval service** for matching tables and business definitions.
2. The model picks a tool: search again, look up how a value is spelled, try a query, submit the final one, or decline.
3. The **SQL service** checks and runs each query. Errors go back to the model with a hint.
4. The final query passes one more check. Does each text value in its filters exist? Did any row come back? If not, the model is asked once to look again.
5. The page shows every step as it happens, then the answer, chart, SQL and rows.

A job called `prepare-data` creates both databases before the services start, and again whenever your data has changed. `warehouse.db` holds the data. `index.db` holds what the agent needs to find its way: table descriptions, definitions and the spelling of stored values.

### What makes it safe

- **The SQL service is the only one that can open the database.** It accepts one read-only `SELECT`, whoever asks, and stops it after 10 seconds. SQLite's own authorizer enforces this, not the prompt and not a text filter.
- **The model proposes, code decides.** Code handles step limits, repeated calls, invalid arguments and numbers that no result contains. Tests cover these rules.
- **No answer is better than a wrong one.** Every request ends as answered, declined or failed. The SQL behind an answer is always shown.

The [design document](docs/SPEC.md) explains the decisions, the evaluation plan and what would change in production.

## Evaluation

The benchmark is a corrected release of [BIRD Mini-Dev](https://github.com/uiuc-kang-lab/text_to_sql_benchmarks). Its 11 databases are merged into one with 75 tables, so finding the right tables is part of the task.

**Checked so far, without a model.** These show that search and the tools around the model work. They say nothing about how often the agent is right.

| Check | Command | Result |
| --- | --- | --- |
| Search finds every needed table | `python -m evals.search dev` | 91.9% of 160 questions |
| Search finds the right definition | `python -m evals.search dev` | 93.8% |
| Safety checks reject a valid query | `python -m evals.false_rejects dev` (and `test`) | 0 of 496 |
| Known answers score 100% through each system | Steps in [evals/oracle.py](evals/oracle.py) | 160 of 160, all three |

**Next:** the accuracy of all three systems on the same questions. To run it yourself, first download and build the data:

```sh
uv run python -m jobs.download_bird      # about 350 MB, 1.5 GB unpacked
uv run python -m jobs.prepare bird
```

Then set `DATASET=bird` in `.env`, start the app, and run:

```sh
uv run python -m evals.run dev --system agent --name agent
uv run python -m evals.grade runs/agent.jsonl
uv run python -m evals.report runs/agent.graded.jsonl
```

## Known limits

- SQLite only. Another database needs changes to the SQL service, the prepare job and the prompts.
- One request at a time, because a laptop runs a single model. With the 4B model, a simple question on the sample shop took between 10 and 35 seconds in the runs so far.
- Table search does not forgive typing errors. Value lookup does.
- When a query correctly returns nothing, the small model sometimes repeats it until it is stopped, instead of answering "none".
- There is no sign-in. The app accepts connections from this computer only.
- Charts need internet access, because the page loads the chart library from a public server.

## Development

Uses [uv](https://docs.astral.sh/uv/). The tests need no model and no containers.

```sh
uv sync
uv run pytest
uv run ruff check .
```

| Folder | Contents |
| --- | --- |
| `contracts/` | API models, the only code that the services share |
| `services/` | `agent`, `retrieval` and `sql` |
| `jobs/` | Build the database and the search index |
| `evals/` | Run, grade and compare the systems |
| `sample/` | The invented shop |
| `tests/` | All tests, with a scripted model |
| `docs/` | The design document |

**Traces.** Every step of every request is one JSON line: `docker compose exec agent sh -c 'cat /traces/*.jsonl'`.

**Built with** Python 3.12, FastAPI, Pydantic, SQLite, sqlglot, Vega-Lite, Docker Compose and llama.cpp. The agent loop is plain Python, without a framework.

## Data licence

The BIRD data is licensed CC BY-SA 4.0. It is downloaded by a script and never committed. The sample shop is invented.
