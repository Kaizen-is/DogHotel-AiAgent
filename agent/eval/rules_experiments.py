"""Free experiments for the thesis (no AI calls, no cost).

1. The rules engine on the two test releases: planted problems found, missed and false alarms.
2. Bigger generated backlogs (25 to 1,600 work items): accuracy of the rules and how their run time
   and the size of the prompts grow with the backlog.
3. Reading material per labelled request: the words a person would read to make the same decision
   by hand, for the manual-versus-agent time estimate.

    python eval/rules_experiments.py

Results: eval/results/rules_experiments.json
"""

from __future__ import annotations

import json
import random
import statistics
import sys
import time
from datetime import date, timedelta
from pathlib import Path

AGENT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AGENT))

from scope_agent import config, rules  # noqa: E402
from scope_agent.ingest.jira_csv import load_jira_csv  # noqa: E402
from scope_agent.models import ReleaseContext, Ticket  # noqa: E402
from scope_agent.services.health import check_release  # noqa: E402
from scope_agent.services.triage import check_request  # noqa: E402

RESULTS = AGENT / "eval" / "results"

# ---------------------------------------------------------------- 1. the two test releases

# What was planted on purpose (data/sample/README.md and data/upload_test/README.md)
PLANTED = {
    "R2026.4 Booking & Adoption": {
        "missing_acceptance_criteria": {"DHS-103", "DHS-105", "DHS-106", "DHS-108", "DHS-110", "DHS-111", "DHS-112", "DHS-117", "DHS-121", "DHS-124"},
        "possible_duplicate": {"DHS-103"},
        "too_big": {"DHS-110"},
        "added_after_baseline": {"DHS-103", "DHS-111", "DHS-112", "DHS-117", "DHS-121", "DHS-124"},
        "blocked_outside_release": {"DHS-105", "DHS-117"},
    },
    "R2026.5 Admin & Notifications": {
        "missing_acceptance_criteria": {"DHU-202", "DHU-205", "DHU-206", "DHU-207", "DHU-208", "DHU-214", "DHU-216"},
        "possible_duplicate": {"DHU-202"},
        "too_big": {"DHU-205"},
        "added_after_baseline": {"DHU-202", "DHU-206", "DHU-207", "DHU-208", "DHU-211", "DHU-212", "DHU-216"},
        "blocked_outside_release": {"DHU-203", "DHU-206", "DHU-218"},
    },
}

UPLOAD_CONTEXT = {
    "project": "Dog Hotel (EPM-PEDH) - TEST DATA",
    "release": "R2026.5 Admin & Notifications",
    "goal": "Help the owners run the hotel from the admin panel: see bookings in a calendar, get e-mail notifications "
            "about new requests, and change prices without a developer.",
    "milestone_date": "2026-12-18",
    "baseline_date": "2026-09-20",
    "capacity_points": 30,
}


def sample_release():
    tickets = load_jira_csv(config.SAMPLE_DIR / "jira_export_sample.csv")
    ctx = ReleaseContext(**json.loads((config.SAMPLE_DIR / "release_context.json").read_text(encoding="utf-8")))
    return tickets, ctx


def upload_release():
    tickets = load_jira_csv(config.DATA_DIR / "upload_test" / "jira_export_upload_test.csv")
    return tickets, ReleaseContext(**UPLOAD_CONTEXT)


def score(found: set[str], truth: set[str]) -> dict:
    tp = len(found & truth)
    return {"planted": len(truth), "found": len(found), "correct": tp, "missed": len(truth - found),
            "false_alarms": len(found - truth),
            "recall": tp / len(truth) if truth else None, "precision": tp / len(found) if found else None}


def check_test_release(tickets, ctx):
    in_rel = rules.in_release(tickets, ctx.release)
    started = time.perf_counter()
    metrics, findings = rules.run_rules(in_rel, ctx, tickets)
    ms = (time.perf_counter() - started) * 1000
    by_type: dict[str, set[str]] = {}
    for f in findings:
        by_type.setdefault(f.type, set()).add(f.ticket_key)
    blocked_outside = {b.split()[0] for b in metrics.open_blockers if "outside this release" in b}
    planted = PLANTED[ctx.release]
    checks = {name: score(by_type.get(name, set()) if name != "blocked_outside_release" else blocked_outside, truth)
              for name, truth in planted.items()}
    return {
        "release": ctx.release, "work_items": metrics.total_tickets, "open_points": metrics.open_points,
        "capacity": metrics.capacity_points, "load_ratio": metrics.load_ratio, "scope_growth_pct": metrics.scope_growth_pct,
        "open_blockers": len(metrics.open_blockers), "findings_total": len(findings),
        "findings_by_type": {k: len(v) for k, v in sorted(by_type.items())},
        "score_rules_only": rules.health_score(metrics, findings), "rules_ms": round(ms, 2), "checks": checks,
    }


# ---------------------------------------------------------------- 2. bigger generated backlogs

COMPONENTS = ["FE", "BE", "Admin", "DevOps", "QA"]
OBJECTS = ["booking form", "calendar view", "price list", "adoption application", "dog profile", "photo gallery",
           "review widget", "newsletter signup", "invoice export", "notification e-mail", "search filter", "admin table",
           "login page", "password reset", "enclosure capacity", "vaccination record", "owner dashboard", "contact form",
           "FAQ page", "blog editor", "payment status", "SMS gateway", "audit report", "image upload"]
ACTIONS = ["Add", "Validate", "Paginate", "Refactor", "Cache", "Translate", "Export", "Archive", "Sort", "Highlight",
           "Rate-limit", "Index", "Preview", "Schedule", "Localise", "Secure"]
DETAILS = ["v2 endpoint", "mobile layout", "empty state", "error handling", "audit fields", "CSV import", "dark mode",
           "keyboard access", "retry logic", "unit tests", "role check", "time zones", "soft delete", "bulk edit"]
AC_STYLES = [
    "Acceptance criteria:\n- Given {o} is open, when the user saves, then the data is stored.\n- The list updates without reload.",
    "Given the {o} exists\nWhen an admin changes it\nThen the change is visible on the site within one minute.",
    "Definition of done: {o} is covered by tests, reviewed and deployed to staging.",
    "AC: the {o} shows a clear message when the server returns an error.",
]


def make_backlog(n: int, seed: int, release: str = "R-GEN", baseline: date = date(2026, 10, 1)):
    """A synthetic release with n stories/tasks/bugs and known planted problems."""
    rnd = random.Random(seed)
    tickets: list[Ticket] = []
    truth = {"missing_acceptance_criteria": set(), "possible_duplicate": set(), "too_big": set(),
             "added_after_baseline": set(), "thin_description": set(), "not_estimated": set()}
    used_titles: set[str] = set()
    originals: list[Ticket] = []
    dup_sources: dict[str, str] = {}
    for i in range(n):
        key = f"GEN-{1000 + i}"
        kind = rnd.choices(["Story", "Task", "Bug"], weights=[70, 15, 15])[0]
        created = baseline - timedelta(days=rnd.randint(1, 40))
        if rnd.random() < 0.20:
            created = baseline + timedelta(days=rnd.randint(1, 30))
            truth["added_after_baseline"].add(key)
        dup_of = originals and rnd.random() < 0.03
        if dup_of:   # a newer, vaguer copy of existing work
            src = rnd.choice(originals)
            summary = src.summary.split(":")[0]           # drops the detail; all words are in the older title
            created = max(created, src.created + timedelta(days=1))
            if created > baseline:
                truth["added_after_baseline"].add(key)
            else:
                truth["added_after_baseline"].discard(key)
            truth["possible_duplicate"].add(key)
            dup_sources[key] = src.key
        else:
            while True:
                summary = f"[{rnd.choice(COMPONENTS)}] {rnd.choice(ACTIONS)} {rnd.choice(OBJECTS)}: {rnd.choice(DETAILS)} {i}"
                if summary not in used_titles:
                    break
        used_titles.add(summary)
        obj = rnd.choice(OBJECTS)
        if rnd.random() < 0.05:
            description = "To do."                       # thin
            truth["thin_description"].add(key)
        else:
            body = (f"Implement the change for the {obj} in the {rnd.choice(COMPONENTS)} module. "
                    f"Route /api/{obj.replace(' ', '-')}/{i}; update the table and the events.")
            if kind == "Story" and (dup_of or rnd.random() < 0.30):
                description = body                         # no acceptance criteria
            else:
                description = body + "\n" + rnd.choice(AC_STYLES).format(o=obj)
        if kind == "Story" and not any(p in description.lower() for p in ("acceptance criteria", "given", "definition of done", "ac:")):
            truth["missing_acceptance_criteria"].add(key)
        points = rnd.choice([1, 2, 3, 3, 5, 5, 8, 13]) if rnd.random() > 0.08 else None
        if points is None and kind != "Bug":
            truth["not_estimated"].add(key)
        if points is not None and points > config.TOO_BIG_POINTS:
            truth["too_big"].add(key)
        status = rnd.choices(["To Do", "In Progress", "Done"], weights=[60, 25, 15])[0]
        t = Ticket(key=key, summary=summary, issue_type=kind, status=status, description=description,
                   fix_versions=[release], story_points=points, created=created)
        tickets.append(t)
        if not dup_of:
            originals.append(t)
    for t in tickets:   # a few blocking links between open items
        if not t.is_done and rnd.random() < 0.05:
            t.blocked_by = [rnd.choice(tickets).key]
    done = {t.key for t in tickets if t.is_done}
    for name in ("missing_acceptance_criteria", "possible_duplicate", "too_big", "thin_description", "not_estimated"):
        truth[name] -= done                                 # the rules skip finished work
    # a copy of finished work cannot be compared with it (the duplicate check looks at open items only)
    truth["possible_duplicate"] -= {k for k, src in dup_sources.items() if src in done}
    ctx = ReleaseContext(release=release, goal="Synthetic release for scalability tests.",
                         baseline_date=baseline, capacity_points=max(10.0, n * 2.0))
    return tickets, ctx, truth


class _Stop(Exception):
    pass


class _PromptMeter:
    """Measures the prompt the agent would send, then stops: nothing goes to the AI."""

    def __init__(self):
        self.chars = 0
        self.question = ""

    def ask(self, instructions, question, answer_format):
        schema = json.dumps(answer_format.model_json_schema())
        self.chars = len(instructions) + len(question) + len(schema)
        self.question = question
        raise _Stop


def prompt_chars(fn) -> tuple[int, str]:
    meter = _PromptMeter()
    try:
        fn(meter)
    except _Stop:
        pass
    return meter.chars, meter.question


def scalability(sizes=(25, 50, 100, 200, 400, 800, 1600), seeds=(1, 2, 3)):
    rows = []
    for n in sizes:
        times, dup_times, acc = [], [], {}
        for seed in seeds:
            tickets, ctx, truth = make_backlog(n, seed)
            started = time.perf_counter()
            metrics, findings = rules.run_rules(tickets, ctx, tickets)
            times.append((time.perf_counter() - started) * 1000)
            started = time.perf_counter()
            rules.find_duplicates(tickets)
            dup_times.append((time.perf_counter() - started) * 1000)
            found: dict[str, set[str]] = {}
            for f in findings:
                found.setdefault(f.type, set()).add(f.ticket_key)
            for name, keys in truth.items():
                s = score(found.get(name, set()), keys)
                a = acc.setdefault(name, {"planted": 0, "correct": 0, "found": 0})
                a["planted"] += s["planted"]
                a["correct"] += s["correct"]
                a["found"] += s["found"]
        tickets, ctx, _ = make_backlog(n, seeds[0])
        review_chars, _ = prompt_chars(lambda m: check_release(ctx, tickets, m))
        request_chars, _ = prompt_chars(lambda m: check_request("Add online card payment to the booking form.", "Owners", ctx, tickets, m))
        rows.append({
            "work_items": n,
            "rules_ms_median": round(statistics.median(times), 1),
            "duplicates_ms_median": round(statistics.median(dup_times), 1),
            "request_prompt_tokens": round(request_chars / 4),
            "review_prompt_tokens": round(review_chars / 4),
            "accuracy": {k: {**v, "recall": (v["correct"] / v["planted"]) if v["planted"] else None,
                             "precision": (v["correct"] / v["found"]) if v["found"] else None} for k, v in acc.items()},
        })
        print(f"{n:5} items: rules {rows[-1]['rules_ms_median']} ms (duplicates {rows[-1]['duplicates_ms_median']} ms), "
              f"request prompt ≈{rows[-1]['request_prompt_tokens']} tokens, review prompt ≈{rows[-1]['review_prompt_tokens']} tokens")
    return rows


# ---------------------------------------------------------------- 3. reading material per labelled request

def reading_material():
    tickets, ctx = sample_release()
    cases = [json.loads(line) for line in (AGENT / "eval" / "cases" / "triage_cases.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    out = []
    for case in cases:
        _, question = prompt_chars(lambda m: check_request(case["request"], case["requester"], ctx, tickets, m))
        words = len((ctx.goal + " " + question).split())
        out.append({"id": case["id"], "words": words})
    _, review_question = prompt_chars(lambda m: check_release(ctx, tickets, m))
    return {"requests": out, "release_review_words": len((ctx.goal + " " + review_question).split())}


def main():
    result = {
        "test_releases": [check_test_release(*sample_release()), check_test_release(*upload_release())],
        "scalability": scalability(),
        "reading_material": reading_material(),
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / "rules_experiments.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    for rel in result["test_releases"]:
        print(f"\n{rel['release']}: {rel['work_items']} work items, load {rel['load_ratio']}, rules {rel['rules_ms']} ms, score {rel['score_rules_only']}")
        for name, s in rel["checks"].items():
            print(f"  {name:28} planted {s['planted']:2}  found {s['found']:2}  correct {s['correct']:2}  missed {s['missed']}  false alarms {s['false_alarms']}")
    print("\nreading material:", result["reading_material"])
    print(f"\nwritten {out}")


if __name__ == "__main__":
    main()
