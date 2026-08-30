"""
monday_client.py
-----------------
Thin wrapper around the monday.com GraphQL API (v2).

Read-only by design (per assignment: "Monday.com — Read only"). Only
query operations are implemented; no mutations exist in this file.

Handles:
  - Authentication via API token
  - Pagination (monday.com returns items in pages via `next_page_token` /
    the `items_page` cursor API)
  - Flattening monday.com's column_values structure into a plain dict
    per item so downstream code can work with normal pandas DataFrames
"""

import os
import time
import requests
from typing import Any, Dict, List, Optional

MONDAY_API_URL = "https://api.monday.com/v2"


class MondayAPIError(Exception):
    pass


class MondayClient:
    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or os.environ.get("MONDAY_API_KEY")
        if not self.api_key:
            raise MondayAPIError(
                "MONDAY_API_KEY not set. Add it to your .env / environment variables."
            )
        self.headers = {
            "Authorization": self.api_key,
            "Content-Type": "application/json",
            "API-Version": "2024-10",
        }

    def _run(self, query: str, variables: Optional[dict] = None, retries: int = 3) -> dict:
        """Execute a GraphQL query with basic retry/backoff for transient failures."""
        last_err = None
        for attempt in range(retries):
            try:
                resp = requests.post(
                    MONDAY_API_URL,
                    json={"query": query, "variables": variables or {}},
                    headers=self.headers,
                    timeout=30,
                )
                data = resp.json()
                if "errors" in data:
                    # monday.com returns 200 with an "errors" array on bad queries
                    raise MondayAPIError(str(data["errors"]))
                return data["data"]
            except (requests.RequestException, MondayAPIError, KeyError) as e:
                last_err = e
                time.sleep(1.5 * (attempt + 1))
        raise MondayAPIError(f"monday.com API request failed after {retries} attempts: {last_err}")

    def get_board_columns(self, board_id: str) -> List[Dict[str, str]]:
        query = """
        query ($boardId: ID!) {
          boards(ids: [$boardId]) {
            columns { id title type }
          }
        }
        """
        data = self._run(query, {"boardId": board_id})
        boards = data.get("boards") or []
        if not boards:
            raise MondayAPIError(f"Board {board_id} not found or not accessible with this API key.")
        return boards[0]["columns"]

    def get_board_items(self, board_id: str, page_size: int = 100) -> List[Dict[str, Any]]:
        """
        Fetch ALL items on a board, flattened into plain dicts:
          {"id": ..., "name": ..., "<column_title>": "<text value>", ...}

        Uses monday.com's cursor-based items_page for pagination so this
        works regardless of board size.
        """
        columns = {c["id"]: c["title"] for c in self.get_board_columns(board_id)}

        query = """
        query ($boardId: ID!, $cursor: String, $pageSize: Int!) {
          boards(ids: [$boardId]) {
            items_page(limit: $pageSize, cursor: $cursor) {
              cursor
              items {
                id
                name
                column_values {
                  id
                  text
                  value
                }
              }
            }
          }
        }
        """

        items: List[Dict[str, Any]] = []
        cursor = None
        while True:
            data = self._run(
                query, {"boardId": board_id, "cursor": cursor, "pageSize": page_size}
            )
            page = data["boards"][0]["items_page"]
            for item in page["items"]:
                row = {"id": item["id"], "name": item["name"]}
                for cv in item["column_values"]:
                    col_title = columns.get(cv["id"], cv["id"])
                    row[col_title] = cv["text"]  # human-readable text value
                items.append(row)
            cursor = page.get("cursor")
            if not cursor:
                break
        return items

    def get_boards_meta(self) -> List[Dict[str, str]]:
        """List boards visible to this API key — useful for a setup/config screen."""
        query = "{ boards(limit: 200) { id name } }"
        data = self._run(query)
        return data["boards"]
