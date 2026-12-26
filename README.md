# AI data analyst agent

Ask a question about a database in plain English, and get an answer with a chart and the SQL behind it. It runs on a laptop with a small local model.

This is a RAG system (retrieval-augmented generation) for databases. A model first describes every table and column in plain language. For each question, the system retrieves the descriptions that matter, and an agent uses them to write SQL, run it and correct it.

## Architecture

```mermaid
flowchart TD
    page[Web page] -->|question| agent[Agent service]
    agent <-->|chat| model[Model server]
    agent -->|search| retrieval[Retrieval service]
    agent -->|SQL| sql[SQL service]
    retrieval --> index[(index.db)]
    sql -->|read-only| warehouse[(warehouse.db)]
    prepare[Prepare job] --> index
    prepare --> warehouse
    prepare -->|describe| model
    files[(Your SQLite files)] --> prepare
```

- **Prepare job:** copies your files into one database, lets the model describe it, and indexes the descriptions by words and by meaning. It runs at every start and does only what has changed.
- **Retrieval service:** finds the tables, business terms and stored values that fit the question.
- **Agent service:** the model picks each step, such as search, try a query, submit or decline. Code sets the limits and checks the answer.
- **SQL service:** the only service that can open the database. It opens it read-only and accepts nothing but a single `SELECT`.

A single model call and a fixed pipeline are included as simpler systems to compare the agent with. The [design document](docs/SPEC.md) has the details.

## Quick start

You need Docker. The app opens at http://localhost:8300.

**Demo without a model.** A small sample shop, with scripted replies to the example questions on the page:

```sh
docker compose --env-file .env.example -f compose.yaml -f compose.fake.yaml up --build
```

**Local model on Windows.** Download `Qwen3.5-4B-Q4_K_M.gguf` (2.7 GB) from [Hugging Face](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF) into `data\models`, then:

```powershell
winget install ggml.llamacpp
.\start.ps1             # stop everything with: .\start.ps1 stop
```

**Any other model.** Any server with an OpenAI-compatible chat API that supports tool calls:

```sh
cp .env.example .env    # then set the address and name of the model
docker compose up --build
```

## Use your own data

1. Put one or more `.sqlite`, `.sqlite3` or `.db` files in `data/mydata/input/sources/`. They cannot share a table name.
2. Set `DATASET=mydata` in `.env`.
3. On Linux, run `mkdir -p data/mydata/generated && chmod 777 data/mydata/generated`.
4. Start the app. The first start takes about half a minute per table with the local model.

Your files are never changed. With a hosted model, example values and query results leave your computer.

**Improve the descriptions (optional).** The model's text is in `data/mydata/generated/descriptions.json`. Your corrections there are never overwritten. Add `"checked": true` to a table once its text is right.

You can also explain what the model cannot know. For a file called `clinic.sqlite`, business terms go in `data/mydata/input/definitions.json`:

```json
[{"source": "clinic", "text": "regular patient refers to patients.status = 'R'"}]
```

The columns of its table `patients` go in `data/mydata/input/descriptions/clinic/patients.csv`:

```csv
original_column_name,column_description,value_description
status,kind of patient,"R is regular, N is new, X has left"
```

After any change, start the app again with `.\start.ps1` or `docker compose up --build --force-recreate`.

## Evaluation

The benchmark is a [corrected release of BIRD Mini-Dev](https://github.com/uiuc-kang-lab/text_to_sql_benchmarks), with its 11 databases merged into one. The first search finds every table and definition a question needs for 94% of the 336 test questions. **How often the final answers are right has been measured only on 80 dev questions, which is too few to say which system is better.**

To measure it yourself, prepare the data:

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

## Limits

- SQLite only, and one request at a time.
- Search by meaning works for English only.
- When the correct result is empty, the 4B model sometimes repeats the query until it is stopped.
- There is no sign-in. The app accepts connections from this computer only.
- Charts need internet access to load the chart library.

## Development

Uses [uv](https://docs.astral.sh/uv/). The tests need no model and no containers.

```sh
uv sync
uv run pytest
uv run ruff check .
```

## Data licence

The BIRD data is licensed CC BY-SA 4.0. It is downloaded by a script and never committed.
