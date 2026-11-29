"""Simulated readers' interview intent for a letter, by semantic similarity rating (SSR).

Maier et al. 2025, arXiv:2510.08338 (papers/ReproduceIntent.pdf): a model asked for a 1-5 number
answers "3"; asked for a short free-text reaction, which is then mapped onto 1-5 by embedding
similarity to anchor sentences, it gives realistic spreads and rankings. The reply text is the
qualitative feedback. Scores only compare letters read by the same reader model.

    python -m letter_writer.persona_read <opportunity_id> [--reader openai] [--samples 2]

reads every vendor's draft and final letter of a drafted job, prints each read as it finishes and
writes the report (.md) and the full record (.json: prompts, replies, per-anchor similarities)
to trace/<company>.persona/. With LangSmith tracing on, each read is also a ``persona_read`` run.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from langsmith import traceable

from .clients.base import BaseClient, ModelRole, ModelVendor
from .config import EMBED_MODEL

EmbedFn = Callable[[List[str]], List[List[float]]]

QUESTION = (
    "Based on this cover letter, would you invite the candidate to an interview? "
    "Reply in two or three sentences, in English, the way you would tell a colleague, "
    "including what in the letter drove your reaction."
)

# One sentence per rating 1..5. Several sets, averaged, as in the paper: one set's wording skews the mapping.
ANCHOR_SETS: Tuple[Tuple[str, ...], ...] = (
    (
        "I would not invite this candidate to an interview.",
        "I probably wouldn't invite them; it's unlikely.",
        "I'm unsure whether I'd invite them; it could go either way.",
        "I'd probably invite them to an interview.",
        "I'd definitely invite them to an interview.",
    ),
    (
        "This application goes on the reject pile.",
        "I'm not convinced; I'd only call them if the pool were thin.",
        "They're borderline; I could see it either way.",
        "Worth a call; I'd likely put them on the shortlist.",
        "I want to talk to this person as soon as possible.",
    ),
)


TAIL = (
    " You only have the cover letter in front of you right now."
    " Answer as yourself, honestly: you owe the candidate nothing."
)
DEFAULT_READERS = ("screener", "manager", "peer")
PANEL = ("screener", "manager", "project_manager", "senior", "ceo")

# Combined into variations of one reader: "About you: you <a>, <b>, <c> and <d>."
VARIANT_TRAITS: Tuple[Tuple[str, ...], ...] = (
    ("have been in this job for two years", "have been in this job for eight years", "have twenty years in the industry behind you"),
    ("distrust polished letters", "are generous with people changing direction", "check the requirements one by one"),
    ("are rushed today", "have time to read carefully"),
    ("care most about hands-on technical depth", "care most about how the person would fit the team", "care most about evidence of delivered results"),
)


def _persona(key: str, label: str, who: str) -> Dict[str, str]:
    return {"key": key, "label": label, "system": who + TAIL}


def reader_personas(meta: Dict[str, Any], keys: Sequence[str] = DEFAULT_READERS) -> List[Dict[str, str]]:
    """Who reads the letter, built from the job extraction (``metadata.common``). ``addressee`` is
    the posting's contact role, else the hiring manager."""
    title = str(meta.get("job_title") or "").strip()
    role = f"the {title} role" if title else "this role"
    company = str(meta.get("company_name") or "").strip() or "the company"
    goal = str(meta.get("hire_problem") or "").strip()
    goal = f" The hire is meant to solve this: {goal}" if goal else ""
    contact = meta.get("point_of_contact")
    contact = str(contact.get("role") or "").strip() if isinstance(contact, dict) else ""
    manager = f"You are the hiring manager at {company} for {role}; the person hired will report to you.{goal}"
    every = {
        "screener": _persona(
            "screener",
            contact or "Recruiter",
            f"You are the {contact or 'recruiter'} at {company}, screening applications for {role}."
            " You read dozens of letters a day and give each about a minute.",
        ),
        "manager": _persona("manager", "Hiring manager", manager),
        "peer": _persona(
            "peer",
            "Future teammate",
            f"You are a senior member of the team at {company} that {role} joins,"
            " asked whether this candidate is worth an interview slot.",
        ),
        "project_manager": _persona(
            "project_manager",
            "Project manager",
            f"You are a project manager at {company} who would plan and track the work of whoever gets {role}.{goal}",
        ),
        "senior": _persona(
            "senior",
            "Senior colleague",
            f"You are a senior colleague at {company} who does the same work as {role}, one level up,"
            " and would mentor the new hire.",
        ),
        "ceo": _persona("ceo", "CEO", f"You are the CEO of {company}. You read the letters for hires that matter to you.{goal}"),
        "addressee": _persona(
            "addressee",
            contact or "Hiring manager",
            f"You are the {contact} at {company}, the person this application for {role} is addressed to."
            if contact
            else manager,
        ),
    }
    return [every[k] for k in keys]


def variant_personas(base: Dict[str, str], n: int, seed: int = 0) -> List[Dict[str, str]]:
    """``n`` variations of ``base``, each a different combination of traits (seeded, so reruns
    read the same people; past the 54 combinations they repeat)."""
    combos = list(itertools.product(*VARIANT_TRAITS))
    combos = random.Random(seed).sample(combos, len(combos))
    who = base["system"][: -len(TAIL)]
    picks = [combos[i % len(combos)] for i in range(n)]
    return [
        _persona(f"{base['key']}_{i + 1}", f"{base['label']} #{i + 1}", f"{who} About you: you {', '.join(c[:-1])} and {c[-1]}.")
        for i, c in enumerate(picks)
    ]


def reader_prompt(letter: str, job_text: str, question: str = QUESTION) -> str:
    return (
        "========== Job posting:\n" + (job_text or "").strip() + "\n==========\n"
        "========== Cover letter:\n" + (letter or "").strip() + "\n==========\n\n" + question
    )


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b)) / norm if norm else 0.0


def ssr_pmf(similarities: Sequence[float]) -> List[float]:
    """Paper eq. 8 with epsilon=0: each rating weighs its similarity above the least similar anchor."""
    lo = min(similarities)
    weights = [s - lo for s in similarities]
    total = sum(weights)
    return [w / total for w in weights] if total > 0 else [1.0 / len(weights)] * len(weights)


def _average(pmfs: Sequence[Sequence[float]]) -> List[float]:
    return [sum(col) / len(pmfs) for col in zip(*pmfs)]


def _mean(pmf: Sequence[float]) -> float:
    return sum((i + 1) * p for i, p in enumerate(pmf))


@traceable(run_type="chain", name="persona_read")
def persona_read(
    letter: str,
    *,
    job_text: str,
    meta: Dict[str, Any],
    client: BaseClient,
    embed: Optional[EmbedFn] = None,
    samples: int = 2,
    personas: Optional[List[Dict[str, str]]] = None,
    question: str = QUESTION,
) -> Dict[str, Any]:
    """Each persona (default: :func:`reader_personas`) reacts ``samples`` times. Returns the full
    record: the prompts, each reply with its per-anchor similarities and rating distribution (pmf
    over 1..5), and the averages."""
    if embed is None:
        from .quote_span import _default_embed_fn

        embed = _default_embed_fn
    personas = personas or reader_personas(meta)
    prompt = reader_prompt(letter, job_text, question)
    asks = [p for p in personas for _ in range(samples)]
    with ThreadPoolExecutor(max_workers=len(asks)) as pool:
        replies = list(pool.map(lambda p: client.call(ModelRole.FEEDBACK, p["system"], [prompt]).strip(), asks))
    anchors = [a for s in ANCHOR_SETS for a in s]
    vectors = embed(anchors + replies)
    anchor_vecs, reply_vecs = vectors[: len(anchors)], vectors[len(anchors) :]
    readers: List[Dict[str, Any]] = []
    for i, persona in enumerate(personas):
        rows: List[Dict[str, Any]] = []
        for k in range(i * samples, (i + 1) * samples):
            sims = [[_cosine(reply_vecs[k], anchor_vecs[s * 5 + r]) for r in range(5)] for s in range(len(ANCHOR_SETS))]
            pmf = _average([ssr_pmf(x) for x in sims])
            rows.append({"text": replies[k], "similarities": sims, "pmf": pmf, "mean": _mean(pmf)})
        pmf = _average([r["pmf"] for r in rows])
        readers.append({**persona, "replies": rows, "pmf": pmf, "mean": _mean(pmf)})
    pmf = _average([r["pmf"] for r in readers])
    return {
        "method": "semantic similarity rating, arXiv:2510.08338",
        "reader_model": client.get_model_for_role(ModelRole.FEEDBACK),
        "embed_model": EMBED_MODEL,
        "user_prompt": prompt,
        "readers": readers,
        "pmf": pmf,
        "mean": _mean(pmf),
    }


# --- report ---------------------------------------------------------------------------------


def _dist(pmf: Sequence[float]) -> str:
    return "  ".join(f"{i + 1}:{p:.0%}" for i, p in enumerate(pmf))


def format_header(opp_id: str, meta: Dict[str, Any], job_text: str, setup: str, personas: Sequence[Dict[str, str]]) -> str:
    lines = [
        f"# Persona read · {meta.get('job_title') or '?'} at {meta.get('company_name') or '?'} ({opp_id})",
        "",
        f"{setup} · embeddings: {EMBED_MODEL}",
        f"Asked: {QUESTION}",
        "",
        "Readers (system prompts):",
    ]
    lines += [f"- **{p['label']}**: {p['system']}" for p in personas]
    lines += ["", "Anchors (rating 1..5), averaged over the sets:"]
    lines += [f"- {' | '.join(s)}" for s in ANCHOR_SETS]
    lines += ["", "<details><summary>Job posting shown to the readers</summary>", "", job_text.strip(), "", "</details>", ""]
    return "\n".join(lines)


def format_read(title: str, letter: str, record: Dict[str, Any]) -> str:
    lines = [f"## {title} · mean {record['mean']:.2f} · {_dist(record['pmf'])}", f"Reader model: {record['reader_model']}", ""]
    for r in record["readers"]:
        lines.append(f"**{r['label']}** · mean {r['mean']:.2f} · {_dist(r['pmf'])}")
        lines += [f"- ({reply['mean']:.2f}) {reply['text']}" for reply in r["replies"]]
        lines.append("")
    if letter:
        lines += ["<details><summary>Letter</summary>", "", letter, "", "</details>", ""]
    return "\n".join(lines)


def letters_of(state: Dict[str, Any]) -> List[Tuple[str, str]]:
    """(``<vendor> draft|final``, text) for each letter version stored on a drafted job."""
    out = []
    for vendor, st in (state.get("vendors") or {}).items():
        for field in ("draft_letter", "final_letter"):
            text = str((st or {}).get(field) or "").strip()
            if text:
                out.append((f"{vendor} {field.split('_')[0]}", text))
    return out


def load_job(opp_id: str) -> Tuple[Dict[str, Any], str, List[Tuple[str, str]]]:
    """(job extraction, posting text, letters) of a drafted job in the opportunity store."""
    from .batch import apply_host_defaults
    from .opportunity_store import OpportunityStore

    apply_host_defaults()
    state = OpportunityStore().load_state(opp_id) or {}
    return (state.get("metadata") or {}).get("common") or {}, str(state.get("job_text") or ""), letters_of(state)


def out_stem(meta: Dict[str, Any], opp_id: str, kind: str = "") -> Path:
    """trace/<company>.persona/<job id>[-kind]-<time>; add .md / .json."""
    out_dir = Path("trace", f"{meta.get('company_name') or opp_id}.persona")
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir / "-".join(filter(None, (opp_id, kind, datetime.now().strftime("%Y%m%d-%H%M%S"))))


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m letter_writer.persona_read", description=__doc__.split("\n")[0])
    p.add_argument("opportunity_id")
    p.add_argument("--reader", default="openai", help="vendor playing every reader, so the letters' scores compare (default openai)")
    p.add_argument("--samples", type=int, default=2, help="replies per reader and letter (default 2)")
    args = p.parse_args(argv)
    if args.samples < 1:
        p.error("--samples must be at least 1")

    from .client import get_client

    meta, job_text, letters = load_job(args.opportunity_id)
    if not letters:
        print(f"{args.opportunity_id}: no drafted letters stored", file=sys.stderr)
        return 1
    client = get_client(ModelVendor(args.reader))
    stem = out_stem(meta, args.opportunity_id)
    setup = f"Reader vendor: {args.reader} · {args.samples} replies per reader and letter"
    report = [format_header(args.opportunity_id, meta, job_text, setup, reader_personas(meta))]
    records: Dict[str, Any] = {}
    print(report[0], flush=True)
    for title, text in letters:
        record = persona_read(text, job_text=job_text, meta=meta, client=client, samples=args.samples)
        records[title] = {**record, "letter": text}
        report.append(format_read(title, text, record))
        print(report[-1].split("<details>")[0], flush=True)
        # Rewritten after each letter, so an interrupted run keeps the reads already paid for.
        stem.with_suffix(".md").write_text("\n".join(report), encoding="utf-8")
        stem.with_suffix(".json").write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    ranking = sorted(records.items(), key=lambda kv: -kv[1]["mean"])
    summary = "## Ranking\n\n" + "\n".join(f"{i + 1}. {t} · {r['mean']:.2f}" for i, (t, r) in enumerate(ranking)) + "\n"
    report.append(summary)
    stem.with_suffix(".md").write_text("\n".join(report), encoding="utf-8")
    print(summary + f"\nSaved {stem}.md and {stem}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
