# AI data analyst agent: spec and architecture

Status, 2026-12-25: milestones M1 to M5 are built, and the app runs with Qwen3.5-4B on the laptop. Search has been measured. The accuracy of the answers has not, so there are no accuracy results.

## Summary

A user asks a question in plain English and gets an answer with a chart and the queries behind it. It runs locally on a small model.

This is a RAG system for databases. When the data is prepared, a model describes every table and column, and code makes the descriptions searchable by words and by meaning. For each question, the system retrieves the tables and business definitions that matter and adds them to the prompt. An agent then writes SQL, runs it on the real database and corrects it.

It handles two kinds of request:

- **Questions** need one query. Example: "How many accounts in East Bohemia are billed after each transaction?"
- **Investigations** need several, and each step depends on the last result. Example: "What separates loans that go bad: region, or monthly payment?"

**Research question:** when does a task need an agent, and when is a fixed pipeline enough?

The project should prove two things in an interview: the agent is reliable by design, and its value is measured against simpler systems.

<!-- page: skip -->
## Worked examples

The model's steps are scripted by hand to show the design. Search results and query results are real outputs from the merged database.

**Question:** How many accounts in East Bohemia are billed after each transaction?

1. Search (code) finds 7 tables, including `account` and `district`, and the definition `'POPLATEK PO OBRATU'` = issuance after transaction.
2. `run_query` filters on `A3 = 'East Bohemia'`. The query is valid and returns **0**, which is wrong.
3. `find_values` shows that the stored spelling is `east Bohemia`.
4. `submit` passes the gate. The answer is **13**.

**Investigation:** What separates loans that go bad: region, or monthly payment?

1. Search (code) finds `loan`, `account` and four others, but not `district`, which holds the regions. The `loan` description explains the status codes: B is not paid, D is in debt.
2. `make_plan`: compare regions, compare payment sizes, decide which separates loans better.
3. `find_tables("region of an account")` finds `district`, and that `A3` is the region.
4. `run_query` by region: seven of eight regions lie between 8.3% and 15.8%. North Bohemia is the exception, with 1.6%.
5. `run_query` by monthly payment: 3.1%, 9.1%, 11.3% and 20.4%, rising with every step.
6. `make_chart` draws a bar chart of payment size against share of bad loans.
7. `finish`: monthly payment separates bad loans more clearly than region. This shows a link, not a cause.

**Unanswerable:** Which employees took sick leave last month?

1. Search (code) returns what comes closest: `yearmonth`, `posts`, `loan` and `Patient`. None describes employees or leave.
2. `decline`: nothing in the warehouse can answer this.
<!-- page: end -->

## Decisions

| Decision | Choice | Reason |
| --- | --- | --- |
| Main system | **Tool-using agent**, with a single call and a fixed pipeline as baselines | Shows the agent, and shows whether it is worth its cost |
| Scope | **Questions, charts and investigations.** Memory last, and only if time allows | Investigations are what make an agent necessary |
| Database | **One warehouse** made of the 11 BIRD databases | Large enough that search is necessary, and it comes with reference answers |
| Context | **The model describes the data once**, when it is prepared. People can correct it, and their own text always wins | Names alone say little, and nobody has written descriptions for most databases |
| Retrieval | **By words and by meaning**, with places of its own for each | Words find exact terms, embeddings find other wording. One merged ranking found less |
| Model | **Start with Qwen3.5-4B.** Choose between 4B and 9B on the dev questions | Published tool-use scores disagree on which is better |
| Services | **Three of our own** (Agent, Retrieval, SQL) plus the model server | Each owns its own data, and only one can open the database |
| MCP | **Not used** | Our agent uses plain HTTP. We own both ends, so MCP between them would add a layer and gain nothing |
| Order of work | **Build first, evaluate after** | The model check comes once the code is ready. The risk is stated under Milestones |

**Not included:** changing data, databases other than SQLite, multi-turn conversation, user accounts, multiple agents, and fine-tuning.

## System overview

```diagram-services
        Web page (answers, charts, live steps)      Evaluation
                      │ POST /ask                      │
 ┌─ Docker Compose ───▼────────────────────────────────▼─┐
 │   ┌── Agent service ───────────────────────────────┐  │  chat   ┌─ Model ─────┐
 │   │ agent loop, rules, answers, charts, traces     │──┼────────►│ llama.cpp   │
 │   └───────┬──────────────────────────┬─────────────┘  │         │ Qwen3.5     │
 │           ▼ search                   ▼ SQL            │         │ on Windows  │
 │   ┌── Retrieval ──────────┐  ┌── SQL ──────────────┐  │         └─────────────┘
 │   │ /search, /values      │  │ /run, hard checks   │  │
 │   └───────┬───────────────┘  └───────┬─────────────┘  │
 │           ▼                          ▼ read-only      │
 │   index.db                     warehouse.db           │
 │           ▲                          ▲                │
 │           └─────── prepare job ──────┘                │
 │                copy, describe, index                  │
 └───────────────────────────────────────────────────────┘
```

**One request.** The page sends `POST /ask`. The agent service asks Retrieval for tables and definitions, then alternates between the model and the tools. Every step appears on the page as it happens. The last event carries the answer, chart, rows, SQL and sources. The laptop runs a single model, so requests are handled one at a time.

| Service | API | Owns | Why it is separate |
| --- | --- | --- | --- |
| Agent | `POST /ask`, web page | Traces | Changes most often. Keeps nothing between requests, so more copies can run |
| Retrieval | `/search`, `/values` | `index.db` | Holds everything the agent knows, and is the only one that needs the embedding model |
| SQL | `/run` | `warehouse.db` | Security. It is the only service that can open the database, so its checks cannot be bypassed |
| Model | OpenAI-compatible chat API | Model file | Needs the graphics chip. Existing software: llama.cpp |

- **Split by data and security, not by function.** Answers, charts and traces stay in the agent service, because they own nothing separate.
- **The hard checks live with the database.** The SQL service refuses anything that is not a single, compiling, read-only `SELECT`, whoever asks.
- **Direct calls, private network.** Steps are strictly sequential, so a message queue would add delay and nothing else. Only the agent service is reachable from the browser. Retrieval and SQL have no internet access.
- **A job, not a service, prepares the data.** It runs before the services start, does only what has changed, and exits. It asks the model for descriptions but never runs SQL that a model wrote.

**Planned for M8:** Retrieval also gets `/facts` and its own `memory.db`.

**What the split costs.** More to start, network failures between parts, and harder debugging. For one user on a laptop, a single app would be enough. The split is worth showing because the SQL boundary is a real security gain, and because each service can be stopped to test recovery.

## Agent flow: the model chooses the route, code decides what is allowed

```diagram-flow
 request ─► Search (code) ─► Agent (model picks each step) ◄──► Tools
                                │  ▲
                         submit │  │ rejected, with the reason
                                ▼  │
                              Gate (code) ─► Run query ─► Answer: text, chart, SQL
```

| Tool | Used in | Returns |
| --- | --- | --- |
| `find_tables` | Both | More tables and definitions |
| `find_values` | Both | Closest stored values and their columns |
| `run_query` | Both | First rows, or the exact error with a suggested name |
| `decline` | Both | Ends with an explanation |
| `submit` | Questions | Accepted, or rejected with the reason |
| `make_plan` | Investigations | The plan, which stays visible and can be revised |
| `make_chart` | Investigations | Accepted, or the reason the chart does not fit the data |
| `finish` | Investigations | Accepted, or the claims that lack support |

A question uses 5 tools and an investigation 7, because small models choose worse from long lists. The user picks the mode on the page.

### Rules that code enforces

| Rule | Prevents |
| --- | --- |
| Every final query passes the gate | Unchecked answers |
| At most 8 steps for a question, 20 for an investigation | Endless loops |
| A repeated call gets one warning, then the run ends | Getting stuck |
| Tool arguments are validated | Malformed calls crashing the run |
| Read-only database with an allow-list | Changed or leaked data |
| 10 seconds and 100 rows per query | Runaway queries |
| Every claim in an investigation names the query behind it | Unsupported conclusions |
| Every step is recorded | Failures nobody can explain |

**The gate** checks that the text is exactly one `SELECT`, that it compiles against the real schema, and that text values in its filters exist. The SQL service enforces the first two. The third gives one warning with the closest match, because some columns are not indexed. An empty result also gives one warning.

**Text in the database is untrusted.** A stored value could contain instructions aimed at the model. Every tool the model can call only reads, so the worst outcome is a wrong answer, not a damaged database.

## Answers and charts

Each request ends as **answered**, **declined** (the data cannot answer it) or **failed** (no reliable query was found). A failure is stated plainly and never hidden behind a guess.

**Invented numbers are caught.** The table and chart come directly from the database. The model writes only the text, and code checks that every number in it appears in the result, in its SQL, or in the question. A question falls back to a fixed template. An investigation returns the claim to the model once, then removes it.

**Code picks the chart** from the shape of the result:

| Result | Shown as |
| --- | --- |
| One number | Large number |
| Category and number | Bar chart |
| Date and number | Line chart |
| Two numbers per row | Scatter plot |
| Anything else, or more than 20 categories | Table only |

In an investigation the agent chooses the chart type and columns with `make_chart`, and code checks the choice. The model never writes chart code. The browser draws charts with Vega-Lite, and the table and SQL stay visible below.

Charts matter most in investigations. Of the 496 usable reference results, 334 have a single row and 123 have 2 to 50 rows.

## RAG: context for the database, then context for the question

The question does not say which tables exist, what the business terms mean, or how values are spelled. A database does not say it either: names such as `A11` or `disp` explain nothing. So the system adds context twice.

```diagram-rag
 once, when data changes     Copy ──► Describe (model) ──► Index (words, meaning)
                                                                  │
 for every question          Question ──► Retrieve ◄──────────────┘
                                             │ 4 tables, 5 definitions, all names
                                             ▼
                                          Augment ──► Generate (agent) ──► Check and run
```

### Preparing the data

1. **Copy** all sources into one warehouse.
2. **Describe.** The model writes one or two sentences on each table and one on each column that nobody has explained, plus other words that people use for them. Code adds what it can say for certain: ranges, missing values and examples.
3. **Index** names, descriptions, definitions and stored values.

- **What people write always wins.** The model fills gaps only. Its text is one readable file, and corrections in it are never overwritten.
- **Guesses are marked as guesses.** The 4B model called a column with betting odds "shots on target". The model that answers reads "probably:" in front of such text until a person has checked the table.
- **The other words are used for search only,** because a wrong synonym would mislead the model that answers.
- **It works without the model too.** Then the index holds names and examples, and the next start tries again.

| Index | Contents for the benchmark |
| --- | --- |
| Tables | 75 tables: names, columns, keys, facts and descriptions. 948 vectors |
| Definitions | 495 business notes, such as "issuance after transaction means `'POPLATEK PO OBRATU'`" |
| Values | About 435,000 distinct text values from 296 columns |

### Finding the right context

The full schema with its descriptions is about 125,000 characters, too much to send to a small local model for every question. Search is necessary here, not decoration.

- **Words and meaning each fill two of the four places.** Merging both into one ranking lost tables that only one of them finds. "Who is Batman?" shares no word with any table, and only the vectors lead to `superhero`.
- **Foreign keys add the join tables,** which rarely share words or meaning with the question. In an early test on all questions, they raised the share with every needed table from 68% to 95%.
- **Definitions are found by words only.** Vectors found fewer of the right ones.
- **The names of all tables are always sent** to the agent. They are short, and they stop it from declining when the first search missed something.
- **Five tables or fewer are sent in full,** because choosing could only go wrong.

**Result.** Share of questions where the first search found everything: every needed table and the right definition. The first version searched names only and sent 5 tables and 3 definitions.

| Questions | First version | Words | Meaning | Both |
| --- | --- | --- | --- | --- |
| 160 dev questions | 85.6% | 93.8% | 91.9% | 92.5% |
| 67 dev questions in other words | 47.8% | 62.7% | 65.7% | **67.2%** |
| 336 test questions, run once | 91.7% | 93.8% | 94.0% | **94.3%** |

- **The descriptions make the difference.** Both searches together beat the first version on test by 11 questions to 2 (p = 0.02), and on reworded questions by 13 to 0.
- **Embeddings are a small gain that this data cannot prove.** On reworded questions they win 4 and lose 1 against words alone. I had decided beforehand to keep them unless they found over 2 points less there. They also need less text: about 13,800 characters on test, against 17,200 for words alone.
- **Generated descriptions were as good for search as human ones.** With all human text about the four dev databases hidden, both searches together again found 148 of 160. Words alone fell from 150 to 142.
- **Limits.** The local model reworded the questions. 78 of 160 stayed too similar and 15 changed their meaning, so both groups were left out. These figures are about search, not about correct answers.

**Memory is planned (M8) and not built yet.** It will save facts learned from past work, such as "East Bohemia is stored as `east Bohemia`".

- Code will write a fact only after a query that used it was accepted, or when the user confirms a definition. The model cannot write free text into memory, which limits how far a mistake can spread.
- The page will show which facts were used, and the user can delete them.
- Memory is off in every experiment except E7, so that questions do not influence each other.

## Evaluation: is the agent worth it?

| Step | A: single call | B: fixed pipeline | C: agent |
| --- | --- | --- | --- |
| First search | Yes | Yes | Yes |
| Check, trial run, repair | No | Always, up to 2 repairs | When the model chooses |
| Value lookup | No | Always, by code | When the model chooses |
| Search again | No | No | Yes |
| Final gate | Yes | Yes | Yes |

B and C have the same information available. So A against B shows what feedback is worth, and **B against C shows what autonomy is worth**.

**My expectation:** B holds up on single questions, because a fixed order suits small models. C wins on investigations, because the path depends on the results. Either outcome answers the research question.

### Data

- **Questions:** 498 from the corrected release of BIRD Mini-Dev (Arcwise-Plat). An audit found annotation errors in 52.8% of the first release, and these are the auditors' corrections. The 2026 official release is too hard to be useful here: a 35B model scores 21.2%.
- **Database:** I merged all 11 BIRD databases into one 1.1 GB file to test the idea. 496 of 498 reference queries return the same result as on the original. The other 2 (numbers 518 and 701) do not finish within 60 seconds on either, so they are excluded.
- **Split by source database:** 160 dev questions from superhero, student_club, financial and california_schools, and 336 test questions from the other seven. Settings are tuned on dev only. Test runs once per final configuration.
- **Investigations:** 30 handwritten tasks. Each has a final answer that code can check and a list of facts a good analysis must find.

BIRD normally gives the model the right database and note for each question. Here the system must find both, so scores are not comparable with the public leaderboard. Only the "perfect context" setting of E1 is.

### Experiments

| Name | Comparison | Question it answers |
| --- | --- | --- |
| E1 | Perfect context, our search, search without definitions | Are wrong answers caused by search or by SQL writing? |
| E2 | Systems A, B and C on questions | Is autonomy worth its cost on simple tasks? |
| E3 (done) | Search by words, by meaning and both, on original and reworded questions, with human and generated descriptions | Do embeddings and generated descriptions find more? |
| E4 | 4B against 9B, plus a SQL specialist model in A and B | Which model should be the default? |
| E5 | Reliability suite | Does the agent behave well when things go wrong? |
| E6 | Investigations: agent against a plan written once and never revised | Is adapting to results worth it on complex tasks? |
| E7 | 20 pairs of questions that share a fact, with memory on and off | Does the second question get easier? |

One larger hosted model can also run E6, to show whether the design or the small model is the limit. The benchmark data is public, so nothing private leaves the laptop.

E3 is reported under [Finding the right context](#finding-the-right-context). The others are part of M6, and E7 of M8.

### Metrics

**Primary for questions: execution accuracy.** Compare the result rows with the reference rows using BIRD's rule: same set of rows, ignoring order and duplicates. Every question also counts as **correct, wrong, or no answer**. A confident wrong answer is worse than none.

**Primary for investigations:** share with the correct final answer. Then share of required facts found, and claims removed for lack of support.

| Area | Metrics |
| --- | --- |
| Search | All needed tables found, right definition found |
| Tool use | Invalid calls, steps per request, runs that hit the step limit |
| Cost | Median and p95 time, tokens, model calls per request |
| Charts | Hand review of every E6 chart: right type, right columns, supports the conclusion |

**Failure analysis.** Label 50 wrong dev answers by hand: search miss, wrong join, wrong column, wrong value, wrong aggregation, wrong output columns, or faulty reference.

### What the numbers can and cannot show

- 95% intervals on every accuracy figure. At 45% accuracy on the test set, that is roughly 40% to 50%.
- Systems are compared with McNemar's exact test, because they answer the same questions.
- **The test set reliably detects only differences of about 5 to 7 points.** Smaller ones are reported as inconclusive.
- The 30 investigations and 20 memory pairs show only large differences.

Grading is separate from generation, so a grading fix never requires rerunning the model. Each run records the model name, prompt version, settings, dataset checksum and git commit. The model file hash and llama.cpp build are added in M6.

**The evaluation itself is checked.** A stand-in model that returns every reference query scores 100% on dev through all three systems. So the services, the runner and the grader lose no correct answers, and the safety checks raise no false alarm.

## Reliability is tested, not claimed

This suite is part of M6 and has not run yet.

| Test | Method | Measure |
| --- | --- | --- |
| Consistency | 50 dev questions, 5 runs each at temperature 0.7 | Share correct in all 5 runs |
| Rewording | The same 50 questions, 3 phrasings each | Share correct in all 3 |
| Fault recovery | Stop or delay the Retrieval or SQL service during a run | Accuracy compared with a clean run |
| Unanswerable | Remove one database from the warehouse and index, then ask its questions | Share declined |
| Over-caution | Normal questions | Share declined by mistake |

Removing a database creates unanswerable questions with known answers at no labelling cost. A sample is checked by hand in case another database can answer one.

**When a part fails:**

| Failure | Behaviour |
| --- | --- |
| The user closes the page | The run ends after the current step, so the next user is not blocked |
| Invalid tool call | The error goes back to the model and uses one step |
| Retrieval down at the first search | `failed`: search is unavailable. The model is not asked to guess |
| Retrieval down later | Reported to the model. The run continues |
| SQL service down | `failed`. An unchecked query is never presented as an answer |
| Model server down | `failed` for a user. An evaluation run stops and can resume |
| Step limit reached | `failed`, with the trace |

## Safety and ethics

- **Wrong answers that look right** are the main danger, because people act on them. The SQL, sources and row counts are always shown, and the agent can decline.
- **Links are not causes.** Investigation text must describe what the data shows, not claim why it happens.
- **Private data.** Results can contain personal details. Here the data is public. A real deployment needs per-user permissions in the database, not in the prompt.
- **Traces store questions and results.** They stay on the laptop. A real deployment needs a deletion period.
- **Limited powers.** The model cannot change data, reach the internet, or run code.

## Tech stack

| Layer | Choice | Why |
| --- | --- | --- |
| Language | **Python 3.12**, managed by uv | SQLite safety settings need 3.12 |
| Service APIs | **FastAPI**, JSON over HTTP | Simple to call, test and document |
| API contracts | **Pydantic** models in one shared package | Both sides of a call use the same definition |
| Calls between services | **httpx2**, with timeouts and one retry | Repeating any call is safe, because every call only reads |
| Packaging | **Docker Compose** for our three services | One command starts them, on a private network |
| Model server | **llama.cpp** with Vulkan, directly on Windows | A container cannot easily use the Intel graphics |
| Model | **Qwen3.5** 4B (2.74 GB) or 9B (5.68 GB) | Apache 2.0, and small enough for this laptop |
| Model client | **OpenAI Python SDK** | A different server or a cloud model is a configuration change |
| Agent loop | **Plain Python**, no framework | Small enough to read and test in full |
| SQL checks | **sqlglot**, plus SQLite's own compiler | One parses the statement type, the other checks names |
| Database and search | **SQLite** and its full-text search (FTS5) | The benchmark is SQLite. No servers to run |
| Embeddings | **bge-small-en-v1.5** with ONNX Runtime, on the processor. Vectors are kept in `index.db` | 67 MB, 15 to 30 ms per question, and the graphics chip stays free. Fewer than 1,000 vectors need no vector database |
| Web page and charts | One static page, server-sent events, **Vega-Lite** | Shows each step live. Charts are described as data, not code |
| Traces | **JSON Lines**, one trace id across all services | One request can be followed end to end |
| Quality | **pytest, ruff, GitHub Actions** | Tests need no model, so CI stays simple |

The model runs at temperature 0 with thinking off, because long reasoning is slow on this hardware. The specialist in E4 is Arctic-Text2SQL-R1-7B.

### What would change in production

| Part | Here | In production |
| --- | --- | --- |
| Agent service | One copy, one request at a time | Several copies behind a load balancer, with a queue |
| Retrieval service | One file with FTS5 and vectors, rebuilt at the next start after a change | A search engine with vector search, refreshed when the schema changes |
| Descriptions | Written by a 4B model, correcting them is optional | A larger model, and an owner for each table who approves the text |
| SQL service | SQLite file | PostgreSQL or a cloud warehouse, with a read-only role per user |
| Model service | llama.cpp on a laptop | vLLM on a GPU server, or a hosted model |
| Access | Local machine only | Sign-in, service credentials, and table and row permissions |
| Operations | Docker Compose, local trace files | Kubernetes or similar, central tracing, alerts on failure and decline rates |

## Code layout and quick start

```text
contracts/             shared Pydantic models for every API
services/
  agent/
    api.py             POST /ask (streams steps), web page
    static/index.html  the web page itself
    systems/
      single.py        A: one call
      pipeline.py      B: fixed steps
      agent.py         C: tool-using agent, both modes
      common.py        first search and answer, shared by all three
    tools.py           tool definitions, argument validation, dispatch
    gate.py            checks on every final query
    run.py             state of one request
    clients.py         calls to Retrieval, SQL and the model
    answer.py          text, number check, claims
    charts.py          chart rules and checks
    prompts.py         every text the model reads, with one version id
    trace.py           one JSON line per step
  retrieval/
    api.py             POST /search, /values
    index.py           table, definition and value search
    embed.py           text to vectors
    model_files.py     downloads and checks the embedding model
    text.py            text rules shared by building and searching
  sql/
    api.py             POST /run
    checker.py         one SELECT, compiles against the schema
    warehouse.py       read-only connection, allow-list, limits
jobs/
  prepare.py           copy, describe, index: only what has changed
  warehouse.py         merges the source files
  describe.py          the model explains tables and columns
  facts.py             what code can say for certain about a table
  index.py             builds index.db
  download_bird.py     fetches the benchmark
evals/
  dataset.py           the questions and the dev/test split
  run.py               asks the questions and records the answers
  grade.py             compares results with the reference
  report.py            compares runs
  statistics.py        intervals and McNemar's test
  search.py            measures search on its own (E3)
  reword.py            says the questions in other words
  oracle.py            known answers, must score 100%
  false_rejects.py     valid queries that the checks refuse
  model_check.py       speed and tool calls of a model
sample/                small shop database for the quick start
tests/                 all tests, with a scripted fake model
compose.yaml           all containers, compose.fake.yaml adds a scripted model
start.ps1              starts the model and the app on Windows
```

Services share only `contracts` and never import each other's code. The evaluation calls the agent service over HTTP, exactly like the web page. Reference answers are never mounted into any service.

**Quick start.** The repository includes a small shop database made for this project, and works with any OpenAI-compatible model. A stranger needs neither the 1.1 GB warehouse nor this laptop's hardware:

```text
cp .env.example .env     # model address, name and key
docker compose up        # starts with the sample database
```

To see the page without any model, `compose.fake.yaml` adds a scripted one that replies to the example questions.

**Tests** run without a model:

- **SQL service:** writes, `ATTACH`, several statements and slow queries are refused, even when called directly. Two known traps are covered: SQLite accepts a misspelled column in double quotes by default, and `EXPLAIN DELETE` compiles.
- **Agent rules**, with a scripted fake model: step limit, repeated call, invalid arguments, service failure, rejected submit, unsupported claim, decline.
- **Charts:** each result shape gets the right chart.
- **Preparing data:** only what has changed is done again, and text from people always wins.
- **Search:** words and meaning each keep their own places, and foreign keys add the join tables.
- **Contracts:** all three services run together with a fake model server.
- **Grader:** row order, duplicates, NULLs, column order, timeout. Every reference must score 100% against itself.

## Milestones: build first, then evaluate

| Milestone | Deliverable | Done when | Status |
| --- | --- | --- | --- |
| **M1** Data | Build jobs, Retrieval and SQL services, grader | Search recall is reported on dev, and the grader passes its self-check | Built |
| **M2** Baselines | Systems A and B, web page with charts, quick start | One command starts everything, and both pass tests with a scripted model | Built |
| **M3** Agent | System C for questions | Every rule that code enforces has a passing test | Built |
| **M4** Investigations | Plan, chart and finish tools | An investigation runs end to end with a scripted model | Built |
| **M5** Context | AI descriptions, search by meaning, list of all tables | The new search is compared with the old one on dev and test | Built |
| **M6** Evaluation | Reliability suite, 30 investigations, E1, E2 and E4 to E6 | Speed and tool use are measured first, then results are reported on dev and test | Next |
| **M7** Evidence | Failure analysis, README with results, recorded demo | Results are final, and a stranger can run the quick start | |
| **M8** Memory (optional) | Saved facts, 20 question pairs | E7 is reported | |

**The cost of this order.** If the model turns out to be too slow or weak at using tools, we learn it after the code is written. The code limits that risk: the model is a configuration setting, and systems A and B need no tool use.

### Risks

| Risk | Response |
| --- | --- |
| Too slow for several model calls per request | I found no published speed for this chip (Core Ultra 9 185H, Intel Arc). A first look with the 4B: about 16 tokens written per second, 10 to 35 seconds for a simple question on the sample shop, and 2 minutes for an investigation. The 9B left under 1 GB of memory free. If it is too slow, use a smaller model or a hosted one, which is a configuration change |
| The small model uses tools badly, or loses track in long investigations | M6 tries one investigation before the full runs. Compare 4B, 9B and one hosted model |
| Tool-use scores disagree between sizes | The 9B leads on BFCL-V4 (66.1 against 50.3) but not on TAU2-Bench (79.1 against 79.9). E4 decides on our own task |
| Definitions are easier to find than real company documents, because each was written for one question | Stated as a limitation. Reworded questions in E3 test it |
| A generated description is wrong and misleads the model that answers | Marked as a guess until a person has checked it. E3 compares generated with human descriptions |
| Value lookup and memory add little on the benchmark | With the right note, only 17 of 498 questions need a looked-up value. Hence the separate pairs in E7 |
| The model saw BIRD during training | Cannot be ruled out. The handwritten investigations are new to it |
| Database reads are slow from a Windows folder inside Docker | Keep the database files in a Docker volume |
| Dataset licence (CC BY-SA 4.0) | Downloaded by script, never committed |

## How it plays in an interview

**Two-minute demo**

1. Ask the East Bohemia question. The first query is valid and returns 0. The agent finds the real spelling and returns 13.
2. Start the loan investigation. Watch it plan, search again, compare two explanations and draw a chart.
3. Ask about sick leave. It declines.
4. Show the results table: A, B and C side by side.

**Questions to expect,** with the answers to give once the results exist:

| Question | Short answer |
| --- | --- |
| Why an agent and not a pipeline? | I built both and measured them. The pipeline is the baseline, and investigations are where the path cannot be fixed in advance |
| Why microservices for a laptop project? | A single app would do. I split where data ownership or security required it, and stopped at three |
| How do you know an answer is right? | Reference answers for 496 questions, three outcomes instead of one score, and 50 failures read by hand |
| What stops it from doing damage? | One service owns the database, opens it read-only, and refuses anything but a single `SELECT` |
| How does the RAG part work? | Context is added twice: a model describes the database once, and search picks what each question needs. Exact words and meaning are searched separately, because merging them lost tables |
| Why no LangChain or vector database? | The loop is small, and comparing fewer than 1,000 vectors takes under a millisecond. A vector database would be one more thing to run |
| Can the generated descriptions be wrong? | Yes, and some are. They are marked as guesses, people can correct them, and their own text always wins |
| Do you use MCP? | No. I own both ends, so plain HTTP is enough. The three read-only tools could be offered through MCP later, with the same checks, because those live in the SQL service |
| Why not several agents? | Each role adds a slow model call. I would add one only if the failure analysis pointed to it |
| What would you change at scale? | Swap one service at a time: a real warehouse, a GPU model server, and more agent copies |

## Related work and sources

| Work | What it shows | How this project uses it |
| --- | --- | --- |
| [DIN-SQL](https://arxiv.org/abs/2304.11015) | Splitting the task and self-correction with a large model | The idea behind system B |
| [LitE-SQL](https://arxiv.org/abs/2510.09014) | Schema search plus correction from execution errors, with a light trained model | Same two ideas, without training |
| [SHARE](https://arxiv.org/abs/2506.00391) | Three small models that correct SQL | Evidence that small models can help here |
| [Open models on BIRD, by size and technique](https://arxiv.org/abs/2606.29733) | Repair gave the only consistent gain. Table selection and voting gave none | Repair is in B and C, voting is out. Our schema does not fit in a prompt, so search is still needed |
| [Audit of annotation errors](https://arxiv.org/abs/2601.08778) | 52.8% of the first Mini-Dev release has errors | We use its [corrected questions](https://github.com/uiuc-kang-lab/text_to_sql_benchmarks) |

This is a starting list, not a full literature review.

**Other sources:** [BIRD Mini-Dev 2026](https://huggingface.co/datasets/birdsql/bird_mini_dev), [Qwen3.5-4B](https://huggingface.co/Qwen/Qwen3.5-4B), [Qwen3.5-9B](https://huggingface.co/Qwen/Qwen3.5-9B), [Arctic-Text2SQL-R1-7B](https://huggingface.co/Snowflake/Arctic-Text2SQL-R1-7B), [llama.cpp server](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md), and the [CS 329Z project guide](https://cs329z.stanford.edu/project.html), used as a quality bar.

**Measured on this machine:** search recall, rejected reference queries (0 of 496), schema size, merged database checks, value index size, result shapes, the worked examples, and statistical power.

**Not known yet:** speed on the benchmark, accuracy of any system, and how well either model uses tools on this task.
