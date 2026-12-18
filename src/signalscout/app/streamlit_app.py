"""SignalScout review board: signal board -> signal detail + memo -> reviewer decision.

    streamlit run src/signalscout/app/streamlit_app.py

The AI never closes a signal by itself: every outcome is a human decision written to
audit_signal_decisions together with the memo, model and prompt versions it was based on.
"""
from __future__ import annotations

import ast
import datetime as dt
import json
import re
import uuid

import altair as alt
import duckdb
import pandas as pd
import streamlit as st

from signalscout.agent.run import ensure_tables
from signalscout.config import db_path

st.set_page_config(page_title="SignalScout", layout="wide")
SERIES = "#257de0"      # categorical slot 1 (single series)


def q(sql: str, params=None) -> pd.DataFrame:
    with duckdb.connect(str(db_path()), read_only=True) as con:
        return con.execute(sql, params or []).df()


@st.cache_data(ttl=60)
def board() -> pd.DataFrame:
    df = q("""SELECT p.rank, p.ingredient, p.pt, p.a, p.prr, p.ror_lo, p.ic025, p.ic025_trend,
                     p.serious_share, p.label_prescreen, p.new_signal, p.indication_confounded,
                     p.lawyer_flagged, p.priority, m.status AS memo_status, m.verdict AS ai_verdict,
                     d.decision
              FROM gold_signal_priority p
              LEFT JOIN (SELECT * FROM agent_memos QUALIFY ROW_NUMBER() OVER
                         (PARTITION BY ingredient, pt ORDER BY created_at DESC) = 1) m USING (ingredient, pt)
              LEFT JOIN (SELECT * FROM audit_signal_decisions QUALIFY ROW_NUMBER() OVER
                         (PARTITION BY ingredient, pt ORDER BY decided_at DESC) = 1) d USING (ingredient, pt)
              ORDER BY p.rank""")
    df["trend"] = df.ic025_trend.map(lambda s: [x if x is not None else 0 for x in ast.literal_eval(s)]
                                     if isinstance(s, str) else [])
    return df


def init():
    with duckdb.connect(str(db_path())) as con:
        ensure_tables(con)


init()
st.title("SignalScout")
st.caption("Drug safety signals from FDA adverse event reports, with AI-drafted, verified evidence "
           "memos. A human reviewer makes every final decision.")

page = st.sidebar.radio("Page", ["Signal board", "Signal detail", "Audit log"])
df = board()

if page == "Signal board":
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Prioritized signals", f"{len(df):,}")
    c2.metric("New this quarter", int(df.new_signal.sum()))
    c3.metric("AI memos drafted", int(df.memo_status.notna().sum()))
    c4.metric("Reviewed", int(df.decision.notna().sum()))
    f1, f2, f3, f4 = st.columns([2, 2, 1, 1])
    drug = f1.text_input("Drug contains")
    event = f2.text_input("Event contains")
    only_new = f3.checkbox("New signals only")
    only_memo = f4.checkbox("Has AI memo")
    v = df
    if drug:
        v = v[v.ingredient.str.contains(drug, case=False)]
    if event:
        v = v[v.pt.str.contains(event, case=False)]
    if only_new:
        v = v[v.new_signal]
    if only_memo:
        v = v[v.memo_status.notna()]
    st.dataframe(
        v[["rank", "ingredient", "pt", "a", "prr", "ror_lo", "ic025", "trend", "serious_share",
           "label_prescreen", "priority", "memo_status", "ai_verdict", "decision"]],
        hide_index=True, use_container_width=True, height=560,
        column_config={
            "ingredient": "Drug", "pt": "Adverse event", "a": st.column_config.NumberColumn("Cases"),
            "prr": st.column_config.NumberColumn("PRR", format="%.2f"),
            "ror_lo": st.column_config.NumberColumn("ROR low", format="%.2f"),
            "ic025": st.column_config.NumberColumn("IC025", format="%.2f"),
            "trend": st.column_config.LineChartColumn("IC025 by quarter"),
            "serious_share": st.column_config.ProgressColumn("Serious", min_value=0, max_value=1, format="%.0f%%"),
            "label_prescreen": "Label", "priority": st.column_config.NumberColumn("Priority", format="%.3f"),
            "memo_status": "Memo", "ai_verdict": "AI verdict", "decision": "Reviewer"})
    st.caption("Select a signal on the Signal detail page. Signals: ≥3 cases and at least 2 of "
               "Evans (PRR ≥ 2, χ² ≥ 4), ROR lower CI > 1, IC025 > 0.")

elif page == "Signal detail":
    opts = df.assign(label=df.ingredient + " | " + df.pt)
    with_memo = opts[opts.memo_status.notna()]
    choices = list(with_memo.label) + [x for x in opts.label if x not in set(with_memo.label)]
    sel = st.selectbox("Signal (signals with AI memos first)", choices)
    ing, pt = sel.split(" | ", 1)
    row = df[(df.ingredient == ing) & (df.pt == pt)].iloc[0]
    st.subheader(f"{ing.title()} → {pt}")
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Cases", int(row.a))
    m2.metric("PRR", f"{row.prr:.2f}")
    m3.metric("ROR lower CI", f"{row.ror_lo:.2f}")
    m4.metric("IC025", f"{row.ic025:.2f}")
    m5.metric("Serious", f"{row.serious_share:.0%}")
    flags = [n for n, f in [("New this quarter", row.new_signal),
                            ("Possible indication bias", row.indication_confounded),
                            ("Lawyer-report spike", row.lawyer_flagged)] if f]
    if flags:
        st.warning(" · ".join(flags))

    hist = q("""SELECT through_quarter AS quarter, ic025, a FROM gold_signal_history
                WHERE ingredient = ? AND pt = ? ORDER BY 1""", [ing, pt])
    if len(hist):
        base = alt.Chart(hist).encode(x=alt.X("quarter:N", title="Cumulative data through"))
        line = base.mark_line(color=SERIES, strokeWidth=2, point=alt.OverlayMarkDef(size=80, color=SERIES)).encode(
            y=alt.Y("ic025:Q", title="IC025 (lower 95% bound)"),
            tooltip=[alt.Tooltip("quarter:N", title="Through"), alt.Tooltip("ic025:Q", format=".2f"),
                     alt.Tooltip("a:Q", title="Cases")])
        zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color="#8c8c8c", strokeDash=[4, 4]).encode(y="y:Q")
        st.altair_chart((zero + line).properties(height=220, title="Signal strength over time (above 0 = signal)"),
                        use_container_width=True)

    memos = q("""SELECT * FROM agent_memos WHERE ingredient = ? AND pt = ? ORDER BY created_at DESC""", [ing, pt])
    if memos.empty:
        st.info("No AI memo yet. Run `python -m signalscout.agent.run --pair "
                f'"{ing}|{pt}"` to draft one.')
    else:
        mm = memos.iloc[0]
        status_txt = {"verified": "✅ Verifier passed: every citation and number checked",
                      "needs human fix": "⚠️ Verifier found issues the model could not fix"}
        st.markdown(f"**AI verdict:** {mm.verdict or '–'} · confidence {mm.confidence or 0:.2f} · "
                    f"{status_txt.get(mm.status, mm.status)}")
        st.caption(f"Model {mm.model} · prompts {mm.prompt_versions} · data through {mm.data_through} · "
                   f"{mm.llm_calls} LLM calls · {mm.input_tokens:,} in / {mm.output_tokens:,} out tokens · "
                   f"{mm.seconds:.0f}s")
        tab_memo, tab_ev, tab_cs, tab_ver = st.tabs(["Memo", "Evidence", "Case series", "Verifier"])
        with tab_memo:
            md = re.sub(r"\[PMID:(\d+)\]", r"[[PMID:\1]](https://pubmed.ncbi.nlm.nih.gov/\1/)", mm.memo_md or "")
            md = re.sub(r"\[LABEL:([\w-]+)\]",
                        r"[[LABEL]](https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid=\1)", md)
            st.markdown(md)
        with tab_ev:
            ev = pd.DataFrame(json.loads(mm.evidence))
            st.dataframe(ev, hide_index=True, use_container_width=True) if len(ev) else st.write("No evidence.")
        with tab_cs:
            st.json(json.loads(mm.case_series))
        with tab_ver:
            issues = json.loads(mm.verifier_issues)
            st.write(issues or "No issues.")
            errs = json.loads(mm.errors)
            if errs:
                st.write("Errors / fallbacks:", errs)

        st.divider()
        st.subheader("Reviewer decision")
        with st.form("decision"):
            reviewer = st.text_input("Reviewer name")
            decision = st.radio("Decision", ["Validate", "Refute", "Monitor"], horizontal=True)
            comment = st.text_area("Comment")
            if st.form_submit_button("Record decision") and reviewer:
                with duckdb.connect(str(db_path())) as con:
                    con.execute("INSERT INTO audit_signal_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                [uuid.uuid4().hex[:12], mm.memo_id, ing, pt, reviewer, decision, comment,
                                 mm.verdict, mm.model, mm.prompt_versions, mm.data_through, dt.datetime.now()])
                st.cache_data.clear()
                st.success("Decision recorded in the audit log.")

else:
    log = q("SELECT decided_at, reviewer, ingredient, pt, decision, ai_verdict, comment, model, "
            "prompt_versions, data_through, memo_id FROM audit_signal_decisions ORDER BY decided_at DESC")
    st.dataframe(log, hide_index=True, use_container_width=True)
    st.caption("Every decision records who, when, the memo version, model, prompt versions and data quarter.")
