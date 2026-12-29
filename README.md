# GIFT City Ops Assistant

A chat API for asking about four GIFT City buildings in plain English and raising work orders. It runs on a laptop CPU with a 2B open model and no hosted AI service.

**The model chooses tools and writes sentences. Python does everything that must be correct:** totals, SOP limits, team names, priorities and work-order records.

## Run it

You need Docker with at least 6 GB of memory. Internet access is needed for the first start only.

```bash
docker compose up --build
```

The first start downloads the 1.9 GB model. Wait until `model_loaded` is `true`:

```bash
curl http://localhost:8080/health
```

Ask a question, or use the test page at <http://localhost:8080/docs>:

```bash
curl -X POST http://localhost:8080/chat \
  -H "Content-Type: application/json" \
  -d '{"session_id": "s1", "message": "How much water did Tower 2 use in total on 11 December?"}'
```

Run the 10 sample queries and write `transcript.md`:

```bash
python scripts/run_queries.py
```

Check that work orders survive a restart:

```bash
docker compose restart api
curl http://localhost:8080/work-orders
```

### Without Docker

This needs Python 3.12 or later and Ollama 0.30 or later.

```bash
ollama pull qwen3.5:2b-q4_K_M
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --port 8080
```

### Tests

```bash
python -m pytest -q
```

The 83 tests take under a second. They use the real dataset and a scripted fake model, so Ollama is not needed.

### Settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `MODEL` | `qwen3.5:2b-q4_K_M` | Any Ollama model that supports tool calls |
| `OLLAMA_URL` | `http://localhost:11434` | Model server |
| `DB_PATH` | `ops.db` | SQLite file |
| `LLM_TIMEOUT` | `300` | Seconds to wait for one model reply |
| `NUM_GPU` | not set | `0` forces CPU, for measuring on a machine with a GPU |

## Architecture

```text
operator -> FastAPI -> agent loop <-> Ollama (Qwen3.5 2B)
                          |
                          +-> five tools -> dataset in memory (read-only)
                          +-> SQLite: sessions and work orders
```

| File | Purpose |
| --- | --- |
| `app/main.py` | `POST /chat`, `GET /work-orders`, `GET /health` |
| `app/agent.py` | Agent loop, prompt budget, answer checks |
| `app/llm.py` | The only file that talks to Ollama |
| `app/tools.py` | The five tools and their argument checks |
| `app/sop_rules.py` | The four SOPs as code |
| `app/store.py` | SQLite sessions and work orders |
| `app/data.py` | Loads and checks the dataset at startup |

### How a question is answered

1. The model picks one tool per step, for at most 5 steps. Python checks the call before running it. A bad call returns a short error that the model can correct.
2. Python checks the draft answer. Every number, clock time, priority, team, SOP ID and work order ID must appear in a tool result from this session.
3. The answer also must not claim something that did not happen, such as a deleted work order or a manager who was notified.
4. A draft that fails gets one retry. After that, the API returns the tool result itself.

### Work-order safety

- An order is created only if the operator's latest message is an instruction. "Should I raise a work order?" creates nothing.
- The building and the problem must come from the operator or the session, not from the model's guess.
- The SOP check runs again, and the order is refused if there is no breach.
- Python fills in priority, team and evidence, and writes the confirmation word for word.
- A unique key on building, SOP and incident start prevents duplicates.
- There is no delete or update tool.

## Model choice

Qwen3.5 2B, 4-bit (1.9B parameters, 1.9 GB download, about 2 GB in memory). It supports tool calls and is well under the 4B limit. The 4B version works out at roughly 4.6B parameters, so it may break that limit.

Measured on an Apple M4 with the GPU turned off, the 10 sample queries took 1.7 to 9.3 seconds each. All 10 answers matched values calculated from the data without a model. An older laptop will be slower.

Qwen3-4B was planned as a comparison, but has not been run.

## Context strategy

Each model call fits in 4,096 tokens:

- Only the last 3 turns are sent, as questions and answers without old tool results.
- A small facts note (building, SOP, incident, work order) keeps follow-ups such as "raise the work order" working after old turns are dropped.
- Tools return short summaries, never raw rows, and each result is capped.
- If the prompt is still too long, the oldest turn is dropped first, then the oldest tool result.
- A message over 400 characters is rejected with a 422.

The code counts 3 characters as one token. A nearly full prompt measured 3,273 real tokens including tool descriptions, which leaves room for the 400-token answer.

## Known limitations

- The checks compare values, not meaning. A real number can still be described wrongly.
- Numbers written as words, such as "four", are not checked.
- The model does not always pick the same tool on different hardware. `query_readings` therefore also reports SOP breaches, so the evidence is there if the model picks it instead of `check_sop_rules`.
- The data centre's water flow is above the night leak limit at every hour of the week, so SOP-W01 fires every night. The breach is reported with a note that it may be normal use.
- SOP limits are written in code, so a changed SOP file also needs a code change.
- Work-order requests are recognised by English patterns, so an unusual phrasing may be refused. The operator can rephrase.
- One question is answered at a time.
- There is no login, so the API must stay on a trusted network.

## With another day

- Score this model and Qwen3-4B on 30 to 50 questions.
- Read SOP limits from a structured file that operations staff can edit.
- Learn each building's normal night flow, to handle the data centre properly.
- Stream answers, so operators see text sooner.

<!-- ## Use of AI assistants

