# AI data analyst agent

Ask a question about a database in plain English, and get an answer with a chart and the SQL behind it.

This is a RAG system (retrieval-augmented generation) for databases. A language model knows nothing about your tables, so the system first **adds context to the database**: a model describes every table and column in plain language. For each question, it then **retrieves** the descriptions that matter, and an **agent** uses them to write SQL, run it and correct it. Everything runs on a laptop with a small model, so no data has to leave the computer.

![The web page. On the left the answer, a bar chart, the SQL and the rows. On the right each step the agent took.](docs/screenshot.png)

*A real run with Qwen3.5-4B. The first query forgot to join `orders`. The database service said which tables have the missing column, and the agent corrected the query before answering.*

> **Status:** the system is built and runs with Qwen3.5-4B. Its search has been measured: it finds everything a question needs for 94% of the test questions. How often the final answers are right has not been measured yet, so this page makes no claim about it. See [Evaluation](#evaluation).

## Why this project

It asks one question: **when does a task need an agent, and when is a fixed pipeline enough?** So it contains three systems that answer the same request, and the tools to compare them.

| System | How it works |
| --- | --- |
| Single call | Search, one model call for the SQL, final check |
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

**The model describes your data.** At the first start, it writes what every table and column means, and which other words people use for them. This takes about half a minute per table with the local 4B model, and happens only once. `docker compose logs -f prepare-data` shows how far it is. The text is in `data/mydata/generated/descriptions.json`. Read it when you like and correct what is wrong: your changes are used at the next start and never overwritten. Delete an entry to have it written again. A small model guesses wrong when a name is cryptic, so the model that answers sees each explanation of a column as "probably". Once you have checked a table, add `"checked": true` to its entry.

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

**Once, when the data is new or has changed,** a job called `prepare-data` adds the context:

```mermaid
flowchart LR
    db[(Your database)] --> copy[Copy] --> warehouse[(warehouse.db)]
    warehouse --> describe[Describe<br/>the model writes what<br/>tables and columns mean]
    people[Your own notes<br/>optional] --> index
    describe --> index[Index<br/>by words and by meaning] --> indexdb[(index.db)]
```

**For every question,** the services use it:

```mermaid
flowchart LR
    question[Question] --> retrieve[Retrieve<br/>best tables and definitions]
    retrieve --> augment[Augment<br/>add them to the prompt]
    augment --> generate[Generate<br/>the agent writes SQL]
    generate --> check[Check and run]
    check -->|error or doubt| generate
    check --> answer[Answer, chart, SQL]
```

### Retrieval

| What | How |
| --- | --- |
| Tables, by words | Full-text search (BM25) over names and descriptions. Finds exact terms |
| Tables, by meaning | Embeddings from [bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5), on the processor. Finds the table that says "average salary" when you ask about wages |
| Join tables | Foreign keys lead from the tables found to the ones that connect them |
| Definitions of business terms | By words and by meaning, like the tables |
| Stored values | Similar spelling, so that "Munich" finds `München` |

The first message holds the best four tables, two from each search, plus the tables linked to them and five definitions, three by words and two by meaning. The agent also gets the names of all other tables, and can ask for more. A database with five tables or fewer is shown in full.

There is no vector database. Even 75 tables with 800 columns and 495 definitions need fewer than 1,500 vectors, and comparing them all takes less than a millisecond.

### Services

```mermaid
flowchart TD
    page[Web page] -->|POST /ask| agent
    evals[Evaluation] -->|POST /ask| agent
    agent[Agent service<br/>loop, rules, answers, charts, traces, metrics] -->|chat| model[Model server]
    agent -->|search| retrieval[Retrieval service]
    agent -->|SQL| sql[SQL service]
    retrieval --> index[(index.db)]
    sql -->|read-only| warehouse[(warehouse.db)]
```

With the agent system, one question goes like this:

1. The **agent service** receives the question and asks the **retrieval service** for the context.
2. The model picks a tool: search again, look up how a value is spelled, try a query, submit the final one, or decline.
3. The **SQL service** checks and runs each query. Errors go back to the model with a hint.
4. The final query passes one more check. Does each text value in its filters exist? Did any row come back? If not, the model is asked once to look again.
5. The page shows every step as it happens, then the answer, chart, SQL and rows.

**Results are shortened when the model server refuses a prompt.** A long conversation can outgrow the model's context window. Then every query result in it keeps only its columns, its first 3 rows and the number of rows, and the prompt is sent once more. If the server refuses it again, the run ends as failed. The model can ask again for a result that was shortened. The report of the fixed pipeline, which holds all results of an investigation, follows the same rule. The answer, its charts and the check of its claims always use the full results. This works only with a server that refuses a prompt that is too long, with status 400, as llama.cpp does. A server that silently cuts the prompt instead does not trigger it.

### What makes it safe

- **The SQL service is the only one that can open the database.** It accepts one `SELECT`, whoever asks. The file is opened read-only, and SQLite's own authorizer refuses everything except reading the allowed tables. Neither depends on the prompt or on a text filter. A query may run for 10 seconds, but a single long built-in function can exceed that.
- **The model proposes, code decides.** Code handles step limits, repeated calls, invalid arguments and numbers that no result contains. Tests cover these rules.
- **No answer is better than a wrong one.** Every request ends as answered, declined or failed. The SQL behind an answer is always shown.

The [design document](docs/SPEC.md) explains the decisions, how the systems can be compared, and what would change in production.

## Evaluation

The benchmark is a corrected release of [BIRD Mini-Dev](https://github.com/uiuc-kang-lab/text_to_sql_benchmarks). Its 11 databases are merged into one with 75 tables, so finding the right tables is part of the task.

### Does the added context help search?

Yes. The table shows how often the first search found **everything** a question needs, which means every table and the right definition. The first version of this project searched only the names of tables and columns.

| Questions | First version | With descriptions, by words | With descriptions, by words and meaning |
| --- | --- | --- | --- |
| 160 dev questions, used to choose the settings | 137 (85.6%) | 150 (93.8%) | 147 (91.9%) |
| 67 of them in other words | 32 (47.8%) | 42 (62.7%) | 49 (73.1%) |
| **336 test questions, run once at the end** | **308 (91.7%)** | 315 (93.8%) | **317 (94.3%)** |

The test row was measured when definitions were still searched by words only. It was not measured again, because the test questions are used only once.

- **The descriptions make the difference.** Against the first version, the new search wins 11 test questions and loses 2 (p = 0.02).
- **Embeddings add little on this benchmark.** Its questions often repeat the names of tables and columns. On the original dev questions, embeddings win 4 and lose 7 against words alone. In other words, they win 9 and lose 2 (p = 0.07), which is too few to be sure. They stay because they also find tables when no word matches, as in "Who is Batman?".
- **Descriptions by the 4B model were as good for search as those by people.** With all human text about the four dev databases hidden, the result was 148 of 160, the same as with it. This was also measured with definitions searched by words only.

The local model wrote the questions in other words. Those that it only repeated, or whose meaning it changed, are left out. To repeat the measurement, run `python -m evals.search dev`, with `--reworded` after `python -m evals.reword dev`, or with `test`.

### Other checks

These show that the parts around the model work. They say nothing about how often the agent is right.

| Check | Command | Result |
| --- | --- | --- |
| Safety checks reject a valid query | `python -m evals.false_rejects dev` (and `test`) | 0 of 496 |
| Known answers score 100% through each system | Steps in [evals/oracle.py](evals/oracle.py) | 160 of 160, all three |

The accuracy of the three systems has not been measured yet. To measure it yourself, first download and build the data:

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
- The descriptions are written by a small model and can be wrong. They help to find and understand tables, and never replace what you write yourself.
- The embedding model knows English only.
- When a query correctly returns nothing, the small model sometimes repeats it until it is stopped, instead of answering "none".
- There is no sign-in. The app accepts connections from this computer only.
- Charts need internet access, because the page loads the chart library from a public server.

## Development

Uses [uv](https://docs.astral.sh/uv/). The tests need no model and no containers. Preparing data outside Docker downloads the embedding model once, about 67 MB.

```sh
uv sync
uv run pytest
uv run ruff check .
```

| Folder | Contents |
| --- | --- |
| `contracts/` | API models, the only code that the services share |
| `services/` | `agent`, `retrieval` and `sql` |
| `jobs/` | Prepare the data: copy, describe, index |
| `evals/` | Run, grade and compare the systems |
| `sample/` | The invented shop |
| `tests/` | All tests, with a scripted model |
| `docs/` | The design document |

**Metrics.** http://localhost:8300/metrics shows how requests ended since the app started, in the Prometheus text format: answered, declined, failed with the reason, or cancelled because the user left. It also shows how long the runs took and how many tokens they used. Everything is split by system, by kind of request, and by `source`, which keeps evaluation runs apart from real use. The page holds no questions and no results. The counts start at zero when the app restarts, and nothing collects them. The traces are the lasting record.

**Traces.** Every step of every request is one JSON line: `docker compose exec agent sh -c 'cat /traces/*.jsonl'`.

**Built with** Python 3.12, FastAPI, Pydantic, SQLite, sqlglot, Vega-Lite, Docker Compose and llama.cpp. The agent loop is plain Python, without a framework.

## Data licence

The BIRD data is licensed CC BY-SA 4.0. It is downloaded by a script and never committed. The sample shop is invented.
