# AI data analyst agent: spec and architecture

Status, 2026-12-24: milestones M1 to M5 are built, and the app runs with Qwen3.5-4B on the laptop. It has not been evaluated yet, so there are no accuracy results.

## Summary

A user asks a question in plain English. The agent finds the right tables and business definitions, writes SQL, runs it on a real database, and returns the answer with a chart and the queries behind it. It runs locally on a small model.

It handles two kinds of request:

- **Questions** need one query. Example: "How many accounts in East Bohemia are billed after each transaction?"
- **Investigations** need several, and each step depends on the last result. Example: "What separates loans that go bad: region, or monthly payment?"

**Research question:** when does a task need an agent, and when is a fixed pipeline enough?

The project should prove two things in an interview: the agent is reliable by design, and its value is measured against simpler systems.

<!-- page: skip -->
## Worked examples

The model's steps are scripted by hand to show the design, because no model has been run yet. Search results and query results are real outputs from the merged database.

**Question:** How many accounts in East Bohemia are billed after each transaction?

1. Search (code) finds 9 tables, including `account` and `district`, and the definition `'POPLATEK PO OBRATU'` = issuance after transaction.
2. `run_query` filters on `A3 = 'East Bohemia'`. The query is valid and returns **0**, which is wrong.
3. `lookup_values` shows that the stored spelling is `east Bohemia`.
4. `submit` passes the gate. The answer is **13**.

**Investigation:** What separates loans that go bad: region, or monthly payment?

1. Search (code) finds only `loan` and `account`. The `loan` description explains the status codes: B is not paid, D is in debt.
2. `make_plan`: compare regions, compare payment sizes, decide which separates loans better.
3. `search_knowledge("region of an account")` finds `district`, and that `A3` is the region.
4. `run_query` by region: seven of eight regions lie between 8.3% and 15.8%. North Bohemia is the exception, with 1.6%.
5. `run_query` by monthly payment: 3.1%, 9.1%, 11.3% and 20.4%, rising with every step.
6. `make_chart` draws a bar chart of payment size against share of bad loans.
7. `finish`: monthly payment separates bad loans more clearly than region. This shows a link, not a cause.

**Unanswerable:** Which employees took sick leave last month?

1. Search (code) returns `posts`, `member`, `users` and `schools`. None describes employees or leave.
2. `decline`: nothing in the warehouse can answer this.
<!-- page: end -->

## Decisions

| Decision | Choice | Reason |
| --- | --- | --- |
| Main system | **Tool-using agent**, with a single call and a fixed pipeline as baselines | Shows the agent, and shows whether it is worth its cost |
| Scope | **Questions, charts and investigations.** Memory last, and only if time allows | Investigations are what make an agent necessary |
| Database | **One warehouse** made of the 11 BIRD databases | Large enough that search is necessary, and it comes with reference answers |
| Retrieval | **Keyword search first.** Add embeddings only if they find more | Keyword search already does well in my test |
| Model | **Start with Qwen3.5-4B.** Choose between 4B and 9B on the dev questions | Published tool-use scores disagree on which is better |
| Services | **Three of our own** (Agent, Retrieval, SQL) plus the model server | Each owns its own data, and only one can open the database |
| MCP | **For other apps only.** Our agent uses plain HTTP | We own both ends, so MCP between them would add a layer and gain nothing |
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
 │   │ /search /values /facts│  │ /run, hard checks   │  │
 │   └───────┬───────────────┘  └───────┬─────────────┘  │
 │           ▼                          ▼ read-only      │
 │   index.db, memory.db          warehouse.db           │
 │           ▲                          ▲                │
 │           └──────── build jobs ──────┘                │
 └───────────────────────────────────────────────────────┘
```

**One request.** The page sends `POST /ask`. The agent service asks Retrieval for tables and definitions, then alternates between the model and the tools. Every step appears on the page as it happens. The last event carries the answer, chart, rows, SQL and sources. The laptop runs a single model, so requests are handled one at a time.

| Service | API | Owns | Why it is separate |
| --- | --- | --- | --- |
| Agent | `POST /ask`, web page | Traces | Changes most often. Keeps nothing between requests, so more copies can run |
| Retrieval | `/search`, `/values`, `/facts` | `index.db`, `memory.db` | Holds everything the agent knows. Embeddings would be added only here |
| SQL | `/run` | `warehouse.db` | Security. It is the only service that can open the database, so its checks cannot be bypassed |
| Model | OpenAI-compatible chat API | Model file | Needs the graphics chip. Existing software: llama.cpp |

- **Split by data and security, not by function.** Answers, charts and traces stay in the agent service, because they own nothing separate.
- **The hard checks live with the database.** The SQL service refuses anything that is not a single, compiling, read-only `SELECT`, whoever asks.
- **Direct calls, private network.** Steps are strictly sequential, so a message queue would add delay and nothing else. Only the agent service is reachable from the browser. Retrieval and SQL have no internet access.

**MCP server (optional).** A thin adapter that lets other AI apps, such as Claude Desktop or VS Code, use the same warehouse. It exposes `search_knowledge`, `lookup_values` and `run_query`, and calls the same two services over HTTP. The safety checks still apply, because they live in the SQL service. `submit`, `make_plan`, `make_chart`, `finish` and `decline` stay private, because they control our own agent's loop.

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
| `search_knowledge` | Both | More tables and definitions |
| `lookup_values` | Both | Closest stored values and their columns |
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

## Search supplies what the question leaves out

This is the RAG part. The question does not say which tables exist, what the business terms mean, or how values are spelled.

| Index | Contents |
| --- | --- |
| Tables | 76 tables: names, columns, keys and column descriptions |
| Definitions | 495 business notes, such as "issuance after transaction means `'POPLATEK PO OBRATU'`" |
| Values | About 435,000 distinct text values from 297 columns |

The full schema is about 76,000 characters, too much to send to a small local model for every question. Search is necessary here, not decoration.

**Following foreign keys finds the missing join tables.** Share of the 498 questions where every needed table was found:

| Method | All needed tables found | Median schema sent (characters) |
| --- | --- | --- |
| Best 5 tables by keyword | 68.1% | 5,000 |
| Best 10 tables by keyword | 79.9% | 9,400 |
| **Best 5 tables, plus tables linked by foreign key** | **95.0%** | 10,500 |

The right definition is among the best 3 results for 94.8% of questions. Tables and definition are both found on the first search for about 90%.

These figures use table and column names only, and cover all 498 questions, including the test set. Final settings are chosen on dev, where the built service finds all tables for 91.9% and the definition for 93.8%. It also sends the column descriptions, which explain codes such as `B`, so the median is 12,400 characters there.

**Memory** saves facts learned from past work, such as "East Bohemia is stored as `east Bohemia`".

- Code writes a fact only after a query that used it was accepted, or when the user confirms a definition. The model cannot write free text into memory, which limits how far a mistake can spread.
- The page shows which facts were used, and the user can delete them.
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
| E3 | Keyword search with and without embeddings, on original and reworded questions | Do embeddings find more? |
| E4 | 4B against 9B, plus a SQL specialist model in A and B | Which model should be the default? |
| E5 | Reliability suite | Does the agent behave well when things go wrong? |
| E6 | Investigations: agent against a plan written once and never revised | Is adapting to results worth it on complex tasks? |
| E7 | 20 pairs of questions that share a fact, with memory on and off | Does the second question get easier? |

One larger hosted model can also run E6, to show whether the design or the small model is the limit. The benchmark data is public, so nothing private leaves the laptop.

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
| Calls between services | **httpx2**, with timeouts and one retry | Repeating any call is safe: reads change nothing, and saving a fact twice stores it once |
| Packaging | **Docker Compose** for our three services | One command starts them, on a private network |
| Model server | **llama.cpp** with Vulkan, directly on Windows | A container cannot easily use the Intel graphics |
| Model | **Qwen3.5** 4B (2.74 GB) or 9B (5.68 GB) | Apache 2.0, and small enough for this laptop |
| Model client | **OpenAI Python SDK** | A different server or a cloud model is a configuration change |
| Agent loop | **Plain Python**, no framework | Small enough to read and test in full |
| Access for other apps | **MCP Python SDK**, optional | A standard way to share the three read-only tools |
| SQL checks | **sqlglot**, plus SQLite's own compiler | One parses the statement type, the other checks names |
| Database and search | **SQLite** and its full-text search (FTS5) | The benchmark is SQLite. No servers to run |
| Web page and charts | One static page, server-sent events, **Vega-Lite** | Shows each step live. Charts are described as data, not code |
| Traces | **JSON Lines**, one trace id across all services | One request can be followed end to end |
| Quality | **pytest, ruff, GitHub Actions** | Tests need no model, so CI stays simple |

The model runs at temperature 0 with thinking off, because long reasoning is slow on this hardware. The specialist in E4 is Arctic-Text2SQL-R1-7B.

### What would change in production

| Part | Here | In production |
| --- | --- | --- |
| Agent service | One copy, one request at a time | Several copies behind a load balancer, with a queue |
| Retrieval service | FTS5 file, rebuilt by hand | A search engine, refreshed when the schema changes |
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
    systems/
      single.py        A: one call
      pipeline.py      B: fixed steps
      agent.py         C: tool-using agent, both modes
    tools.py           tool definitions, argument validation, dispatch
    gate.py            checks on every final query
    run.py             state of one request
    clients.py         calls to Retrieval, SQL and the model
    answer.py          text, number check, claims
    charts.py          chart rules and checks
    prompts.py         templates, each with a version id
    trace.py           one JSON line per step
  retrieval/
    api.py             POST /search, /values, /facts
    index.py           table, definition and value search
    memory.py          saved facts (M8, not built yet)
  sql/
    api.py             POST /run
    checker.py         one SELECT, compiles against the schema
    warehouse.py       read-only connection, allow-list, limits
  mcp_server/          three read-only tools for other AI apps
jobs/                  build the warehouse and the index
evals/                 dataset, run, faults, grade, report
sample/                small shop database for the quick start
tests/                 all tests, with a scripted fake model
compose.yaml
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
- **Memory:** a fact is saved only after an accepted query.
- **Contracts:** all three services run together with a fake model server.
- **Grader:** row order, duplicates, NULLs, column order, timeout. Every reference must score 100% against itself.

## Milestones: build first, then evaluate

| Milestone | Deliverable | Done when | Status |
| --- | --- | --- | --- |
| **M1** Data | Build jobs, Retrieval and SQL services, grader | Search recall is reported on dev, and the grader passes its self-check | Built |
| **M2** Baselines | Systems A and B, web page with charts, quick start | One command starts everything, and both pass tests with a scripted model | Built |
| **M3** Agent | System C for questions | Every rule that code enforces has a passing test | Built |
| **M4** Investigations | Plan, chart and finish tools | An investigation runs end to end with a scripted model | Built |
| **M5** MCP server (optional) | Three read-only tools for other apps | An MCP client can query the warehouse, and a write is refused | Built |
| **M6** Evaluation | Model running on this laptop, reliability suite, 30 investigations, E1 to E6 | Speed and tool use are measured first, then results are reported on dev and test | Next |
| **M7** Evidence | Failure analysis, README with results, recorded demo | Results are final, and a stranger can run the quick start | |
| **M8** Memory (optional) | Saved facts, 20 question pairs | E7 is reported | |

**The cost of this order.** If the model turns out to be too slow or weak at using tools, we learn it after the code is written. The code limits that risk: the model is a configuration setting, and systems A and B need no tool use.

### Risks

| Risk | Response |
| --- | --- |
| Too slow for several model calls per request | I found no published speed for this chip (Core Ultra 9 185H, Intel Arc). A first look with the 4B: about 16 tokens written per second, 12 to 23 seconds for a simple question on the sample shop, and 2 minutes for an investigation. The 9B left under 1 GB of memory free. If it is too slow, use a smaller model or a hosted one, which is a configuration change |
| The small model uses tools badly, or loses track in long investigations | M6 tries one investigation before the full runs. Compare 4B, 9B and one hosted model |
| Tool-use scores disagree between sizes | The 9B leads on BFCL-V4 (66.1 against 50.3) but not on TAU2-Bench (79.1 against 79.9). E4 decides on our own task |
| Definitions are easier to find than real company documents, because each was written for one question | Stated as a limitation. Reworded questions in E3 test it |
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
| Why no LangChain or vector database? | The loop is small, and keyword search with foreign keys already finds all tables for 95% of questions. Embeddings get a fair test in E3 |
| Do you use MCP? | Not inside. I own both ends, so plain HTTP is enough. I expose the read-only tools through MCP so other apps can use them, with the same checks |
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

**Not known yet:** speed on this laptop, accuracy of any system, and how well either model uses tools on this task.
