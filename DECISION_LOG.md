# Decision Log

## Key assumptions

1. **Board schema wasn't fixed in advance.** The assignment supplies CSVs
   but says to "set up appropriate column types and structure as you see
   fit," so I couldn't assume exact column names. I designed the cleaning
   layer (`data_utils.py`) to match columns by *keyword* (e.g. any column
   containing "sector"/"industry", "value"/"revenue"/"amount",
   "status"/"stage", a date-ish word) rather than hardcoding exact
   headers. This trades a little precision for resilience against
   reasonable naming differences between how I set up the boards and how
   a grader might.
2. **"Founder-level" questions require open-ended query handling, not a
   fixed set of report types.** I assumed the evaluator would test
   questions beyond the sample ("How's pipeline for energy this
   quarter?"), so the agent needed a general query mechanism rather than
   N hand-coded intents.
3. **Sector/status naming is inconsistent in real data** (e.g. "Energy"
   vs "energy sector" vs "Power"), so I built an alias-mapping
   normalizer with a starter set of common variants, documented as
   extensible rather than exhaustive — I can't know every variant present
   in the actual dataset without seeing it live.
4. **"This quarter" and similar relative time references are ambiguous**
   without knowing today's date context or the company's fiscal calendar.
   The agent is instructed to state its assumption (e.g. "assuming
   calendar Q3 2026") and proceed rather than always stopping to ask,
   per the assignment's own guidance to "document assumptions and
   proceed" — but it will ask when the ambiguity is more consequential
   (e.g. "pipeline" meaning open deals only vs. all deals ever created).
5. **Read-only, live-fetched data**, per the explicit integration
   requirement — no CSV is embedded in the code; every session pulls from
   monday.com via the GraphQL API, cached in-memory for 5 minutes per
   session purely to avoid hammering the API on every keystroke.

## Trade-offs chosen and why

- **Text-to-pandas (the model writes/executes query code) vs. hand-coded
  query handlers.** Chose the former for generality — founder questions
  are unpredictable, and a fixed handler set would fail on anything
  slightly off-script (which is exactly what a grader is likely to
  probe). Trade-off: this means executing model-generated code, which is
  a security consideration in a production system. Mitigated here by
  running in a restricted-builtins `exec` sandbox with no file/network
  access and no board-mutation capability — acceptable for a read-only,
  internal-tool prototype, but I would not ship this pattern as-is for a
  system exposed outside the company (see "different with more time").

- **Streamlit over a custom React/FastAPI stack.** Given a 6-hour budget
  and a "conversational interface + hosted, testable link" requirement,
  Streamlit gets to a working, shareable prototype fastest. Trade-off:
  less polished UX and less control over the chat rendering than a
  bespoke frontend would give.

- **Keyword-based column matching over a rigid schema.** More resilient
  to real-world board variation; trade-off is it can silently pick the
  wrong column if two columns match the same keyword (e.g. two
  date-like columns). Mitigated by exposing raw (non-`_clean`) columns
  to the model as a fallback and by the data-quality report surfacing
  unexpectedly high missing-data rates, which is often a symptom of a
  mismatch.

- **In-memory 5-minute cache instead of always-live or a proper backing
  store.** Balances "must query monday.com dynamically" against not
  re-fetching (and re-cleaning) on every single chat turn. A real
  deployment with multiple concurrent founders would want a shared
  cache (Redis) instead of per-session memory.

## What I'd do differently with more time

- Replace the keyword-based column matcher with an explicit, versioned
  schema mapping (a small config file per board) once the real column
  names are known, and validate it at startup with a clear error if a
  required field is missing — more predictable than best-effort
  keyword matching.
- Add a proper eval set of ~20 founder-style questions with expected
  answer ranges, to catch regressions in the cleaning logic or prompt
  changes.
- Add lightweight auth on the Streamlit app and move secrets to a real
  secrets manager rather than platform env vars.
- Replace the `exec`-based sandbox with a more constrained
  query interface (e.g. a small DSL or a pre-approved set of pandas
  operations) before considering this pattern for anything beyond an
  internal read-only prototype.
- Add caching/memoization of expensive `run_query` computations within a
  session, and stream partial responses in the UI for long-running
  multi-tool-call answers.
- Build a small regression test using monday.com's sandbox/test account
  with deliberately messy synthetic data (blank cells, malformed dates,
  currency in mixed formats) to stress-test `data_utils.py` beyond what
  I could construct from the sample description alone.

## How I interpreted "leadership updates"

I read this as: founders want a **push-button, meeting-ready summary**,
not another chat turn they have to prompt correctly. So
`generate_leadership_update()` is a one-shot function (also wired to a
sidebar button in the UI) that always produces the same four-section
structure — Pipeline Health, Sector Performance, Operational Status, and
Data Quality Flags — ending in a one-line "Key takeaway," regardless of
what was asked earlier in the conversation. This makes it copy-pasteable
into a deck or email. It reuses the same `run_query` tool-use mechanism
as regular chat (so it inherits the same data-quality honesty), but with
a fixed prompt template rather than free-form user phrasing, since
leadership updates benefit from a consistent structure meeting to
meeting rather than one that changes based on how someone happened to
phrase the request.
