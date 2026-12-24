"""Streamlit dashboard: spend, caps, recommendations with evidence. Nothing here needs a click:
charts and caps refresh every 5 s (Live view), and both analyses re-run by themselves every 10 minutes.

Run locally:  streamlit run gateway/dashboard.py
All dollar figures are cost at LIST price; real spend on the free tier is $0.
"""
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import pandas as pd  # noqa: E402
import plotly.express as px  # noqa: E402
import streamlit as st  # noqa: E402

# Streamlit Cloud only loads its secrets when st.secrets is first touched, and gateway.config reads its
# settings the moment it is imported. So copy secrets into the environment BEFORE importing gateway code.
try:
    for _key, _val in st.secrets.items():
        if isinstance(_val, str):
            os.environ.setdefault(_key, _val)
except Exception:
    pass   # running locally without a secrets file: settings come from .env.local as before

from agents.cache_agent import run_cache_agent  # noqa: E402
from agents.model_agent import run_model_agent  # noqa: E402
from gateway import dashboard_data as dd  # noqa: E402

st.set_page_config(page_title="AI Cost Control", layout="wide")
WINDOWS = {"Last hour": 1, "Last 24 hours": 24, "Last 7 days": 24 * 7, "All (30 days)": None}
ANALYSIS_TTL_S = 600   # both agents re-run at most every 10 minutes, automatically
HIDDEN_TEAMS = ("demo-visitor",)   # visitor prompts are never shown in the recommendation lists
GATEWAY_URL = os.getenv("GATEWAY_URL", "https://ai-cost-control-platform.onrender.com").rstrip("/")
DEMO_KEY = os.getenv("DEMO_API_KEY", "")   # kept in Streamlit secrets; visitors never see it
MAX_SENDS_PER_SESSION = 5
SAMPLE_PROMPTS = {   # short on purpose: cheap to run, and each shows something different
    "Simple question": "Explain what an API gateway is in one sentence.",
    "Support FAQ": "How do I reset my password?",
    "Cost advice": "Give me two tips to reduce my cloud costs.",
    "Short email": "Write a two-line thank-you email to a recruiter.",
}


def money(x: float, places: int = 6) -> str:
    return f"${x:,.{places}f}"


@st.cache_data(ttl=5, show_spinner=False)
def cached_load():
    """One database read shared by every open tab, refreshed at most every 5 seconds."""
    return dd.load_data()


@st.cache_data(ttl=ANALYSIS_TTL_S, show_spinner="Analyzing requests...")
def run_analyses() -> dict:
    """Runs both agents (read-only) and caches the result; the cache expires on its own."""
    out = {}
    try:
        out["cache"] = dd.run_async(run_cache_agent, 30, 3, False)
    except Exception:
        out["cache"] = None
    try:
        out["model"] = dd.run_async(run_model_agent, 30, 5, 500, 500, False)
    except Exception:
        out["model"] = None
    return out


# ---------- sidebar ----------
with st.sidebar:
    st.header("Controls")
    window_label = st.selectbox("Time window", list(WINDOWS), index=3, key="window")
    live = st.toggle("Live view (refresh every 5 s)", value=True, key="live")
    st.caption("Updates automatically: charts and caps every 5 s, savings analysis every 10 minutes. "
               "Costs are at list price; real spend on the free tier is $0.")

# ---------- data ----------
try:
    df_all, teams, stale = cached_load()
except Exception as e:
    st.error(f"No data available: the database is unreachable and there is no cached snapshot yet. ({e!r})")
    st.stop()

st.title("AI Cost Control Platform")
if stale:
    st.warning(stale)

with st.expander("How to explore this demo (30 seconds)", expanded=True):
    st.markdown(
        "Every AI request passes through one gateway that checks the team's key, enforces a **daily spending cap**, "
        "calls the AI provider (with fallbacks) and records the cost. This page reads those records.\n\n"
        "1. **Try it yourself** below: send a prompt through the real gateway.\n"
        "2. Watch **Spend by team** and **Daily caps** update by themselves (the `demo-visitor` team is you).\n"
        "3. Keep sending: once the shared daily demo budget is used, the gateway **rejects** requests. That is the cap working.\n"
        "4. Scroll to **Recommendations**: two agents find repeated prompts and over-powered models, with the evidence.")

with st.expander("Glossary"):
    st.markdown(
        "- **List price:** the provider's published price per token. The project runs on free tiers, so real spend is $0; "
        "list price shows what the same traffic would cost on a paid plan.\n"
        "- **Daily cap:** the most a team may spend per UTC day. After that the gateway rejects its requests at no cost.\n"
        "- **Degraded reply:** an answer from the offline fallback, used when the AI providers fail.\n"
        "- **Cacheable (repeated) prompt:** the same question sent 3 or more times. Only the first needs a paid call.\n"
        "- **Overkill model:** an expensive model doing a short, simple job a cheaper one could do.\n"
        "- **Saving:** always a cost estimate. Whether the cheaper model answers as well is not verified.")


@st.cache_data(ttl=30, show_spinner=False)
def gateway_status() -> dict:
    t0 = time.monotonic()
    try:
        r = httpx.get(f"{GATEWAY_URL}/health", timeout=4)
        r.raise_for_status()
        info = r.json()
        return {"up": True, "ms": int((time.monotonic() - t0) * 1000), "mock": info.get("mock_llm"), "chain": info.get("provider_chain", [])}
    except Exception:
        return {"up": False}


def try_it_section():
    st.subheader("Try it yourself")
    if not DEMO_KEY:
        st.info("The live demo is not configured on this deployment.")
        return
    sends = st.session_state.get("sends", 0)
    stt = gateway_status()
    if stt["up"]:
        st.caption(f"Gateway status: awake ({stt['ms']} ms). Providers: {' > '.join(stt['chain'])}"
                   + (" (offline mock mode)" if stt["mock"] else ""))
    else:
        st.caption("Gateway status: waking up. It runs on a free server that sleeps when idle, so your first send "
                   "can take about a minute.")
    st.caption(f"Your prompt goes through the real gateway as team 'demo-visitor' (a small shared daily budget). "
               f"Max {MAX_SENDS_PER_SESSION} requests per visit. Please don't enter personal information.")
    if "prompt_text" not in st.session_state:
        st.session_state["prompt_text"] = next(iter(SAMPLE_PROMPTS.values()))
    st.markdown("**Pick a sample prompt, or write your own:**")
    for col, (label, text) in zip(st.columns(len(SAMPLE_PROMPTS)), SAMPLE_PROMPTS.items()):
        col.button(label, key=f"sample_{label}", width="stretch",
                   on_click=lambda t=text: st.session_state.update(prompt_text=t))
    with st.form("try_it"):
        prompt = st.text_area("Prompt", key="prompt_text", max_chars=300, height=80)
        go = st.form_submit_button("Send through the gateway", disabled=sends >= MAX_SENDS_PER_SESSION)
    st.caption("Tip: send the same prompt a few times and watch the spend rise below. Keep going to see the spending cap reject requests.")
    if sends >= MAX_SENDS_PER_SESSION:
        st.caption("You've used your demo requests for this visit. Reload the page to start a new visit.")
    if go and prompt.strip():
        st.session_state["sends"] = sends + 1
        with st.spinner("Sending... (if the free server was asleep this can take about a minute)"):
            try:
                r = httpx.post(f"{GATEWAY_URL}/v1/chat/completions", timeout=150,
                               json={"messages": [{"role": "user", "content": prompt.strip()}], "max_tokens": 300},
                               headers={"Authorization": f"Bearer {DEMO_KEY}", "X-Feature": "visitor-demo"})
            except httpx.HTTPError:
                st.error("Could not reach the gateway. The free server may still be waking up: try again in a minute.")
                return
        if r.status_code == 200:
            h = r.headers
            text = (r.json()["choices"][0]["message"].get("content") or "").strip()
            degraded = h.get("x-gateway-degraded") == "true"
            if degraded:
                st.warning(f"Fallback reply (not from a real AI model):  \n{text}")
            else:
                st.success(text or "(The model used its whole token budget thinking. Try a shorter question.)")
            st.caption(f"Team {h.get('x-gateway-team')} | model {h.get('x-gateway-model')} | provider {h.get('x-gateway-provider')} | "
                       f"cost at list price ${h.get('x-gateway-cost-usd')} | {h.get('x-gateway-latency-ms')} ms | "
                       f"degraded: {h.get('x-gateway-degraded')}. Your request now appears in the charts below.")
            if degraded:
                st.info("Every AI provider was unavailable (or out of free quota) just now, so the gateway answered from its "
                        "**offline fallback**: a canned reply at zero cost, flagged as degraded. This is the fallback chain "
                        "doing its job, not a bug. Try again in a little while for a real answer.")
            elif h.get("x-gateway-provider") == "gemini":
                st.info("The main provider (Groq) was unavailable or rate-limited, so the gateway **switched to its backup "
                        "provider (Gemini)** automatically. Your answer is real.")
        elif r.status_code == 429:
            try:
                detail = r.json()["error"]["message"]
            except Exception:
                detail = "Daily spending cap reached."
            wait = dd.reset_countdown(int(r.headers.get("retry-after", 0)) or None)
            st.warning(f"**Rejected: the spending cap is working.**  \nThe gateway said: \"{detail}\"  \n"
                       f"It refused this request before calling any provider, so it cost nothing. "
                       f"The shared demo budget resets in {wait}.")
        elif r.status_code in (401, 503):
            st.error("The gateway could not verify the demo key right now. Please try again shortly.")
        else:
            st.error(f"Unexpected response ({r.status_code}).")


try_it_section()


# ---------- live section: KPIs, charts, caps ----------
@st.fragment(run_every="5s" if live else None)
def live_section():
    data, _teams, _ = (df_all, teams, None) if not live else cached_load()
    d = dd.filter_window(data, WINDOWS[window_label])
    k = dd.kpis(d)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Spend (list price)", money(k["cost"]),
              help="What these requests would cost at the providers' published prices. Real spend on the free tier is $0.")
    c2.metric("Completed requests", f"{k['requests']:,}", help="Requests the gateway answered.")
    c3.metric("Rejected by caps", f"{k['rejected']:,}",
              help="Requests stopped because the team had used its daily spending cap. They cost nothing.")
    c4.metric("Degraded replies", f"{k['degraded']:,}",
              help="Answers from the offline fallback because the AI providers were unavailable.")

    if d.empty:
        st.info("No requests in this window yet. The daily simulation run will fill this in.")
        return
    left, right = st.columns(2)
    with left:
        st.subheader("Spend by team")
        st.plotly_chart(px.bar(dd.spend_by(d, "team"), x="team", y="cost_usd", labels={"cost_usd": "USD (list price)"}),
                        width="stretch", key="chart_team")
    with right:
        st.subheader("Spend by model")
        st.plotly_chart(px.bar(dd.spend_by(d, "model"), x="model", y="cost_usd", labels={"cost_usd": "USD (list price)"}),
                        width="stretch", key="chart_model")
    st.subheader("Spend over time")
    ts = dd.time_series(d)
    st.plotly_chart(px.area(ts, x="bucket", y="cost_usd", color="team", labels={"cost_usd": "USD (list price)", "bucket": ""}),
                    width="stretch", key="chart_time")

    st.subheader("Daily caps (UTC day)")
    st.caption(f"Caps reset in {dd.reset_countdown()} (at 00:00 UTC).")
    caps = dd.caps_table(data, _teams)
    for _, r in caps.iterrows():
        a, b, c = st.columns([2, 5, 3])
        a.markdown(f"**{r['team']}**")
        b.progress(min(1.0, r["pct_of_cap"]), text=f"{money(r['spent_today_usd'])} of {money(r['cap_usd'], 4)} ({r['pct_of_cap']:.0%})")
        c.markdown(f"{r['status']}  |  {r['rejected_today']} rejected today")

    st.subheader("Recent requests")
    st.caption("The latest requests the gateway handled (prompt text is never shown here).")
    st.dataframe(dd.recent_requests(d), width="stretch", hide_index=True)


live_section()


# ---------- recommendations: both agents run on their own ----------
@st.fragment(run_every="60s")
def recommendations_section():
    st.divider()
    st.header("Recommendations")
    try:
        data, _t, _s = cached_load()
    except Exception:
        data = df_all
    res = run_analyses()
    def visible(x):
        return None if x is None else {**x, "recommendations": [r for r in x["recommendations"] if r["team"] not in HIDDEN_TEAMS]}

    cache_res, model_res = visible(res.get("cache")), visible(res.get("model"))
    if cache_res is None and model_res is None:
        st.info("Analysis is not available right now (database unreachable). It retries automatically.")
        return
    st.caption(f"Both analyses re-run automatically about every {ANALYSIS_TTL_S // 60} minutes.")

    hl = dd.headline(data, cache_res, model_res)
    if hl and hl["workload_usd"] > 0:
        st.success(f"**About {money(hl['monthly_usd'], 4)}/month off a {money(hl['workload_usd'])} workload: "
                   f"a {hl['pct']:.1f}% reduction**, traced request by request below.")
        note = ("Excludes rogue-script (its loop is stopped by the spending cap) and demo-visitor (shared visitor demo traffic). "
                "Monthly figure assumes the observed traffic repeats daily. Costs at list price.")
        if hl["overlaps"]:
            note += f" {hl['overlaps']} feature(s) flagged by both agents are counted once, at the larger saving."
        st.caption(note)
    else:
        st.info("No savings found yet. They appear once there is enough traffic.")

    tab1, tab2 = st.tabs(["Repeated requests (Agent 1)", "Overkill models (Agent 2)"])
    with tab1:
        if not cache_res:
            st.info("Agent 1 has no result yet.")
        else:
            s = cache_res["summary"]
            st.caption(f"Analyzed {cache_res['generated_at']} | {s['analyzed_requests']} requests | "
                       f"{s['duplicate_groups']} repeated prompts | would save {money(s['savings_usd'])} ({s['savings_pct_of_workload']}% of all analyzed spend)")
            for r in cache_res["recommendations"]:
                tag = " (excluded from headline: stopped by its cap)" if r["team"] in dd.EXCLUDED_FROM_HEADLINE else ""
                with st.container(border=True):
                    st.markdown(f"**#{r['rank']} {r['team']}**: \"{r['prompt_preview']}\" was sent **{r['occurrences']} times**{tag}")
                    st.write(f"Serving requests 2 to {r['occurrences']} from a cache would have saved **{money(r['savings_usd'])}** "
                             f"(about {money(r['savings_monthly_usd'], 4)}/month). This prompt is {r['share_of_team_spend_pct']}% of the team's spend.")
                    with st.expander("Evidence"):
                        ev = r["evidence"]
                        st.write("The first request pays; these later identical requests would have been free:")
                        st.dataframe(pd.DataFrame(ev["served_from_cache_instead"]), width="stretch", hide_index=True)
                        st.caption(f"Paid request: {ev['paid_request']['id']} at {ev['paid_request']['at']}. "
                                   f"{ev['total_requests_in_group']} requests share prompt hash {r['prompt_hash']}.")
                        st.caption(r["caveat"])
    with tab2:
        if not model_res:
            st.info("Agent 2 has no result yet.")
        else:
            s = model_res["summary"]
            st.caption(f"Analyzed {model_res['generated_at']} | {s['groups_flagged']} flagged | "
                       f"{s['groups_already_cheapest']} already on the cheapest model | {s['groups_not_simple']} too complex to downgrade")
            for r in model_res["recommendations"]:
                with st.container(border=True):
                    st.markdown(f"**#{r['rank']} {r['team']} / {r['feature']}**: {r['current_model']} to {r['suggested_model']}")
                    st.write(f"{r['requests']} short requests (median {r['median_tokens_in']} tokens in, {r['median_tokens_out']} out) cost "
                             f"{money(r['cost_now_usd'])} now and would cost {money(r['cost_on_suggested_usd'])} on the cheaper model: "
                             f"**saves {money(r['savings_usd'])} ({r['savings_pct_of_group']}%)**, about {money(r['savings_monthly_usd'], 4)}/month.")
                    with st.expander("Evidence"):
                        st.dataframe(pd.DataFrame(r["evidence"]["sample_requests"]), width="stretch", hide_index=True)
                        p = r["prices_per_1m_tokens"]
                        st.caption(f"List prices per 1M tokens (input/output): {r['current_model']} ${p['current']['input_per_m']}/${p['current']['output_per_m']}; "
                                   f"{r['suggested_model']} ${p['suggested']['input_per_m']}/${p['suggested']['output_per_m']}.")
                        st.warning(r["caveat"])
            for n in model_res.get("not_flagged", []):
                st.caption(f"Not flagged: {n['team']} / {n['feature']} on {n['model']}: {n['reason']}")


recommendations_section()

st.divider()
st.caption(f"Page loaded {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC")