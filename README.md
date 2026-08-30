# Skylark Drones — Monday.com Business Intelligence Agent

A conversational agent that answers founder-level BI questions ("How's our
pipeline looking for energy sector this quarter?") by querying live data
from two monday.com boards — **Work Orders** and **Deals** — cleaning it
on the fly, and reasoning over it via Groq.

## Architecture

```
┌─────────────┐        ┌──────────────────┐        ┌────────────────────┐
│  Streamlit  │  chat  │      agent.py     │  GraphQL│    monday.com      │
│   app.py    │◄──────►│  (BIAgent class)  │◄───────►│  Work Orders board │
│  (chat UI)  │        │                   │        │  Deals board        │
└─────────────┘        │  - loads & caches │        └────────────────────┘
                        │    board data     │
                        │  - hands cleaned  │        ┌────────────────────┐
                        │    DataFrames to  │  API   │     Groq API       │
                        │    the model via a│◄──────►│ (Llama/GPT-OSS via │
                        │    run_query tool │        │  Groq, tool use)   │
                        └─────────┬─────────┘        └────────────────────┘
                                  │
                        ┌─────────▼─────────┐
                        │   data_utils.py    │
                        │  cleans/normalizes │
                        │  dates, currency,  │
                        │  sector/status text│
                        └────────────────────┘
```

**Flow:** `app.py` (Streamlit) collects the user's message → `agent.py`
fetches fresh data from monday.com (`monday_client.py`, cached 5 min per
session) → `data_utils.py` normalizes messy fields into `*_clean` columns
→ the model (via Groq's API) is given the conversation plus a `run_query`
tool that executes pandas code against the cleaned DataFrames → it computes
real numbers, reasons across both boards, and returns a founder-readable
answer.

**Why "text-to-pandas via tool use" instead of hand-coded query handlers?**
Founder questions are open-ended and unpredictable ("how's pipeline for
energy this quarter", "which sectors have stalled work orders", "compare
Q2 vs Q3 close rate"...). Rather than writing a query handler per question
type, the model writes the pandas code itself against a documented schema.
This generalizes to questions we didn't anticipate, which matters more
here than in a fixed-dashboard use case. The trade-off (arbitrary code
execution) is mitigated by running in a restricted builtins sandbox with
no file/network access — see Decision Log for more on this trade-off.

## Tech stack

| Layer | Choice | Why |
|---|---|---|
| UI | Streamlit | Fastest way to a testable, hosted, conversational UI within a 6h budget |
| Data source | monday.com GraphQL API (`monday_client.py`) | Direct API per assignment spec; no SDK dependency, full control over pagination |
| Data cleaning | pandas + `dateutil` (`data_utils.py`) | Standard, transparent, easy to extend the alias maps as new messy formats show up |
| Reasoning / NLU | Groq API (`openai/gpt-oss-120b` by default), OpenAI-style tool-use loop | Free/low-cost, very fast inference; handles ambiguous founder language, cross-board joins, and clarifying questions without per-query hand-coding |
| Hosting | Streamlit Community Cloud (free) | Zero-infra, shareable link, matches "testable without local setup" requirement |

**Note on the model:** the default (`GROQ_MODEL` env var, defaults to
`openai/gpt-oss-120b`) is whichever tool-use-capable model is currently
live on your Groq account — Groq deprecates/renames models over time, so
if you hit a `model_not_found` error, run
`python -c "from groq import Groq; [print(m.id) for m in Groq().models.list().data]"`
to see what's currently available and set `GROQ_MODEL` accordingly.

## Setup

### 1. Import the source files into monday.com as two boards

The real files are in `sample_data/` (`Deal_funnel_Data.xlsx`,
`Work_Order_Tracker_Data.xlsx`). Both were inspected directly, so the
instructions below reflect their actual (messy) structure, not guesses.

1. In monday.com: **+ New Board → Import from Excel/CSV** (do this twice,
   once per file).
2. **Deal_funnel_Data.xlsx → name the board "Deals".** Its header row is
   the normal first row, so import should auto-detect it. Columns:
   `Deal Name`, `Owner code`, `Client Code`, `Deal Status` (Open/On
   Hold/Dead/Won), `Close Date (A)`, `Closure Probability`
   (High/Medium/Low — categorical, not a %), `Masked Deal value`,
   `Tentative Close Date`, `Deal Stage` (funnel stage, see below),
   `Product deal`, `Sector/service`, `Created Date`. Suggested type
   mapping: `Deal Status`/`Deal Stage` → *Status*, `Masked Deal value` →
   *Numbers*, date columns → *Date*, `Sector/service` → *Dropdown*.
   Note: this file has 2 stray rows where a row's cells literally repeat
   the column headers (a data-entry artifact) — the app filters these
   out automatically (`_drop_junk_header_rows` in `data_utils.py`); you
   don't need to clean them before import.
3. **Work_Order_Tracker_Data.xlsx → name the board "Work Orders".**
   ⚠️ **This file's real header is on row 2, not row 1** (row 1 is
   blank). When monday.com's importer asks which row is the header,
   select row 2. Key columns: `Deal name masked`, `Customer Name Code`,
   `Sector`, `Nature of Work`, `Execution Status` (project delivery
   progress), `WO Status (billed)` (Open/Closed), `Invoice Status`,
   `Probable Start Date`, `Probable End Date`, `Amount in Rupees (Excl
   of GST) (Masked)` (primary value field), plus several other
   amount/billing columns (Incl GST, Billed Value, Collected Amount,
   Amount Receivable). Suggested type mapping: status-like columns →
   *Status*, amount columns → *Numbers*, date columns → *Date*.
4. **Useful cross-board link**: `Deal Name` (Deals) and `Deal name
   masked` (Work Orders) refer to the same entity — ~52 deals have a
   matching work order, letting the agent trace a deal through to its
   resulting project. Note these names are **not unique** on either
   board (the same client/deal name recurs across rows for repeat or
   recurring business), so the agent is explicitly instructed not to
   naively join-then-sum without aggregating first, to avoid
   double-counting — see `agent.py`'s system prompt.
5. Column matching in `data_utils.py` looks for these exact column
   titles first, falling back to keyword matching if your board ends up
   with slightly different names after import — so minor renaming won't
   break it, but preserving the names above is the safest bet.

### 2. Get your credentials

- **monday.com API token**: your avatar → *Admin* (or *Developers*) →
  *My Access Tokens* → copy the personal token.
- **Board IDs**: open each board, copy the number from the URL
  (`https://yourteam.monday.com/boards/<BOARD_ID>`).
- **Groq API key**: [console.groq.com/keys](https://console.groq.com/keys) → Create API Key.

### 3. Configure environment variables

Copy `.env.example` to `.env` and fill in the values:

```bash
cp .env.example .env
```

### 4. Run locally

```bash
python -m venv venv && source venv/bin/activate   # optional but recommended
pip install -r requirements.txt
streamlit run app.py
```

Open the local URL Streamlit prints (usually `http://localhost:8501`).

### 5. Deploy (for the hosted-link deliverable)

Easiest path — **Streamlit Community Cloud** (free):

1. Push this folder to a GitHub repo (keep `.env` out of it — it's
   already covered by `.gitignore`).
2. Go to [share.streamlit.io](https://share.streamlit.io) → **New app** →
   point it at your repo, main file `app.py`.
3. In **App settings → Secrets**, paste:
   ```toml
   MONDAY_API_KEY = "..."
   MONDAY_WORK_ORDERS_BOARD_ID = "..."
   MONDAY_DEALS_BOARD_ID = "..."
   GROQ_API_KEY = "..."
   ```
4. Deploy. You'll get a public `*.streamlit.app` link — that's your
   hosted prototype link for the submission form.

(Render, Railway, or Fly.io work too if you'd rather not use Streamlit
Cloud — same env vars, start command `streamlit run app.py --server.port $PORT --server.address 0.0.0.0`.)

## Using the agent

- Ask anything conversationally: *"How's our pipeline looking for the
  energy sector this quarter?"*, *"Which work orders are overdue?"*,
  *"What's our win rate this year vs last?"*
- Click **🔄 Refresh from monday.com** in the sidebar to force a live
  refetch (data is otherwise cached 5 minutes per session for speed).
- Click **📝 Generate update** to produce a leadership-ready markdown
  summary (pipeline health, sector performance, ops status, data quality
  flags) — see Decision Log for how this was interpreted.
- Expand **Data quality report** in the sidebar to see missing-data
  percentages per field before trusting a number.

## Known limitations / not implemented

- No write-back to monday.com (by design — the assignment specifies
  read-only access).
- No authentication on the Streamlit app itself — anyone with the link
  can use it. Fine for a take-home demo; would add Streamlit's
  built-in auth or an org SSO gate for real internal use.
- Column-matching in `data_utils.py` is keyword-based, not a fixed
  schema — robust to reasonable naming variation but not to wildly
  different board structures. See Decision Log.
