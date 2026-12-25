"""Streamlit dashboard: spend, caps, recommendations and a live demo panel. Nothing needs a click:
KPI cards, charts and caps refresh every 5 s (Live view); both analyses re-run by themselves every 10 minutes.

Layout: header + status pills, KPI cards, then tabs (Live overview, Savings & evidence, Guide) with the
"Try it live" panel always visible on the right.
Run locally:  streamlit run gateway/dashboard.py
All dollar figures are cost at LIST price; real spend on the free tier is $0.
"""
import html as htmllib
import os
import sys
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import pandas as pd  # noqa: E402
import plotly.express as px  # noqa: E402
import plotly.graph_objects as go  # noqa: E402
import streamlit as st  # noqa: E402

try:
    for _key, _val in st.secrets.items():
        if isinstance(_val, str):
            os.environ.setdefault(_key, _val)
except Exception:
    pass

from agents.cache_agent import run_cache_agent  # noqa: E402
from agents.model_agent import run_model_agent  # noqa: E402
from gateway import dashboard_data as dd  # noqa: E402

st.set_page_config(page_title="AI Cost Control", layout="wide")
WINDOWS = {"Last hour": 1, "Last 24 hours": 24, "Last 7 days": 24 * 7, "All (30 days)": None}
ANALYSIS_TTL_S = 600
HIDDEN_TEAMS = ("demo-visitor",)
GATEWAY_URL = os.getenv("GATEWAY_URL", "https://ai-cost-control-platform.onrender.com").rstrip("/")
DEMO_KEY = os.getenv("DEMO_API_KEY", "")
MAX_SENDS_PER_SESSION = 5
SAMPLE_PROMPTS = {
    "Simple question": "Explain what an API gateway is in one sentence.",
    "Support FAQ": "How do I reset my password?",
    "Cost advice": "Give me two tips to reduce my cloud costs.",
    "Short email": "Write a two-line thank-you email to a recruiter.",
}
TEAM_COLORS = {
    "support-bot": "#4f9cf9",
    "email-drafter": "#9b7cf6",
    "rogue-script": "#f26d6d",
    "sales-bot": "#38c9a0",
    "demo-visitor": "#f5b73b",
}
MODEL_COLORS = {
    "openai/gpt-oss-20b": "#4f9cf9",
    "openai/gpt-oss-120b": "#9b7cf6",
    "mock": "#8892a0",
}
SPARE_COLORS = ["#6bd0ff", "#ffa56b", "#c7e66b", "#ff8fd1"]
STATUS_COLORS = {"OK": "#3ecf8e", "Near cap": "#f5b73b", "CAP REACHED": "#f26d6d"}


def team_color(name: str) -> str:
    return TEAM_COLORS.get(name) or SPARE_COLORS[zlib.crc32(str(name).encode()) % len(SPARE_COLORS)]


def model_color(name: str) -> str:
    return MODEL_COLORS.get(name) or SPARE_COLORS[zlib.crc32(str(name).encode()) % len(SPARE_COLORS)]


def esc(x) -> str:
    return htmllib.escape(str(x))


def money(x: float, places: int = 6) -> str:
    return f"${x:,.{places}f}"


st.html("""<style>
.pill{display:inline-flex;align-items:center;border:1px solid #34404f;border-radius:999px;padding:3px 12px;font-size:13px;color:#c9d1dc;margin:0 8px 6px 0}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px;flex:0 0 auto}
.bar{height:10px;background:#2c333d;border-radius:6px;overflow:hidden}
.bar>div{height:100%;border-radius:6px}
.caprow{display:grid;grid-template-columns:18px 118px minmax(110px,1fr) auto auto auto;align-items:center;gap:10px;margin:10px 0}
@media (max-width:900px){.caprow{grid-template-columns:18px 1fr auto;}}
</style>""")


@st.cache_data(ttl=5, show_spinner=False)
def cached_load():
    return dd.load_data()


@st.cache_data(ttl=ANALYSIS_TTL_S, show_spinner="Analyzing requests...")
def run_analyses() -> dict:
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


@st.cache_data(ttl=30, show_spinner=False)
def gateway_status() -> dict:
    t0 = time.monotonic()
    try:
        r = httpx.get(f"{GATEWAY_URL}/health", timeout=4)
        r.raise_for_status()
        info = r.json()
        return {
            "up": True,
            "ms": int((time.monotonic() - t0) * 1000),
            "mock": info.get("mock_llm"),
            "chain": info.get("provider_chain", []),
        }
    except Exception:
        return {"up": False}


def visible(x):
    return None if x is None else {**x, "recommendations": [r for r in x["recommendations"] if r["team"] not in HIDDEN_TEAMS]}


def safe_snapshot(live_enabled: bool, fallback_df, fallback_teams):
    if not live_enabled:
        return fallback_df, fallback_teams, None
    try:
        return cached_load()
    except Exception as exc:
        return fallback_df, fallback_teams, f"Showing cached data ({exc!r})"


def style_fig(fig, height=260):
    fig.update_layout(
        height=height,
        margin=dict(l=8, r=8, t=8, b=8),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font_color="#c9d1dc",
        showlegend=False,
        yaxis=dict(title="USD (list price)", gridcolor="#2c333d"),
        xaxis=dict(title=""),
    )
    return fig


def bar_chart(df: pd.DataFrame, col: str, color_fn, key: str):
    fig = go.Figure(
        go.Bar(
            x=df[col],
            y=df["cost_usd"],
            marker_color=[color_fn(v) for v in df[col]],
            marker_opacity=[1.0 if i == 0 else 0.55 for i in range(len(df))],
            hovertemplate="%{x}: $%{y:.6f}<extra></extra>",
        )
    )
    st.plotly_chart(style_fig(fig), width="stretch", key=key)


def set_prompt(text: str):
    st.session_state["prompt_text"] = text


# ---------- sidebar ----------
with st.sidebar:
    st.header("Controls")
    window_label = st.selectbox("Time window", list(WINDOWS), index=3, key="window")
    live = st.toggle("Live view (refresh every 5 s)", value=True, key="live")
    st.caption(
        "Updates automatically: cards, charts and caps every 5 s, savings analysis every 10 minutes. "
        "Costs are at list price; real spend on the free tier is $0."
    )

# ---------- data ----------
try:
    df_all, teams, stale = cached_load()
except Exception as e:
    st.error(f"No data available: the database is unreachable and there is no cached snapshot yet. ({e!r})")
    st.stop()

# ---------- header ----------
st.title("AI Cost Control Platform")
st.caption(
    "Every AI request passes through one gateway that checks the team's key, enforces a daily cap, "
    "calls the AI provider (with fallbacks) and records the cost."
)
_stt = gateway_status()
dot_color = "#3ecf8e" if _stt["up"] else "#f5b73b"
status_label = "Gateway awake" if _stt["up"] else "Gateway waking up"
st.html(
    f'<span class="pill"><span class="dot" style="background:{dot_color}"></span>{status_label}</span>'
    '<span class="pill">Free-tier demo</span><span class="pill">Costs at list price</span>'
)
if stale:
    st.warning(stale)


# ---------- KPI cards ----------
@st.fragment(run_every="5s" if live else None)
def kpi_row():
    data, _, _ = safe_snapshot(live, df_all, teams)
    d = dd.filter_window(data, WINDOWS[window_label])
    k = dd.kpis(d)
    res = run_analyses()
    hl = dd.headline(data, visible(res.get("cache")), visible(res.get("model")))
    cards = st.columns(5)
    with cards[0].container(border=True):
        if hl and hl["workload_usd"] > 0:
            st.metric(
                "Savings found",
                f"~{money(hl['monthly_usd'], 4)}/mo",
                help="Estimated monthly savings from the two agents, if the observed traffic repeats daily. "
                "Excludes rogue-script and demo-visitor.",
            )
            st.caption(f"{hl['pct']:.1f}% of the workload")
        else:
            st.metric("Savings found", "Not yet", help="Appears once there is enough traffic for the agents.")
            st.caption("Needs more traffic")
    with cards[1].container(border=True):
        st.metric(
            "Spend (list price)",
            money(k["cost"]),
            help="What these requests would cost at the providers' published prices. Real spend on the free tier is $0.",
        )
    with cards[2].container(border=True):
        st.metric("Completed requests", f"{k['requests']:,}", help="Requests the gateway answered.")
    with cards[3].container(border=True):
        st.metric(
            "Rejected by caps",
            f"{k['rejected']:,}",
            help="Requests stopped because the team had used its daily spending cap. They cost nothing.",
        )
    with cards[4].container(border=True):
        st.metric(
            "Degraded replies",
            f"{k['degraded']:,}",
            help="Answers from the offline fallback because the AI providers were unavailable.",
        )


kpi_row()
left, right = st.columns([2.2, 1], gap="large")


# ---------- left: live overview ----------
@st.fragment(run_every="5s" if live else None)
def overview():
    data, _teams, _ = safe_snapshot(live, df_all, teams)
    d = dd.filter_window(data, WINDOWS[window_label])
    if d.empty:
        st.info("No requests in this window yet. The daily simulation run will fill this in.")
        return
    c1, c2 = st.columns(2)
    with c1.container(border=True):
        st.subheader("Spend by team")
        bar_chart(dd.spend_by(d, "team"), "team", team_color, "chart_team")
    with c2.container(border=True):
        st.subheader("Spend by model")
        bar_chart(dd.spend_by(d, "model"), "model", model_color, "chart_model")

    with st.container(border=True):
        st.subheader("Spend over time")
        ts = dd.time_series(d)
        fig = px.area(
            ts,
            x="bucket",
            y="cost_usd",
            color="team",
            labels={"cost_usd": "USD (list price)", "bucket": ""},
            color_discrete_map={t: team_color(t) for t in ts["team"].unique()},
        )
        fig.update_layout(
            height=280,
            margin=dict(l=8, r=8, t=8, b=8),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            font_color="#c9d1dc",
            legend_title_text="",
        )
        fig.update_yaxes(gridcolor="#2c333d")
        st.plotly_chart(fig, width="stretch", key="chart_time")

    with st.container(border=True):
        st.subheader("Daily caps (UTC day)")
        st.caption(f"Caps reset in {dd.reset_countdown()} (at 00:00 UTC). Sorted by percent used.")
        caps = dd.caps_table(data, _teams).sort_values("pct_of_cap", ascending=False)
        for _, r in caps.iterrows():
            col = STATUS_COLORS[r["status"]]
            pct_w = min(100, r["pct_of_cap"] * 100)
            st.html(
                f'<div class="caprow">'
                f'<span class="dot" style="background:{team_color(r["team"])}"></span>'
                f'<span style="font-weight:600">{esc(r["team"])}</span>'
                f'<div class="bar"><div style="width:{pct_w:.0f}%;background:{col}"></div></div>'
                f'<span style="font-size:13px;white-space:nowrap">{money(r["spent_today_usd"])} / {money(r["cap_usd"], 4)} ({r["pct_of_cap"]:.0%})</span>'
                f'<span style="color:{col};font-weight:600;font-size:13px;white-space:nowrap">{esc(r["status"])}</span>'
                f'<span style="font-size:13px;color:#a9b1bd;white-space:nowrap">{int(r["rejected_today"])} rejected</span>'
                f"</div>"
            )

    with st.container(border=True):
        st.subheader("Recent requests")
        st.caption("The latest requests the gateway handled (prompt text is never shown here).")
        st.dataframe(dd.recent_requests(d), width="stretch", hide_index=True)


# ---------- left: savings & evidence ----------
@st.fragment(run_every="60s")
def savings():
    data, _, _ = safe_snapshot(True, df_all, teams)
    res = run_analyses()
    cache_res, model_res = visible(res.get("cache")), visible(res.get("model"))
    if cache_res is None and model_res is None:
        st.info("Analysis is not available right now (database unreachable). It retries automatically.")
        return
    st.caption(f"Both analyses re-run automatically about every {ANALYSIS_TTL_S // 60} minutes.")

    hl = dd.headline(data, cache_res, model_res)
    if hl and hl["workload_usd"] > 0:
        st.success(
            f"**About {money(hl['monthly_usd'], 4)}/month off a {money(hl['workload_usd'])} workload: "
            f"a {hl['pct']:.1f}% reduction**, traced request by request below."
        )
        note = (
            "Excludes rogue-script (its loop is stopped by the spending cap) and demo-visitor (shared visitor demo traffic). "
            "Monthly figure assumes the observed traffic repeats daily. Costs at list price."
        )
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
            st.caption(
                f"Analyzed {cache_res['generated_at']} | {s['analyzed_requests']} requests | "
                f"{s['duplicate_groups']} repeated prompts | would save {money(s['savings_usd'])} "
                f"({s['savings_pct_of_workload']}% of all analyzed spend)"
            )
            for r in cache_res["recommendations"]:
                tag = " (excluded from headline: stopped by its cap)" if r["team"] in dd.EXCLUDED_FROM_HEADLINE else ""
                with st.container(border=True):
                    st.markdown(f"**#{r['rank']} {r['team']}**: \"{r['prompt_preview']}\" was sent **{r['occurrences']} times**{tag}")
                    st.write(
                        f"Serving requests 2 to {r['occurrences']} from a cache would have saved **{money(r['savings_usd'])}** "
                        f"(about {money(r['savings_monthly_usd'], 4)}/month). This prompt is {r['share_of_team_spend_pct']}% of the team's spend."
                    )
                    with st.expander("Evidence"):
                        ev = r["evidence"]
                        st.write("The first request pays; these later identical requests would have been free:")
                        st.dataframe(pd.DataFrame(ev["served_from_cache_instead"]), width="stretch", hide_index=True)
                        st.caption(
                            f"Paid request: {ev['paid_request']['id']} at {ev['paid_request']['at']}. "
                            f"{ev['total_requests_in_group']} requests share prompt hash {r['prompt_hash']}."
                        )
                        st.caption(r["caveat"])
    with tab2:
        if not model_res:
            st.info("Agent 2 has no result yet.")
        else:
            s = model_res["summary"]
            st.caption(
                f"Analyzed {model_res['generated_at']} | {s['groups_flagged']} flagged | "
                f"{s['groups_already_cheapest']} already on the cheapest model | {s['groups_not_simple']} too complex to downgrade"
            )
            for r in model_res["recommendations"]:
                with st.container(border=True):
                    st.markdown(f"**#{r['rank']} {r['team']} / {r['feature']}**: {r['current_model']} to {r['suggested_model']}")
                    st.write(
                        f"{r['requests']} short requests (median {r['median_tokens_in']} tokens in, {r['median_tokens_out']} out) cost "
                        f"{money(r['cost_now_usd'])} now and would cost {money(r['cost_on_suggested_usd'])} on the cheaper model: "
                        f"**saves {money(r['savings_usd'])} ({r['savings_pct_of_group']}%)**, about {money(r['savings_monthly_usd'], 4)}/month."
                    )
                    with st.expander("Evidence"):
                        st.dataframe(pd.DataFrame(r["evidence"]["sample_requests"]), width="stretch", hide_index=True)
                        p = r["prices_per_1m_tokens"]
                        st.caption(
                            f"List prices per 1M tokens (input/output): {r['current_model']} ${p['current']['input_per_m']}/${p['current']['output_per_m']}; "
                            f"{r['suggested_model']} ${p['suggested']['input_per_m']}/${p['suggested']['output_per_m']}."
                        )
                        st.warning(r["caveat"])
            for n in model_res.get("not_flagged", []):
                st.caption(f"Not flagged: {n['team']} / {n['feature']} on {n['model']}: {n['reason']}")


# ---------- left: guide ----------
def guide():
    st.subheader("How to explore this demo (30 seconds)")
    st.markdown(
        "1. **Try it live** (right panel): send a prompt through the real gateway.\n"
        "2. Watch **Spend by team** and **Daily caps** update by themselves (the `demo-visitor` team is you).\n"
        "3. Keep sending: once the shared daily demo budget is used, the gateway **rejects** requests. That is the cap working.\n"
        "4. Open **Savings & evidence**: two agents find repeated prompts and over-powered models, with the evidence."
    )
    st.subheader("The simulated teams")
    st.markdown(
        "- **support-bot:** many repeated FAQ questions, which Agent 1 finds.\n"
        "- **email-drafter:** short drafts on the expensive model, which Agent 2 finds.\n"
        "- **rogue-script:** a buggy loop that hits its cap, which shows the gateway acting.\n"
        "- **demo-visitor:** requests sent from this page."
    )
    st.subheader("Glossary")
    st.markdown(
        "- **List price:** the provider's published price per token. The project runs on free tiers, so real spend is $0; "
        "list price shows what the same traffic would cost on a paid plan.\n"
        "- **Daily cap:** the most a team may spend per UTC day. After that the gateway rejects its requests at no cost.\n"
        "- **Degraded reply:** an answer from the offline fallback, used when the AI providers fail.\n"
        "- **Cacheable (repeated) prompt:** the same question sent 3 or more times. Only the first needs a paid call.\n"
        "- **Overkill model:** an expensive model doing a short, simple job a cheaper one could do.\n"
        "- **Saving:** always a cost estimate. Whether the cheaper model answers as well is not verified."
    )


# ---------- right: try it live ----------
def demo_budget_gauge(caps_df: pd.DataFrame):
    row = caps_df[caps_df["team"] == "demo-visitor"]
    if row.empty:
        return
    r = row.iloc[0]
    pct = min(100.0, r["pct_of_cap"] * 100)
    col = STATUS_COLORS[r["status"]]
    fig = go.Figure(
        go.Indicator(
            mode="gauge+number",
            value=pct,
            number={"suffix": "%", "font": {"size": 30}},
            gauge={"axis": {"range": [0, 100]}, "bar": {"color": col}, "bgcolor": "#2c333d", "borderwidth": 0},
        )
    )
    fig.update_layout(height=170, margin=dict(l=20, r=20, t=10, b=0), paper_bgcolor="rgba(0,0,0,0)", font_color="#c9d1dc")
    st.plotly_chart(fig, width="stretch", key="demo_gauge")
    st.caption(
        f"Shared demo budget used today: {money(r['spent_today_usd'])} of {money(r['cap_usd'], 4)} "
        f"(UTC day, resets in {dd.reset_countdown()}). May lag a few seconds."
    )


def render_result(res, caps_df: pd.DataFrame):
    kind = res["kind"]
    if kind == "cap":
        st.warning(
            f"**Rejected: the spending cap is working.**  \nThe gateway said: \"{res['detail']}\"  \n"
            f"It refused this request before calling any provider, so it cost nothing. "
            f"The shared demo budget resets in {res['wait']}."
        )
        return
    if kind == "err":
        st.error(res["msg"])
        return
    h, text, degraded = res["headers"], res["text"], res["degraded"]
    if degraded:
        st.warning(f"Fallback reply (not from a real AI model):  \n{text}")
    else:
        st.success(text or "(The model used its whole token budget thinking. Try a shorter question.)")
    m1, m2, m3 = st.columns(3)
    m1.metric("Cost (list price)", f"${h.get('x-gateway-cost-usd')}")
    m2.metric("Speed", f"{h.get('x-gateway-latency-ms')} ms")
    m3.metric("Provider", h.get("x-gateway-provider"))
    row = caps_df[caps_df["team"] == "demo-visitor"]
    cap_line = f"{money(row.iloc[0]['spent_today_usd'])} of {money(row.iloc[0]['cap_usd'], 4)} used" if not row.empty else "checked"
    st.markdown("**Request journey**")
    st.markdown(
        f"1. **Key accepted:** team {h.get('x-gateway-team')}\n"
        f"2. **Cap checked:** {cap_line}\n"
        f"3. **Provider answered:** {h.get('x-gateway-provider')} ({h.get('x-gateway-model')})\n"
        f"4. **Logged:** appears in the charts and Recent requests"
    )
    if degraded:
        st.info(
            "Every AI provider was unavailable (or out of free quota) just now, so the gateway answered from its "
            "**offline fallback**: a canned reply at zero cost, flagged as degraded. This is the fallback chain "
            "doing its job, not a bug. Try again in a little while for a real answer."
        )
    elif h.get("x-gateway-provider") == "gemini":
        st.info(
            "The main provider (Groq) was unavailable or rate-limited, so the gateway **switched to its backup "
            "provider (Gemini)** automatically. Your answer is real."
        )


def try_it_section():
    with st.container(border=True):
        st.subheader("Try it live")
        if not DEMO_KEY:
            st.info("The live demo is not configured on this deployment.")
            return
        sends = st.session_state.get("sends", 0)
        stt = gateway_status()
        if stt["up"]:
            st.caption(
                f"Gateway awake ({stt['ms']} ms). Providers: {' > '.join(stt['chain'])}"
                + (" (offline mock mode)" if stt["mock"] else "")
            )
        else:
            st.caption("Gateway waking up. It runs on a free server that sleeps when idle, so your first send can take about a minute.")
        st.caption(
            "Your prompt goes through the real gateway as team 'demo-visitor' (a small shared daily budget). "
            f"Max {MAX_SENDS_PER_SESSION} requests per visit. Please don't enter personal information."
        )
        if "prompt_text" not in st.session_state:
            st.session_state["prompt_text"] = next(iter(SAMPLE_PROMPTS.values()))
        st.markdown("**Pick a sample prompt, or write your own:**")
        items = list(SAMPLE_PROMPTS.items())
        for row_idx in range(0, len(items), 2):
            cols = st.columns(2)
            for col, (label, text) in zip(cols, items[row_idx : row_idx + 2]):
                col.button(label, key=f"sample_{label}", width="stretch", on_click=set_prompt, args=(text,))
        with st.form("try_it"):
            prompt = st.text_area("Prompt", key="prompt_text", max_chars=300, height=90)
            go_btn = st.form_submit_button("Send through the gateway", disabled=sends >= MAX_SENDS_PER_SESSION)
        if sends >= MAX_SENDS_PER_SESSION:
            st.caption("You've used your demo requests for this visit. Reload the page to start a new visit.")
        if go_btn and prompt.strip():
            st.session_state["sends"] = sends + 1
            with st.spinner("Sending... (if the free server was asleep this can take about a minute)"):
                try:
                    r = httpx.post(
                        f"{GATEWAY_URL}/v1/chat/completions",
                        timeout=150,
                        json={"messages": [{"role": "user", "content": prompt.strip()}], "max_tokens": 300},
                        headers={"Authorization": f"Bearer {DEMO_KEY}", "X-Feature": "visitor-demo"},
                    )
                except httpx.HTTPError:
                    r = None
            if r is None:
                st.session_state["last_result"] = {
                    "kind": "err",
                    "msg": "Could not reach the gateway. The free server may still be waking up: try again in a minute.",
                }
            elif r.status_code == 200:
                text = (r.json()["choices"][0]["message"].get("content") or "").strip()
                st.session_state["last_result"] = {
                    "kind": "ok",
                    "text": text,
                    "headers": dict(r.headers),
                    "degraded": r.headers.get("x-gateway-degraded") == "true",
                }
            elif r.status_code == 429:
                try:
                    detail = r.json()["error"]["message"]
                except Exception:
                    detail = "Daily spending cap reached."
                st.session_state["last_result"] = {
                    "kind": "cap",
                    "detail": detail,
                    "wait": dd.reset_countdown(int(r.headers.get("retry-after", 0)) or None),
                }
            elif r.status_code in (401, 503):
                st.session_state["last_result"] = {
                    "kind": "err",
                    "msg": "The gateway could not verify the demo key right now. Please try again shortly.",
                }
            else:
                st.session_state["last_result"] = {"kind": "err", "msg": f"Unexpected response ({r.status_code})."}
            cached_load.clear()
        data, _teams, _ = safe_snapshot(True, df_all, teams)
        caps_df = dd.caps_table(data, _teams)
        if st.session_state.get("last_result"):
            render_result(st.session_state["last_result"], caps_df)
        st.caption("Tip: send the same prompt a few times and watch the spend rise. Keep going to see the spending cap reject requests.")
        demo_budget_gauge(caps_df)


# ---------- layout ----------
with left:
    tab_over, tab_sav, tab_guide = st.tabs(["Live overview", "Savings & evidence", "Guide"])
    with tab_over:
        overview()
    with tab_sav:
        savings()
    with tab_guide:
        guide()
with right:
    try_it_section()

st.divider()
st.caption(f"Page loaded {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC")