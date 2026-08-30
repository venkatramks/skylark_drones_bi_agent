"""
app.py
------
Streamlit conversational front-end for the Skylark Drones BI Agent.

Run locally:   streamlit run app.py
Deploy:        push to GitHub, deploy on Streamlit Community Cloud
                (see README.md for step-by-step instructions).
"""

import os
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

from agent import BIAgent
from monday_client import MondayAPIError

st.set_page_config(page_title="Skylark BI Agent", page_icon="📊", layout="wide")

st.title("📊 Skylark Drones — Business Intelligence Agent")
st.caption("Ask founder-level questions about pipeline, revenue, and operations — pulled live from monday.com.")

# --- Config check -----------------------------------------------------
required_env = ["MONDAY_API_KEY", "MONDAY_WORK_ORDERS_BOARD_ID", "MONDAY_DEALS_BOARD_ID", "GROQ_API_KEY"]
missing = [v for v in required_env if not os.environ.get(v)]
if missing:
    st.error(
        "Missing configuration: " + ", ".join(missing) +
        "\n\nSet these as environment variables (or in a `.env` file locally, "
        "or in your hosting platform's secrets manager). See README.md."
    )
    st.stop()

if "agent" not in st.session_state:
    st.session_state.agent = BIAgent()
if "messages" not in st.session_state:
    st.session_state.messages = []

# --- Sidebar ------------------------------------------------------------
with st.sidebar:
    st.subheader("Data")
    if st.button("🔄 Refresh from monday.com"):
        try:
            with st.spinner("Fetching latest board data..."):
                st.session_state.agent.load_data(force=True)
            st.success("Data refreshed.")
        except MondayAPIError as e:
            st.error(f"monday.com error: {e}")

    if st.session_state.agent.work_orders is not None:
        st.metric("Work Orders rows", len(st.session_state.agent.work_orders))
        st.metric("Deals rows", len(st.session_state.agent.deals))

        with st.expander("Data quality report"):
            st.json(st.session_state.agent.quality_reports)

    st.divider()
    st.subheader("Leadership Update")
    period = st.text_input("Period", value="this quarter")
    if st.button("📝 Generate update"):
        with st.spinner("Pulling data and drafting update..."):
            try:
                update = st.session_state.agent.generate_leadership_update(period)
                st.session_state.messages.append({"role": "user", "content": f"Generate a leadership update for {period}."})
                st.session_state.messages.append({"role": "assistant", "content": update})
            except MondayAPIError as e:
                st.error(f"monday.com error: {e}")
            except Exception as e:
                st.error(f"Error: {e}")

# --- Chat history ---------------------------------------------------------
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

# --- Chat input -------------------------------------------------------------
if prompt := st.chat_input("e.g. How's our pipeline looking for the energy sector this quarter?"):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        with st.spinner("Thinking..."):
            try:
                reply = st.session_state.agent.chat(st.session_state.messages)
            except MondayAPIError as e:
                reply = f"⚠️ Couldn't reach monday.com: {e}"
            except Exception as e:
                reply = f"⚠️ Something went wrong: {e}"
            st.markdown(reply)
    st.session_state.messages.append({"role": "assistant", "content": reply})
