"""Streamlit version of the Scope Control Agent, for Streamlit Community Cloud.

Run locally:  .venv\\Scripts\\python -m streamlit run streamlit_app.py
It uses the same agent logic as server.py (rules, request check, release check, questions, history);
only the screens are built with Streamlit. The AI key comes from the app's Secrets (OPENAIKEY) on
Streamlit Cloud, or from agent/.env on your own computer.
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

import streamlit as st

st.set_page_config(page_title="Dog Hotel Scope Control Agent", page_icon="🐾", layout="wide")

# On Streamlit Cloud the key is stored in the app's Secrets; the agent reads it from the environment.
try:
    if "OPENAIKEY" in st.secrets and not os.getenv("OPENAIKEY"):
        os.environ["OPENAIKEY"] = str(st.secrets["OPENAIKEY"])
except Exception:  # no secrets file on this computer: agent/.env is used instead
    pass

from scope_agent import audit, config, rules  # noqa: E402
from scope_agent.ingest.docs_loader import load_docs, load_uploaded  # noqa: E402
from scope_agent.ingest.jira_csv import load_jira_csv, releases_in  # noqa: E402
from scope_agent.llm import AIClient, AIError  # noqa: E402
from scope_agent.models import ReleaseContext  # noqa: E402
from scope_agent.services.health import check_release, report_markdown  # noqa: E402
from scope_agent.services.qa import ask_question  # noqa: E402
from scope_agent.services.triage import check_request  # noqa: E402

# ---------------------------------------------------------------- plain-English labels (as on the web page)

CLASS = {
    "in_scope": ("In scope", "This fits the release goal.", "success"),
    "scope_creep": ("Scope creep", "This would make the release bigger than planned.", "warning"),
    "out_of_scope": ("Out of scope", "This is not part of this release.", "error"),
    "needs_clarification": ("Needs clarification", "We need more details before deciding.", "info"),
}
ADVICE = {
    "accept_current_release": "Accept into this release",
    "defer_to_backlog": "Move to the backlog",
    "raise_change_request": "Raise a change request",
    "reject": "Reject",
}
PROBLEM = {
    "missing_acceptance_criteria": "No acceptance criteria",
    "thin_description": "Description is too short",
    "not_estimated": "No estimate",
    "too_big": "Too big for one sprint",
    "possible_duplicate": "Possible duplicate",
    "duplicate": "Possible duplicate",
    "added_after_baseline": "Added after the plan",
    "ambiguous": "Unclear wording",
    "off_goal": "Does not serve the goal",
    "unclear_value": "Unclear value",
    "hidden_dependency": "Hidden dependency",
    "other": "Other",
}
SEVERITIES = ["high", "medium", "low"]
SEV_ICON = {"high": "🔴", "medium": "🟠", "low": "🔵"}
WHO = ["Owners", "Team member", "PM / BA", "Other"]
EXAMPLE_REQUESTS = [
    ("Online payment", "The owners want customers to pay for the hotel stay online with a card when they send the booking "
                       "request, so that there are fewer no-shows.", "Owners"),
    ("Vaccination questions", "In the booking form we must ask whether the dog is vaccinated (rabies and complex vaccine) and "
                              "when, because the hotel cannot accept dogs without valid vaccinations.", "Owners"),
    ("Telegram notifications", "Can new booking requests also come to our Telegram? We read it more often than e-mail.", "Owners"),
    ("Dog of the week banner", "Let's add a 'Dog of the week' banner on the home page with one shelter dog. It would look nice.",
     "Team member"),
]
EXAMPLE_QUESTIONS = [
    "Is online payment for hotel stays in this release?",
    "Which tasks are about the booking form?",
    "What is blocking the e-mail notifications?",
    "What is the price of grooming?",
]
PAGES = ["Overview", "Check a request", "Release health", "Ask a question", "History"]
PAGE_ICONS = {"Overview": "🏠", "Check a request": "💬", "Release health": "📈", "Ask a question": "❓", "History": "🕘"}


# ---------------------------------------------------------------- what this session has loaded

def read_context_file(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def load_into_session(tickets, docs, ctx_values: dict, source: str, file_name: str) -> None:
    releases = releases_in(tickets)
    release = ctx_values.get("release") if ctx_values.get("release") in releases else (releases[0] if releases else "")
    st.session_state.data = {
        "tickets": tickets, "docs": docs, "source": source, "file_name": file_name,
        "ctx": ReleaseContext(**{**ctx_values, "release": release}),
    }
    reset_results()


def load_sample() -> None:
    sample = config.SAMPLE_DIR
    load_into_session(load_jira_csv(sample / "jira_export_sample.csv"), load_docs(sample / "docs"),
                      read_context_file(sample / "release_context.json"), "sample", "Sample data")


def load_real_if_present() -> bool:
    csvs = sorted(config.REAL_DIR.glob("*.csv")) if config.REAL_DIR.exists() else []
    if not csvs:
        return False
    load_into_session(load_jira_csv(csvs[0]), load_docs(config.REAL_DIR / "docs"),
                      read_context_file(config.REAL_DIR / "release_context.json"), "real", csvs[0].name)
    return True


def reset_results() -> None:
    st.session_state.triage = None
    st.session_state.triage_saved = ""
    st.session_state.health = None
    st.session_state.health_reviewed = False
    st.session_state.answers = []


if "data" not in st.session_state:
    if not load_real_if_present():
        load_sample()
st.session_state.setdefault("page", "Overview")
st.session_state.setdefault("request_text", "")
st.session_state.setdefault("who", "Owners")
st.session_state.setdefault("question", "")

data = st.session_state.data
tickets, docs, ctx = data["tickets"], data["docs"], data["ctx"]
titles = {t.key: t.summary for t in tickets}


def facts():
    return rules.compute_metrics(rules.in_release(tickets, ctx.release), ctx, tickets) if tickets else None


def fmt_date(d) -> str:
    return f"{d.day} {d:%b %Y}" if d else "Not set"


def fmt_num(x) -> str:
    return f"{x:g}" if isinstance(x, (int, float)) else str(x)


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def go(page: str) -> None:
    st.session_state.page = page


def ai_client() -> AIClient | None:
    """The AI client, or None with a message on the page when the key is missing."""
    if not config.api_key():
        st.error("The AI key is missing. On Streamlit Cloud add OPENAIKEY in the app's Settings › Secrets; "
                 "on your computer add it to agent/.env. The quick check works without it.")
        return None
    try:
        return AIClient()
    except AIError as e:
        st.error(str(e))
        return None


def needs_data() -> bool:
    if not tickets:
        st.info("Please load project data first on the Overview page.")
        return True
    if not ctx.release:
        st.info("Please choose a release first on the Overview page.")
        return True
    return False


def load_message(f) -> None:
    """One clear sentence about the workload, with the next step (as on the web page)."""
    r = f.load_ratio
    if r is None:
        st.info("Set the team capacity in the release settings to see if the plan fits the team.")
    elif r > 1:
        st.error(f"**Too much work.** The plan has {fmt_num(f.open_points)} points, but the team can do "
                 f"{fmt_num(f.capacity_points)}. Cut about {fmt_num(f.open_points - f.capacity_points)} points or move the deadline.")
    elif r > 0.85:
        st.warning(f"**Close to the limit.** The plan uses {round(r * 100)}% of what the team can do. Be careful with new requests.")
    else:
        st.success(f"**The plan fits the team.** It uses {round(r * 100)}% of what the team can do.")


def stat(col, label: str, value, sub: str = "") -> None:
    """A big number with a short explanation under it."""
    col.metric(label, value)
    if sub:
        col.caption(sub)


def scope_numbers(f) -> None:
    c1, c2, c3, c4 = st.columns(4)
    cap = f"of {fmt_num(f.capacity_points)} points" if f.capacity_points is not None else "no capacity set"
    stat(c1, "Planned work, points", fmt_num(f.open_points), cap)
    stat(c2, "Open tasks", f.open_tickets, f"{plural(f.unestimated_open, 'task')} without estimate")
    growth = f"+{round(f.scope_growth_pct)}% since the plan" if f.scope_growth_pct is not None else "no plan date set"
    stat(c3, "Added after the plan", len(f.added_after_baseline), growth)
    stat(c4, "Blocked tasks", len(f.open_blockers), plural(f.bugs_open, "open bug"))


# ---------------------------------------------------------------- sidebar

with st.sidebar:
    st.markdown("### 🐾 Dog Hotel\n**Scope Control Agent**")
    st.radio("Pages", PAGES, key="page", format_func=lambda p: f"{PAGE_ICONS[p]}  {p}", label_visibility="collapsed")
    st.divider()
    st.caption("Current release")
    st.markdown(f"**{ctx.release or 'No release chosen'}**")
    st.caption(f"{'Sample data' if data['source'] == 'sample' else data['file_name']} · {plural(len(tickets), 'task')}")
    if not config.api_key():
        st.warning("AI key not set: the AI checks are off. The quick check still works.")
    st.caption("The agent gives advice; the project manager decides.")

page = st.session_state.page

# ---------------------------------------------------------------- Overview

if page == "Overview":
    st.title("Overview")
    st.caption("Keep every Dog Hotel release the right size: check new requests, find weak tasks, and see if the plan fits the team.")

    with st.container(border=True):
        top, side = st.columns([3, 2])
        with top:
            st.caption("CURRENT RELEASE")
            st.subheader(ctx.release or "No release chosen")
            st.write(ctx.goal or "No release goal yet. Add it in the release settings below.")
        with side:
            days = (ctx.milestone_date - date.today()).days if ctx.milestone_date else None
            left = "" if days is None else f" · {days} days left" if days > 1 else " · 1 day left" if days == 1 \
                else " · today" if days == 0 else " · passed"
            st.markdown(f"📅 **Deadline:** {fmt_date(ctx.milestone_date)}{left}  \n"
                        f"🚩 **Plan agreed on:** {fmt_date(ctx.baseline_date)}  \n"
                        f"👥 **Team capacity:** {fmt_num(ctx.capacity_points) + ' points' if ctx.capacity_points is not None else 'Not set'}")
        f = facts()
        if f:
            scope_numbers(f)
            load_message(f)

    st.subheader("What do you want to do?")
    a, b, c = st.columns(3)
    for col, (target, text) in zip((a, b, c), [("Check a request", "Does a new idea fit this release, or is it scope creep?"),
                                               ("Release health", "Find unclear tasks, too much work and risks."),
                                               ("Ask a question", "Ask about the scope in normal words.")]):
        with col.container(border=True):
            st.markdown(f"**{PAGE_ICONS[target]} {target}**")
            st.caption(text)
            st.button(f"Open {target.lower()}", key=f"go_{target}", on_click=go, args=(target,), width="stretch")

    left, right = st.columns(2)
    with left.container(border=True):
        st.markdown("**Release settings**")
        st.caption("The agent uses these to judge new requests and the plan.")
        releases = releases_in(tickets)
        with st.form("settings"):
            release = st.selectbox("Release", releases, index=releases.index(ctx.release) if ctx.release in releases else 0)
            milestone = st.date_input("Deadline", value=ctx.milestone_date, format="DD.MM.YYYY")
            baseline = st.date_input("Plan agreed on", value=ctx.baseline_date, format="DD.MM.YYYY",
                                     help='Tasks created later count as "added after the plan"')
            goal = st.text_area("Release goal", value=ctx.goal, placeholder="What must this release achieve? One or two sentences.")
            capacity = st.number_input("Team capacity (points)", min_value=0.0, step=1.0, value=ctx.capacity_points,
                                       placeholder="e.g. 40", help="Story points the team can finish in this release")
            if st.form_submit_button("✔ Save settings", type="primary"):
                data["ctx"] = ctx.model_copy(update={"release": release, "goal": goal, "milestone_date": milestone,
                                                     "baseline_date": baseline, "capacity_points": capacity})
                reset_results()
                st.toast("Settings saved")
                st.rerun()

    with right.container(border=True):
        st.markdown("**Project data**")
        st.caption("The Jira tasks and documents the agent reads.")
        st.markdown(f"🗂️ **{'Sample data' if data['source'] == 'sample' else data['file_name']}** · "
                    f"{plural(len(tickets), 'task')} · {len(docs)} document sections")
        st.caption({"sample": "An invented Jira backlog of a small volunteer dev team, with typical scope problems.",
                    "real": "Real project data from the data/real folder."}.get(data["source"], "Your uploaded Jira export."))
        if st.button("Use sample data"):
            load_sample()
            st.toast("Sample data loaded")
            st.rerun()
        jira_file = st.file_uploader("Upload a Jira export (CSV)", type=["csv"],
                                     help="In Jira: Filters → your filter → Export → CSV (all fields)")
        doc_files = st.file_uploader("Optional: project documents (.md or .txt)", type=["md", "txt"], accept_multiple_files=True)
        if st.button("Load the uploaded files", disabled=jira_file is None):
            try:
                new_tickets = load_jira_csv(jira_file.getvalue())
            except ValueError as e:
                st.error(str(e))
            else:
                if not new_tickets:
                    st.error("No tasks were found in this file.")
                else:
                    sections = []
                    for d in doc_files or []:
                        sections.extend(load_uploaded(d.name, d.getvalue()))
                    load_into_session(new_tickets, sections, {}, "upload", jira_file.name)
                    st.toast(f"Loaded {len(new_tickets)} tasks. Now check the release settings.")
                    st.rerun()

    with st.container(border=True):
        st.markdown("**How it works**")
        s1, s2, s3 = st.columns(3)
        s1.markdown("**1 · Load the project**  \nUse the sample data or upload a Jira CSV export.")
        s2.markdown("**2 · Get advice**  \nCheck a new request, the whole release, or ask a question.")
        s3.markdown("**3 · You decide**  \nAccept, edit or reject. Every decision is saved.")
        st.caption("The agent reads your Jira tasks. First, simple rules check the facts. Then the AI gives advice in plain "
                   "words. You make the decision.")

# ---------------------------------------------------------------- Check a request

elif page == "Check a request":
    st.title("Check a new request")
    st.caption("Write the new idea or request. The agent checks it against the release goal and the team's capacity, "
               "and writes a ready task for Jira.")
    if not needs_data():
        def use_example(i: int) -> None:
            _, text, who = EXAMPLE_REQUESTS[i]
            st.session_state.request_text, st.session_state.who = text, who

        with st.container(border=True):
            st.text_area("What is the new request?", key="request_text", height=120,
                         placeholder="For example: The owners want online card payment for hotel stays.")
            st.caption("Try an example:")
            cols = st.columns(2)
            for i, (name, _, _) in enumerate(EXAMPLE_REQUESTS):
                cols[i % 2].button(name, key=f"ex_req_{i}", on_click=use_example, args=(i,), width="stretch")
            st.radio("Who asked for it?", WHO, key="who", horizontal=True)
            run = st.button("✔ Check request", type="primary")

        if run:
            if not st.session_state.request_text.strip():
                st.warning("Please write the request first.")
            else:
                ai = ai_client()
                if ai:
                    with st.spinner("Checking the request… Comparing it with the release goal and the team's capacity. "
                                    "This takes about 20 seconds."):
                        try:
                            result = check_request(st.session_state.request_text, st.session_state.who, ctx, tickets, ai)
                        except AIError as e:
                            st.error(str(e))
                        else:
                            st.session_state.triage = {"request": st.session_state.request_text, "result": result}
                            st.session_state.triage_saved = ""
                            st.session_state.story_text = result.advice.draft_story.as_text()

        t = st.session_state.triage
        if t:
            a = t["result"].advice
            label, text, kind = CLASS.get(a.classification, CLASS["needs_clarification"])
            box = getattr(st, kind)
            box(f"**Verdict: {label}.** {text}\n\n_{a.restated_request}_")
            fit = {"high": "High", "medium": "Medium", "low": "Low", "none": "None"}.get(a.goal_alignment, "")
            st.markdown(f"**Size:** {a.impact.effort} · **Risk for the deadline:** {a.impact.schedule_risk.capitalize()} · "
                        f"**Fits the goal:** {fit}")
            with st.container(border=True):
                st.markdown(f"#### Advice: {ADVICE.get(a.recommendation, a.recommendation)}")
                st.write(a.recommendation_reason)

            left, right = st.columns(2)
            with left:
                with st.container(border=True):
                    st.markdown("**ℹ️ Why**")
                    st.write(a.rationale)
                if a.trade_off:
                    with st.container(border=True):
                        st.markdown("**🧱 To make room**")
                        st.write(a.trade_off)
                with st.container(border=True):
                    st.markdown("**❓ Questions to ask**")
                    if a.clarifying_questions:
                        st.markdown("\n".join(f"{i}. {q}" for i, q in enumerate(a.clarifying_questions, 1)))
                    else:
                        st.caption("No open questions.")
            with right:
                with st.container(border=True):
                    st.markdown("**📈 Impact**")
                    if a.impact.affected_areas:
                        st.caption("Parts of the site affected")
                        st.write(", ".join(a.impact.affected_areas))
                    if a.impact.risks:
                        st.caption("Risks")
                        st.markdown("\n".join(f"- ⚠️ {r}" for r in a.impact.risks))
                with st.container(border=True):
                    st.markdown("**🔗 Related tasks in Jira**")
                    if a.related_tickets:
                        st.markdown("\n".join(f"- `{k}` {titles.get(k) or '_Not found in the export_'}" for k in a.related_tickets))
                    else:
                        st.caption("No related tasks found.")

            with st.container(border=True):
                st.markdown("**📄 Ready task for Jira**")
                st.caption("You can edit the text before you accept it.")
                st.text_area("Ready task for Jira", key="story_text", height=260, label_visibility="collapsed")

            with st.container(border=True):
                st.markdown("**Your decision**")
                st.caption(f"The AI only gives advice. You decide, and the decision is saved in History. "
                           f"Answer ready in {round(t['result'].seconds, 1)} seconds.")
                if st.session_state.triage_saved:
                    st.success(f"Decision saved: {st.session_state.triage_saved}. You can see it in History.")
                else:
                    d1, d2, d3 = st.columns(3)
                    choice = None
                    if d1.button("✔ Accept advice", type="primary", width="stretch"):
                        choice = "accepted"
                    if d2.button("✏️ Accept with my edits", width="stretch"):
                        choice = "edited"
                    if d3.button("✖ Reject advice", width="stretch"):
                        choice = "rejected"
                    if choice:
                        audit.save("request check", choice, {
                            "request": t["request"], "verdict": label, "advice": ADVICE.get(a.recommendation, a.recommendation),
                            "final_story": st.session_state.story_text, "release": ctx.release})
                        st.session_state.triage_saved = {"accepted": "advice accepted", "edited": "accepted with your edits",
                                                         "rejected": "advice rejected"}[choice]
                        st.rerun()

# ---------------------------------------------------------------- Release health

elif page == "Release health":
    st.title("Release health")
    st.caption(f"Check every task of **{ctx.release or 'the release'}**: unclear tasks, too much work, scope growth and risks.")
    if not needs_data():
        b1, b2 = st.columns(2)
        quick = b1.button("⚡ Quick check (facts only)", width="stretch")
        full = b2.button("📈 Check the release", type="primary", width="stretch")
        if quick or full:
            ai = ai_client() if full else None
            if quick or ai:
                n = len(rules.in_release(tickets, ctx.release))
                with st.spinner(f"Checking the release… Reading {n} tasks." +
                                (" The full check with the AI review takes about one minute." if full else "")):
                    try:
                        report, seconds = check_release(ctx, tickets, ai)
                    except AIError as e:
                        st.error(str(e))
                    else:
                        st.session_state.health = {"report": report, "seconds": seconds if full else 0}
                        st.session_state.health_reviewed = False

        h = st.session_state.health
        if not h:
            st.info("Press **Check the release** for the full check with the AI review (about one minute), or "
                    "**Quick check** to see only the facts in a few seconds.")
        else:
            r, m, review = h["report"], h["report"].metrics, h["report"].review
            label, advice = (("Healthy", "The plan looks good.") if r.score >= 70 else
                             ("Some risks", "Fix the risks before they grow.") if r.score >= 40 else
                             ("Needs attention", "Fix the biggest problems first."))
            with st.container(border=True):
                st.metric("Health score, of 100", r.score)
                st.progress(max(0, min(100, r.score)) / 100)
                st.markdown(f"**{label}.** {advice}")
                c1, c2, c3 = st.columns(3)
                cap = f"of {fmt_num(m.capacity_points)} points" if m.capacity_points is not None else "no capacity set"
                stat(c1, "Planned work, points", fmt_num(m.open_points), cap)
                growth = f"+{round(m.scope_growth_pct)}% scope growth" if m.scope_growth_pct is not None else "no plan date set"
                stat(c2, "Added after the plan", len(m.added_after_baseline), growth)
                stat(c3, "Blocked tasks", len(m.open_blockers),
                     f"{plural(m.bugs_open, 'open bug')} · {plural(m.unestimated_open, 'task')} without estimate")

            if review:
                n1, n2 = st.columns(2)
                with n1.container(border=True):
                    st.markdown("**🚩 What to do next**")
                    st.caption("The most important steps first.")
                    st.markdown("\n".join(f"{i}. {x}" for i, x in enumerate(review.top_actions, 1)))
                with n2.container(border=True):
                    st.markdown("**Summary**")
                    st.write(review.summary)
                    st.markdown("**Does the plan cover the goal?**")
                    st.write(review.goal_coverage)
            else:
                st.info("**This was a quick check: only the facts.** Press \"Check the release\" to get the AI summary, "
                        "the priorities and the next steps as well.")

            with st.container(border=True):
                counts = {"all": len(r.findings), **{s: sum(f.severity == s for f in r.findings) for s in SEVERITIES}}
                level = st.radio("Show problems by severity", ["all", *SEVERITIES], horizontal=True,
                                 format_func=lambda x: f"{'All' if x == 'all' else x.capitalize()} ({counts[x]})")
                shown = [f for f in r.findings if level == "all" or f.severity == level]
                groups: dict[str, list] = {}
                for f in shown:
                    groups.setdefault(f.ticket_key, []).append(f)
                order = sorted(groups.items(), key=lambda kv: (min(SEVERITIES.index(f.severity) for f in kv[1]), -len(kv[1]), kv[0]))
                st.markdown("**🚨 Problems found**")
                st.caption(f"{plural(len(shown), 'problem')} in {plural(len(order), 'task')}. Open a task to see what to do.")
                if not order:
                    st.caption("No problems at this level.")
                for key, items in order:
                    items = sorted(items, key=lambda f: SEVERITIES.index(f.severity))
                    kinds = ", ".join(dict.fromkeys(PROBLEM.get(f.type, f.type) for f in items))
                    with st.expander(f"{SEV_ICON[items[0].severity]} {key} · {titles.get(key, '')} — {plural(len(items), 'problem')} ({kinds})"):
                        for f in items:
                            st.markdown(f"{SEV_ICON[f.severity]} **{f.severity.capitalize()} · {PROBLEM.get(f.type, f.type)}** · "
                                        f"_{'AI review' if f.source == 'ai' else 'Rule'}_  \n{f.explanation}  \n"
                                        f"➜ **What to do:** {f.suggestion}")

            if review and review.moscow:
                with st.container(border=True):
                    st.markdown("**🧱 Priorities**")
                    st.caption("What to keep, and what to cut first if there is too much work.")
                    lanes = st.columns(4)
                    for col, (key, name) in zip(lanes, [("must", "Must have"), ("should", "Should have"),
                                                        ("could", "Could have"), ("wont", "Not now")]):
                        items = [p for p in review.moscow if p.moscow == key]
                        col.markdown(f"**{name}** ({len(items)})")
                        col.markdown("\n".join(f"- `{p.ticket_key}` {titles.get(p.ticket_key, '')}" for p in items) or "_Nothing here_")

            deps = review.dependency_risks if review and review.dependency_risks else m.open_blockers
            if deps:
                with st.container(border=True):
                    st.markdown(f"**🔒 {'Dependency risks' if review and review.dependency_risks else 'Blocked tasks'}**")
                    st.markdown("\n".join(f"- {x}" for x in deps))

            f1, f2, f3 = st.columns([2.2, 1, 1])
            f1.caption(f"🕒 AI review ready in {round(h['seconds'], 1)} seconds." if h["seconds"] else "⚡ Quick check: facts only, no AI.")
            name = f"scope_report_{r.release}".replace(" ", "_").replace("&", "and")
            f2.download_button("⬇ Download report", report_markdown(r), file_name=f"{name}.md", mime="text/markdown",
                               width="stretch")
            if st.session_state.health_reviewed:
                f3.success("Saved to History")
            elif f3.button("✔ I reviewed this report", width="stretch"):
                audit.save("release check", "reviewed", {"score": r.score, "problems": len(r.findings), "release": ctx.release})
                st.session_state.health_reviewed = True
                st.rerun()

# ---------------------------------------------------------------- Ask a question

elif page == "Ask a question":
    st.title("Ask a question")
    st.caption("Ask about the scope in normal words. The answer comes only from the project documents and tasks, with the sources.")
    if not needs_data():
        def use_question(i: int) -> None:
            st.session_state.question = EXAMPLE_QUESTIONS[i]

        with st.container(border=True):
            with st.form("ask", border=False):
                q, btn = st.columns([5, 1])
                q.text_input("Your question", key="question", placeholder="For example: Is online payment in this release?")
                btn.write("")
                asked = btn.form_submit_button("Ask ➤", type="primary", width="stretch")
            st.caption("Try an example:")
            cols = st.columns(2)
            for i, text in enumerate(EXAMPLE_QUESTIONS):
                cols[i % 2].button(text, key=f"ex_q_{i}", on_click=use_question, args=(i,), width="stretch")

        if asked:
            question = st.session_state.question.strip()
            if not question:
                st.warning("Please write a question first.")
            else:
                ai = ai_client()
                if ai:
                    with st.spinner("Looking in the project… Reading the documents and tasks. This takes a few seconds."):
                        try:
                            result = ask_question(question, ctx, tickets, docs, ai)
                        except AIError as e:
                            st.session_state.answers.insert(0, {"question": question, "error": str(e)})
                        else:
                            audit.save("question", "asked", {"question": question, "answer": result.answer.answer})
                            st.session_state.answers.insert(0, {"question": question, "answer": result.answer})

        for item in st.session_state.answers:
            with st.container(border=True):
                st.caption("QUESTION")
                st.markdown(f"**{item['question']}**")
                if "error" in item:
                    st.error(item["error"])
                    continue
                a = item["answer"]
                status = "⚠️ Not found in the project sources" if a.not_found else "✅ Answer from project sources"
                st.markdown(f"{status} · Confidence: {a.confidence.capitalize()}")
                st.write(a.answer)
                st.caption("Sources")
                st.markdown(" ".join(f"`{s}`" for s in a.sources) if a.sources else "_No sources_")
                if a.follow_up:
                    st.markdown(f"↳ **Next step:** {a.follow_up}")

# ---------------------------------------------------------------- History

elif page == "History":
    st.title("History")
    st.caption("Every piece of advice and every decision, newest first.")
    events = list(reversed(audit.load()))
    decisions = [e for e in events if e.get("decision") in ("accepted", "edited", "rejected")]
    accepted = sum(e["decision"] != "rejected" for e in decisions)
    c1, c2, c3 = st.columns(3)
    stat(c1, "Decisions on advice", len(decisions), "Accepted, edited or rejected")
    stat(c2, "Advice accepted", f"{round(accepted / len(decisions) * 100)}%" if decisions else "–", "Including accepted with edits")
    stat(c3, "All records", len(events), "Requests, release checks and questions")
    if not events:
        st.info("Nothing here yet. Decisions on advice, release checks and questions appear here.")
    else:
        def what(e: dict) -> str:
            d = e.get("details", {})
            if "request" in d:
                return f"{d['request']} → {d.get('advice', '')}"
            if "question" in d:
                return d["question"]
            if "score" in d:
                return f"Score {d['score']} of 100, {plural(d.get('problems', 0), 'problem')}"
            return ""
        st.dataframe([{"Time": e.get("time", "").replace("T", " "), "Tool": e.get("tool", "").capitalize(),
                       "Decision": e.get("decision", "").capitalize(), "What": what(e),
                       "Release": e.get("details", {}).get("release", "")} for e in events],
                     width="stretch", hide_index=True)
