"""CostGate dashboard: spend, caps, recommendations and a live demo panel. Nothing needs a click:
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

ASSETS = ROOT / "assets"
st.set_page_config(page_title="CostGate", page_icon=str(ASSETS / "costgate-icon.png"), layout="wide")
st.logo(str(ASSETS / "costgate-logo.svg"), icon_image=str(ASSETS / "costgate-icon.svg"))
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
TEAM_COLORS = {"support-bot": "#2FB8AC", "email-drafter": "#7FDAD0", "rogue-script": "#F2491E",
               "sales-bot": "#BDB8AE", "demo-visitor": "#EDE8DE"}
MODEL_COLORS = {"openai/gpt-oss-20b": "#2FB8AC", "openai/gpt-oss-120b": "#F2491E", "mock": "#8A857D"}
SPARE_COLORS = ["#7FDAD0", "#BDB8AE", "#8A857D", "#EDE8DE"]
STATUS_COLORS = {"OK": "#2FB8AC", "Near cap": "#EDE8DE", "CAP REACHED": "#F2491E"}


def team_color(name: str) -> str:
    return TEAM_COLORS.get(name) or SPARE_COLORS[zlib.crc32(str(name).encode()) % len(SPARE_COLORS)]


def model_color(name: str) -> str:
    return MODEL_COLORS.get(name) or SPARE_COLORS[zlib.crc32(str(name).encode()) % len(SPARE_COLORS)]


def esc(x) -> str:
    return htmllib.escape(str(x))


def money(x: float, places: int = 6) -> str:
    return f"${x:,.{places}f}"


def dot(color: str, pulse: bool = False) -> str:
    cls = ' class="cg-pulse"' if pulse else ""
    return f'<span{cls} style="display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px;background:{color}"></span>'


def pill(text: str, dot_color: str | None = None, pulse: bool = False) -> str:
    return ('<span style="display:inline-block;border:1px solid #2C2A27;border-radius:999px;padding:3px 12px;'
            f'font-size:13px;color:#BDB8AE;margin:0 8px 6px 0">{dot(dot_color, pulse) if dot_color else ""}{esc(text)}</span>')


def tag(text: str) -> None:
    st.html(f'<div style="font-size:11px;letter-spacing:.12em;font-weight:700;color:#F2491E">{esc(text)}</div>')


def bar(pct: float, color: str) -> str:
    return ('<div style="height:10px;background:#2C2A27;border-radius:6px;overflow:hidden;flex:1;min-width:120px">'
            f'<div style="width:{max(0, min(100, pct)):.0f}%;height:100%;background:{color};border-radius:6px"></div></div>')


# Small, optional animations. Core styling is inline, so the page works even if this block is ignored.
st.html("""<style>
@keyframes cgFade{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
@keyframes cgTravel{0%{left:18px;opacity:0}10%{opacity:1}90%{opacity:1}100%{left:calc(100% - 30px);opacity:0}}
@keyframes cgPulse{0%,100%{box-shadow:0 0 0 0 rgba(47,184,172,.6)}70%{box-shadow:0 0 0 8px rgba(47,184,172,0)}}
@keyframes cgGlow{0%,100%{box-shadow:0 0 0 rgba(242,73,30,0)}50%{box-shadow:0 0 22px rgba(242,73,30,.38)}}
.cg-fade{animation:cgFade .6s ease-out both}
.cg-step{animation:cgFade .5s ease-out both}
.cg-travel{animation:cgTravel 4.5s linear infinite}
.cg-pulse{animation:cgPulse 1.8s ease-out infinite}
[role="tab"][aria-selected="true"]{color:#7DD3FC !important}
[data-baseweb="tab-highlight"]{background-color:#7DD3FC !important}
button[data-testid^="stBaseButton"]:hover,button[data-testid^="stBaseButton"]:focus-visible{border-color:#7DD3FC !important;color:#7DD3FC !important}
.stFormSubmitButton button:hover{background:#7DD3FC !important;border-color:#7DD3FC !important;color:#0B0B0B !important}
.st-key-sample_selected button{border-color:#7DD3FC !important;color:#7DD3FC !important;background:rgba(125,211,252,.12) !important}
.st-key-kpi_savings{border-color:#F2491E !important;animation:cgGlow 3.4s ease-in-out infinite}
.st-key-try_panel{border:1px solid #F2491E !important;animation:cgGlow 4.2s ease-in-out infinite}
div[data-testid="stVerticalBlockBorderWrapper"]{transition:box-shadow .25s ease}
div[data-testid="stVerticalBlockBorderWrapper"]:hover{box-shadow:0 8px 24px rgba(0,0,0,.45)}
@media (prefers-reduced-motion:reduce){*{animation:none !important;transition:none !important}}
</style>""")


def hero() -> None:
    nodes = ["App", "Key check", "Spend cap", "AI provider", "Cost log"]
    nodes_html = "".join(
        '<div style="text-align:center;width:84px"><div style="width:36px;height:36px;border-radius:50%;background:#1C1C1C;'
        f'border:2px solid #F2491E;display:flex;align-items:center;justify-content:center;margin:0 auto;font-weight:700">{i + 1}</div>'
        f'<div style="font-size:12px;color:#BDB8AE;margin-top:8px">{esc(n)}</div></div>' for i, n in enumerate(nodes))
    pillars = [("CONTROLS", "Daily caps stop runaway spend."), ("SURVIVES", "Groq, then Gemini, then an offline fallback."),
               ("RECORDS", "Every request costed and logged."), ("OPTIMIZES", "Agents find repeated prompts and overkill models.")]
    pillars_html = "".join(
        '<div style="flex:1;min-width:150px"><div style="font-size:11px;letter-spacing:.12em;font-weight:700;color:#F2491E">'
        f'{t}</div><div style="font-size:14px;color:#BDB8AE;margin-top:2px">{esc(d)}</div></div>' for t, d in pillars)
    st.html(
        '<div class="cg-fade" style="background:linear-gradient(135deg,#1C1C1C,#0B0B0B);border:1px solid #2C2A27;border-radius:16px;padding:26px 32px">'
        '<div style="display:flex;gap:32px;flex-wrap:wrap;align-items:center;justify-content:space-between">'
        '<div style="max-width:520px"><div style="font-size:13px;letter-spacing:.1em;text-transform:uppercase;color:#F2491E;font-weight:700">AI spend control</div>'
        '<div style="font-size:34px;font-weight:800;line-height:1.12;margin:6px 0 10px;color:#EDE8DE">Every AI request passes through '
        '<span style="color:#F2491E">one gate</span>.</div>'
        '<div style="color:#BDB8AE;font-size:16px;line-height:1.5">CostGate caps what each team can spend, keeps answering when providers fail, '
        'and finds the waste. Send a request in the panel on the right and watch it happen.</div></div>'
        '<div style="flex:1;min-width:380px;max-width:560px"><div style="position:relative;padding-top:6px">'
        '<div style="position:absolute;top:24px;left:18px;right:18px;height:2px;background:#2C2A27"></div>'
        '<div class="cg-travel" style="position:absolute;top:19px;left:18px;width:12px;height:12px;border-radius:50%;background:#EDE8DE;box-shadow:0 0 12px #F2491E"></div>'
        f'<div style="display:flex;justify-content:space-between;position:relative">{nodes_html}</div></div></div></div>'
        f'<div style="display:flex;gap:24px;flex-wrap:wrap;margin-top:22px;border-top:1px solid #2C2A27;padding-top:16px">{pillars_html}</div></div>')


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


def visible(x):
    return None if x is None else {**x, "recommendations": [r for r in x["recommendations"] if r["team"] not in HIDDEN_TEAMS]}


def style_fig(fig, height=260):
    fig.update_layout(height=height, margin=dict(l=8, r=8, t=8, b=8), paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="rgba(0,0,0,0)", font_color="#BDB8AE", showlegend=False,
                      yaxis=dict(title="USD (list price)", gridcolor="#2C2A27"), xaxis=dict(title=""))
    return fig


def bar_chart(df: pd.DataFrame, col: str, color_fn, key: str):
    """Bar chart with fixed colors per team/model; the top bar is highlighted, the rest dimmed."""
    fig = go.Figure(go.Bar(x=df[col], y=df["cost_usd"], marker_color=[color_fn(v) for v in df[col]],
                           marker_opacity=[1.0 if i == 0 else 0.55 for i in range(len(df))],
                           hovertemplate="%{x}: $%{y:.6f}<extra></extra>"))
    st.plotly_chart(style_fig(fig), width="stretch", key=key)


# ---------- sidebar ----------
with st.sidebar:
    st.header("Controls")
    window_label = st.selectbox("Time window", list(WINDOWS), index=3, key="window")
    live = st.toggle("Live view (refresh every 5 s)", value=True, key="live")
    st.caption("Updates automatically: cards, charts and caps every 5 s, savings analysis every 10 minutes. "
               "Costs are at list price; real spend on the free tier is $0.")

# ---------- data ----------
try:
    df_all, teams, stale = cached_load()
except Exception as e:
    st.error(f"No data available: the database is unreachable and there is no cached snapshot yet. ({e!r})")
    st.stop()

# ---------- header ----------
st.title("CostGate")
st.caption("AI cost control: every AI request passes through one gateway that checks the team's key, enforces a daily cap, "
           "calls the AI provider (with fallbacks) and records the cost.")
_stt = gateway_status()
st.html(pill("Gateway awake" if _stt["up"] else "Gateway waking up", "#2FB8AC" if _stt["up"] else "#EDE8DE", pulse=bool(_stt["up"]))
        + (pill("Live view on", "#2FB8AC", pulse=True) if live else "") + pill("Free-tier demo") + pill("Costs at list price"))
if stale:
    st.warning(stale)
hero()


# ---------- KPI cards ----------
@st.fragment(run_every="5s" if live else None)
def kpi_row():
    data = cached_load()[0] if live else df_all
    d = dd.filter_window(data, WINDOWS[window_label])
    k = dd.kpis(d)
    res = run_analyses()
    hl = dd.headline(data, visible(res.get("cache")), visible(res.get("model")))
    cards = st.columns(5)
    with cards[0].container(border=True, key="kpi_savings"):
        tag("OPTIMIZES")
        if hl and hl["workload_usd"] > 0:
            st.metric("Savings found", f"~{money(hl['monthly_usd'], 4)}/mo",
                      help="Estimated monthly savings from the two agents, if the observed traffic repeats daily. "
                           "Excludes rogue-script and demo-visitor.")
            st.caption(f"{hl['pct']:.1f}% of the workload")
        else:
            st.metric("Savings found", "Not yet", help="Appears once there is enough traffic for the agents.")
            st.caption("Needs more traffic")
    with cards[1].container(border=True):
        tag("RECORDS")
        st.metric("Spend (list price)", money(k["cost"]),
                  help="What these requests would cost at the providers' published prices. Real spend on the free tier is $0.")
    with cards[2].container(border=True):
        tag("RECORDS")
        st.metric("Completed requests", f"{k['requests']:,}", help="Requests the gateway answered.")
    with cards[3].container(border=True):
        tag("CONTROLS")
        st.metric("Rejected by caps", f"{k['rejected']:,}",
                  help="Requests stopped because the team had used its daily spending cap. They cost nothing.")
    with cards[4].container(border=True):
        tag("SURVIVES")
        st.metric("Degraded replies", f"{k['degraded']:,}",
                  help="Answers from the offline fallback because the AI providers were unavailable.")


kpi_row()
left, right = st.columns([2.2, 1], gap="large")


# ---------- left: live overview ----------
@st.fragment(run_every="5s" if live else None)
def overview():
    data, _teams, _ = (df_all, teams, None) if not live else cached_load()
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
        fig = px.area(ts, x="bucket", y="cost_usd", color="team", labels={"cost_usd": "USD (list price)", "bucket": ""},
                      color_discrete_map={t: team_color(t) for t in ts["team"].unique()})
        fig.update_layout(height=280, margin=dict(l=8, r=8, t=8, b=8), paper_bgcolor="rgba(0,0,0,0)",
                          plot_bgcolor="rgba(0,0,0,0)", font_color="#BDB8AE", legend_title_text="")
        fig.update_yaxes(gridcolor="#2C2A27")
        st.plotly_chart(fig, width="stretch", key="chart_time")

    with st.container(border=True):
        st.subheader("Daily caps (UTC day)")
        st.caption(f"Caps reset in {dd.reset_countdown()} (at 00:00 UTC). Sorted by percent used.")
        caps = dd.caps_table(data, _teams).sort_values("pct_of_cap", ascending=False)
        for _, r in caps.iterrows():
            col = STATUS_COLORS[r["status"]]
            st.html(
                '<div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:12px 0">'
                f'{dot(team_color(r["team"]))}<span style="width:110px;font-weight:600">{esc(r["team"])}</span>'
                f'{bar(r["pct_of_cap"] * 100, col)}'
                f'<span style="font-size:13px;min-width:200px">{money(r["spent_today_usd"])} of {money(r["cap_usd"], 4)} ({r["pct_of_cap"]:.0%})</span>'
                f'<span style="color:{col};font-weight:600;font-size:13px;min-width:100px">{esc(r["status"])}</span>'
                f'<span style="font-size:13px;color:#A8A39A">{int(r["rejected_today"])} rejected today</span></div>')

    with st.container(border=True):
        st.subheader("Recent requests")
        st.caption("The latest requests the gateway handled (prompt text is never shown here).")
        st.dataframe(dd.recent_requests(d), width="stretch", hide_index=True)


# ---------- left: savings & evidence ----------
@st.fragment(run_every="60s")
def savings():
    try:
        data, _t, _s = cached_load()
    except Exception:
        data = df_all
    res = run_analyses()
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


# ---------- left: guide ----------
def guide():
    st.subheader("How to explore this demo (30 seconds)")
    st.markdown(
        "1. **Try it live** (right panel): send a prompt through the real gateway.\n"
        "2. Watch **Spend by team** and **Daily caps** update by themselves (the `demo-visitor` team is you).\n"
        "3. Keep sending: once the shared daily demo budget is used, the gateway **rejects** requests. That is the cap working.\n"
        "4. Open **Savings & evidence**: two agents find repeated prompts and over-powered models, with the evidence.")
    st.subheader("The simulated teams")
    st.markdown(
        "- **support-bot:** many repeated FAQ questions, which Agent 1 finds.\n"
        "- **email-drafter:** short drafts on the expensive model, which Agent 2 finds.\n"
        "- **rogue-script:** a buggy loop that hits its cap, which shows the gateway acting.\n"
        "- **demo-visitor:** requests sent from this page.")
    st.subheader("Glossary")
    st.markdown(
        "- **List price:** the provider's published price per token. The project runs on free tiers, so real spend is $0; "
        "list price shows what the same traffic would cost on a paid plan.\n"
        "- **Daily cap:** the most a team may spend per UTC day. After that the gateway rejects its requests at no cost.\n"
        "- **Degraded reply:** an answer from the offline fallback, used when the AI providers fail.\n"
        "- **Cacheable (repeated) prompt:** the same question sent 3 or more times. Only the first needs a paid call.\n"
        "- **Overkill model:** an expensive model doing a short, simple job a cheaper one could do.\n"
        "- **Saving:** always a cost estimate. Whether the cheaper model answers as well is not verified.")


# ---------- right: try it live ----------
def requests_left(data, caps_row):
    """Rough number of requests the shared demo budget still covers today."""
    if caps_row.empty:
        return None
    r = caps_row.iloc[0]
    left_usd = max(0.0, r["cap_usd"] - r["spent_today_usd"])
    ok = data[(~data["rejected"]) & (data["team"] == "demo-visitor") & (data["cost_usd"] > 0)]
    if ok.empty:
        ok = data[(~data["rejected"]) & (data["cost_usd"] > 0)]
    if ok.empty:
        return None
    avg = float(ok.tail(30)["cost_usd"].mean())
    return int(left_usd / avg) if avg > 0 else None


def demo_budget_gauge(data, _teams):
    row = dd.caps_table(data, _teams)
    row = row[row["team"] == "demo-visitor"]
    if row.empty:
        return
    r = row.iloc[0]
    pct = min(100.0, r["pct_of_cap"] * 100)
    col = STATUS_COLORS[r["status"]]
    fig = go.Figure(go.Indicator(mode="gauge+number", value=pct, number={"suffix": "%", "font": {"size": 30}},
                                 gauge={"axis": {"range": [0, 100]}, "bar": {"color": col}, "bgcolor": "#2C2A27", "borderwidth": 0}))
    fig.update_layout(height=170, margin=dict(l=20, r=20, t=10, b=0), paper_bgcolor="rgba(0,0,0,0)", font_color="#BDB8AE")
    st.plotly_chart(fig, width="stretch", key="demo_gauge")
    left = requests_left(data, row)
    msg = f"Shared demo budget used today: {money(r['spent_today_usd'])} of {money(r['cap_usd'], 4)} (resets in {dd.reset_countdown()})."
    if left is not None:
        msg += f" About {left} requests left." + (" Almost at the cap: the next sends may be rejected." if left <= 3 else "")
    st.caption(msg + " May lag a few seconds.")


def journey_html(steps) -> str:
    rows = "".join(
        f'<div class="cg-step" style="animation-delay:{i * 0.25}s;display:flex;gap:12px;margin:10px 0">'
        f'<span style="flex:none;width:26px;height:26px;border-radius:50%;background:#F2491E;color:#0B0B0B;font-weight:700;'
        f'display:flex;align-items:center;justify-content:center;font-size:13px">{i + 1}</span>'
        f'<div><div style="font-weight:600">{esc(t)}</div><div style="color:#A8A39A;font-size:13px">{esc(d)}</div></div></div>'
        for i, (t, d) in enumerate(steps))
    return f'<div>{rows}</div>'


def render_result(res, data, _teams):
    kind = res["kind"]
    if kind == "cap":
        st.warning(f"**Rejected: the spending cap is working.**  \nThe gateway said: \"{res['detail']}\"  \n"
                   f"It refused this request before calling any provider, so it cost nothing. "
                   f"The shared demo budget resets in {res['wait']}.")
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
    caps = dd.caps_table(data, _teams)
    row = caps[caps["team"] == "demo-visitor"]
    cap_line = (f"{money(row.iloc[0]['spent_today_usd'])} of {money(row.iloc[0]['cap_usd'], 4)} used" if not row.empty else "checked")
    st.markdown("**What just happened**")
    st.html(journey_html([("Key accepted", f"Team {h.get('x-gateway-team')}"), ("Cap checked", cap_line),
                          ("Provider answered", f"{h.get('x-gateway-provider')} ({h.get('x-gateway-model')})"),
                          ("Logged", "Appears in the charts and Recent requests")]))
    if degraded:
        st.info("Every AI provider was unavailable (or out of free quota) just now, so the gateway answered from its "
                "**offline fallback**: a canned reply at zero cost, flagged as degraded. This is the fallback chain "
                "doing its job, not a bug. Try again in a little while for a real answer.")
    elif h.get("x-gateway-provider") == "gemini":
        st.info("The main provider (Groq) was unavailable or rate-limited, so the gateway **switched to its backup "
                "provider (Gemini)** automatically. Your answer is real.")


def try_it_section():
    with st.container(border=True, key="try_panel"):
        tag("TRY IT LIVE")
        st.subheader("Send a real request through the gate")
        if not DEMO_KEY:
            st.info("The live demo is not configured on this deployment.")
            return
        sends = st.session_state.get("sends", 0)
        st.html(pill("1  Pick a prompt") + pill("2  Send") + pill("3  Watch the cap"))
        stt = gateway_status()
        if stt["up"]:
            st.caption(f"Gateway awake ({stt['ms']} ms). Providers: {' > '.join(stt['chain'])}"
                       + (" (offline mock mode)" if stt["mock"] else ""))
        else:
            st.caption("Gateway waking up. It runs on a free server that sleeps when idle, so your first send can take about a minute.")
        if "prompt_text" not in st.session_state:
            st.session_state["prompt_text"] = next(iter(SAMPLE_PROMPTS.values()))
        for (label, text), col in zip(SAMPLE_PROMPTS.items(), st.columns(2) * 2):
            holder = col.container(key="sample_selected") if text == st.session_state["prompt_text"] else col.container()
            holder.button(label, key=f"sample_{label}", width="stretch",
                          on_click=lambda t=text: st.session_state.update(prompt_text=t))
        with st.form("try_it"):
            prompt = st.text_area("Prompt (or write your own)", key="prompt_text", max_chars=300, height=90)
            go_btn = st.form_submit_button("Send through the gateway", type="primary", disabled=sends >= MAX_SENDS_PER_SESSION)
        counter = st.empty()   # filled after the send logic, so it never lags one request behind
        if sends >= MAX_SENDS_PER_SESSION:
            st.caption("You've used your demo requests for this visit. Reload the page to start a new visit.")
        st.caption("Please don't enter personal information. Your prompt goes through the real gateway as team 'demo-visitor'.")
        if go_btn and prompt.strip() and sends < MAX_SENDS_PER_SESSION:   # limit enforced here too, not only by the disabled button
            st.session_state["sends"] = sends + 1
            with st.spinner("Sending... (if the free server was asleep this can take about a minute)"):
                try:
                    r = httpx.post(f"{GATEWAY_URL}/v1/chat/completions", timeout=150,
                                   json={"messages": [{"role": "user", "content": prompt.strip()}], "max_tokens": 300},
                                   headers={"Authorization": f"Bearer {DEMO_KEY}", "X-Feature": "visitor-demo"})
                except httpx.HTTPError:
                    r = None
            if r is None:
                st.session_state["last_result"] = {"kind": "err", "msg": "Could not reach the gateway. The free server may still be waking up: try again in a minute."}
            elif r.status_code == 200:
                text = (r.json()["choices"][0]["message"].get("content") or "").strip()
                st.session_state["last_result"] = {"kind": "ok", "text": text, "headers": dict(r.headers),
                                                   "degraded": r.headers.get("x-gateway-degraded") == "true"}
            elif r.status_code == 429:
                try:
                    detail = r.json()["error"]["message"]
                except Exception:
                    detail = "Daily spending cap reached."
                st.session_state["last_result"] = {"kind": "cap", "detail": detail,
                                                   "wait": dd.reset_countdown(int(r.headers.get("retry-after", 0)) or None)}
            elif r.status_code in (401, 503):
                st.session_state["last_result"] = {"kind": "err", "msg": "The gateway could not verify the demo key right now. Please try again shortly."}
            else:
                st.session_state["last_result"] = {"kind": "err", "msg": f"Unexpected response ({r.status_code})."}
            cached_load.clear()   # so the budget gauge and journey reflect this request
        n_sent = st.session_state.get("sends", 0)
        counter.html(f'<div style="display:flex;align-items:center;gap:10px;font-size:13px;color:#A8A39A">'
                     f'<span>Sends this visit: {n_sent}/{MAX_SENDS_PER_SESSION}</span>{bar(100 * n_sent / MAX_SENDS_PER_SESSION, "#F2491E")}</div>')
        data, _teams, _ = cached_load()
        if st.session_state.get("last_result"):
            render_result(st.session_state["last_result"], data, _teams)
        st.caption("Challenge: keep sending until the spending cap rejects you.")
        demo_budget_gauge(data, _teams)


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
