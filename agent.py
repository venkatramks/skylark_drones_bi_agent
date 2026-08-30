"""
agent.py
--------
The conversational BI agent. Responsibilities:

  1. Pull data from the two monday.com boards (Work Orders, Deals) and
     clean it via data_utils.
  2. Give the model a sandboxed "run_query" tool that executes pandas code
     against the cleaned DataFrames, so it can answer arbitrary
     cross-board founder questions instead of us hand-coding every
     possible query.
  3. Track conversation history so the agent can ask a clarifying
     question and use the follow-up answer.
  4. Provide a one-shot generate_leadership_update() for the
     "prepare data for leadership updates" requirement.

IMPORTANT: monday.com data is fetched live on each session
(with a short in-memory cache) — nothing is hardcoded from CSVs,
per the assignment's integration requirement.
"""

import os
import io
import json
import contextlib
import traceback
import time
from typing import List, Dict, Any, Optional

import pandas as pd
from groq import Groq

from monday_client import MondayClient, MondayAPIError
from data_utils import clean_work_orders, clean_deals, data_quality_report

MODEL = os.environ.get("GROQ_MODEL") or "openai/gpt-oss-120b"
CACHE_TTL_SECONDS = 300  # refetch monday.com data at most every 5 minutes per session


SYSTEM_PROMPT = """You are Skylark Drones' internal Business Intelligence assistant for \
founders and executives. You answer questions about the company's Work Orders \
(project execution) and Deals (sales pipeline) using live data pulled from monday.com.

You have a `run_query` tool that executes Python/pandas code against two \
DataFrames that are already loaded and cleaned for you:
  - `deals`: one row per sales opportunity. Key cleaned columns: \
`deal_name_clean`, `sector_clean`, `status_clean` (Open/On Hold/Dead/Won), \
`stage_clean` (funnel stage, see below), `value_clean` (deal value, ~52% \
missing — always mention when a value total is based on partial data), \
`probability_clean` (categorical: High/Medium/Low — never treat as a \
percentage), `close_date_actual_clean`, `close_date_tentative_clean`, \
`created_date_clean`, `client_clean`, `owner_clean`, `product_clean`.
  - `work_orders`: one row per active/executed project. Key cleaned columns: \
`deal_name_clean` (joins to `deals.deal_name_clean` for ~52 matching deals — \
use this to trace a deal through to its resulting project), `client_clean`, \
`sector_clean`, `nature_of_work_clean`, `execution_status_clean` (project \
delivery progress: Not Started/Ongoing/Completed/etc.), `billing_status_clean` \
(Open/Closed), `invoice_status_clean`, `start_date_clean`, `end_date_clean`, \
`value_clean` (amount excl. GST), `value_incl_gst_clean`, `billed_value_clean`, \
`collected_amount_clean`, `amount_receivable_clean`.

The Deals funnel stages in order are: A. Lead Generated -> B. Sales Qualified \
Leads -> C. Demo Done -> D. Feasibility -> E. Proposal/Commercials Sent -> \
F. Negotiations -> G. Project Won -> H. Work Order Received -> I. POC -> \
J. Invoice sent -> K. Amount Accrued -> "Project Completed" (a terminal/won \
value that, unlike the others, has no letter prefix in the real data), with \
L. Project Lost, M. Projects On Hold, N. Not relevant at the moment, and \
O. Not Relevant at all as terminal/exception buckets. Note `stage_clean` and \
`status_clean` (Open/On Hold/Dead/Won) don't always agree row-to-row in the \
real data (e.g. some "A. Lead Generated" rows are already marked Won) — \
prefer `status_clean` when the question is really about win/loss/open state, \
and `stage_clean` when it's about funnel position. "Open pipeline" by default \
means stages A through F (not yet won, lost, or excluded) unless the user \
specifies otherwise.

Raw original columns (without "_clean") are also available if a cleaned \
column doesn't cover something you need — check `list(deals.columns)` or \
`list(work_orders.columns)` if unsure what's available.

IMPORTANT — `deal_name_clean` is NOT a unique key on either board (the same \
client/deal name recurs across multiple rows — e.g. repeat or recurring \
business). A plain `deals.merge(work_orders, on="deal_name_clean")` fans out \
and will silently inflate any sum/count computed after the join. If you need \
to join, either aggregate each side first (e.g. groupby deal_name_clean \
before merging) or clearly caveat in your answer that a per-row join total \
may double-count recurring deals.

Guidelines:
- Always use `run_query` to compute real numbers from the live data. \
Never invent or estimate figures.
- If a metric involves rows with missing/NaN values in the relevant \
column, mention how many rows were excluded and why, so the founder \
knows the number is a lower bound, not necessarily the true total.
- If the question is ambiguous (e.g. "this quarter" when today's date \
context isn't given, or "pipeline" could mean open deals only or all \
deals), ask ONE short clarifying question before running a query — \
unless a reasonable default is obvious, in which case state the \
assumption you're using and proceed.
- Give founder-level answers: lead with the headline number/insight, \
then 1-3 sentences of context (trend, biggest driver, notable gap), \
not a raw data dump. Use short tables only when comparing several \
categories.
- Be explicit about data quality caveats when they materially affect \
the answer (e.g. "18% of deals have no sector tagged, so sector totals \
below are undercounts").
- You can query across both boards in the same run_query call (e.g. \
join on client_clean) when the question needs it.
"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_query",
            "description": (
                "Execute Python/pandas code against the pre-loaded, cleaned "
                "DataFrames `work_orders` and `deals` (pandas is imported as pd). "
                "Your code MUST assign its final answer to a variable called `result` "
                "(a string, number, dict, or small DataFrame). Only read/compute — "
                "do not attempt file or network access."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Python code. Must set a `result` variable.",
                    }
                },
                "required": ["code"],
            },
        },
    }
]


class BIAgent:
    def __init__(self, groq_api_key: Optional[str] = None):
        self.client = Groq(api_key=groq_api_key or os.environ.get("GROQ_API_KEY"))
        self.work_orders: Optional[pd.DataFrame] = None
        self.deals: Optional[pd.DataFrame] = None
        self._last_fetch = 0.0
        self.quality_reports: Dict[str, dict] = {}

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------
    def load_data(self, force: bool = False):
        now = time.time()
        if not force and self.work_orders is not None and (now - self._last_fetch) < CACHE_TTL_SECONDS:
            return  # use cache

        monday = MondayClient()
        wo_board_id = os.environ["MONDAY_WORK_ORDERS_BOARD_ID"]
        deals_board_id = os.environ["MONDAY_DEALS_BOARD_ID"]

        wo_items = monday.get_board_items(wo_board_id)
        deal_items = monday.get_board_items(deals_board_id)

        wo_df = pd.DataFrame(wo_items)
        deals_df = pd.DataFrame(deal_items)

        self.work_orders = clean_work_orders(wo_df)
        self.deals = clean_deals(deals_df)

        self.quality_reports = {
            "work_orders": data_quality_report(self.work_orders, "Work Orders"),
            "deals": data_quality_report(self.deals, "Deals"),
        }
        self._last_fetch = now

    # ------------------------------------------------------------------
    # Sandboxed query execution (the tool the model calls)
    # ------------------------------------------------------------------
    def _run_query(self, code: str) -> str:
        local_scope = {
            "pd": pd,
            "work_orders": self.work_orders,
            "deals": self.deals,
        }
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                exec(code, {"__builtins__": {"len": len, "range": range, "sum": sum,
                                              "min": min, "max": max, "sorted": sorted,
                                              "round": round, "list": list, "dict": dict,
                                              "str": str, "float": float, "int": int,
                                              "enumerate": enumerate}}, local_scope)
            result = local_scope.get("result", "No `result` variable was set.")
            if isinstance(result, pd.DataFrame):
                return result.to_markdown(index=False)
            return str(result)
        except Exception:
            return f"ERROR running query:\n{traceback.format_exc(limit=2)}"

    # ------------------------------------------------------------------
    # Conversation
    # ------------------------------------------------------------------
    def chat(self, history: List[Dict[str, Any]]) -> str:
        """
        history: list of {"role": "user"/"assistant", "content": str}
        Returns the assistant's final text reply for this turn. Runs the
        tool-use loop internally (the model may call run_query 1+ times).
        """
        self.load_data()

        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        messages += [{"role": m["role"], "content": m["content"]} for m in history]

        for _ in range(6):  # cap tool-use turns to avoid runaway loops
            response = self.client.chat.completions.create(
                model=MODEL,
                max_tokens=1500,
                tools=TOOLS,
                messages=messages,
            )
            choice = response.choices[0]
            msg = choice.message

            if choice.finish_reason != "tool_calls" or not msg.tool_calls:
                return msg.content or ""

            messages.append({
                "role": "assistant",
                "content": msg.content,
                "tool_calls": [tc.model_dump() for tc in msg.tool_calls],
            })
            for tc in msg.tool_calls:
                if tc.function.name == "run_query":
                    try:
                        args = json.loads(tc.function.arguments)
                    except json.JSONDecodeError:
                        args = {}
                    output = self._run_query(args.get("code", ""))
                else:
                    output = f"Unknown tool: {tc.function.name}"
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": output,
                })

        return "I ran into trouble narrowing this down after several tries — could you rephrase or narrow the question?"

    # ------------------------------------------------------------------
    # Leadership update generation ("Additional Requirement")
    # ------------------------------------------------------------------
    def generate_leadership_update(self, period_hint: str = "this quarter") -> str:
        """
        One-shot structured report generator. See Decision Log for how
        "leadership updates" was interpreted.
        """
        self.load_data()
        prompt = f"""Prepare a concise Leadership Update covering {period_hint}, using run_query \
against `work_orders` and `deals`. Structure it as markdown with these sections:

## Pipeline Health
Total open pipeline value, deal count by stage, win rate (won / (won+lost)) if computable.

## Sector Performance
Revenue/pipeline value broken down by sector_clean, highlighting the top 2 and any sector \
with notably low activity.

## Operational Status (Work Orders)
Count of work orders by status_clean, any overdue projects (end_date_clean in the past but \
status not Completed), total delivered value.

## Data Quality Flags
Call out any fields with significant missing data that leadership should know limits these numbers.

Keep it tight — this is for a leadership meeting, not a data dump. Use bullet points and \
bold the 3-4 numbers that matter most. End with a "Key takeaway" one-liner.
"""
        return self.chat([{"role": "user", "content": prompt}])
