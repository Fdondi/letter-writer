"""Per-vendor improvement feedback from a persona-judge run (experimental, desktop).

Choosing a letter is not the goal: each vendor's letter gets what the simulated reader would want
changed, and what it valued so a rewrite keeps it. Every reaction to that letter (read alone at
each strictness level, and the side-by-side discussions) goes to one model, which writes feedback
items in the pipeline's shape ({observation, type, quote}, quotes anchored to the letter), the
same as the other feedback checks.

    python -m letter_writer.persona_feedback trace/persona-judge-<ts>.json [--writer openai]

Writes ``<trace>-feedback.json``: the trace with ``feedback`` added to each job.
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

from .clients.base import BaseClient, ModelRole
from .feedback_checks import _call_vendor_feedback_items
from .quote_span import attach_quote_spans_to_feedback

SOURCES = frozenset({"LETTER", "BACKGROUND_RESEARCH"})

SYSTEM = (
    "You turn a simulated hiring reader's reactions into feedback for the writer of one cover letter. "
    "The reader is an LLM playing the person the letter is addressed to. It read this letter several times: "
    "alone, sometimes told to be stricter, and next to two other applicants. You get the job offer, the letter "
    "and every reaction.\n"
    "Write one PLEASE_FIX item per distinct point the reader made about THIS letter that the writer can act on: "
    "what in the letter caused the reaction and what to change. Start each observation with how many reads raised "
    "it, e.g. \"3 of 10 reads:\"; a point raised once is weaker evidence than one that recurs. "
    "Unlike other checks, ALREADY_GOOD items are wanted here, whatever the general rules below say: add one for "
    "each thing at least two reads valued in this letter, so a rewrite keeps it.\n"
    "When the reader preferred another candidate because that letter showed something this one does not (a point "
    "of view on the problem, a concrete plan, a specific link to the company, a voice rather than a list), that is "
    "a PLEASE_FIX for this letter: name what it lacks, without the comparison.\n"
    "Ignore:\n"
    "- the overlap between the applicants itself (similar careers, identical achievements or credentials) and any "
    "rejection or suspicion of templates, coaching or AI that rests only on it. A real reader sees only this letter;\n"
    "- the bar itself (\"we already have many good candidates\"), unless it comes with a weakness the letter could fix;\n"
    "- the applicant's actual experience, unless the letter could present it better.\n"
    "Never invent facts about the applicant. Write observations in English; quotes stay verbatim in the letter's language.\n"
)


def reactions(job: Dict[str, Any], vendor: str) -> Tuple[str, int]:
    """Every reaction to ``vendor``'s letter in a persona-judge job, as one text, and how many there are."""
    blocks = []
    for lv in job.get("single") or []:
        how = f"alone, reader told: {lv['strictness'].strip()}" if lv.get("strictness", "").strip() else "alone"
        for reader in lv["letters"][vendor]["readers"]:
            blocks += [(how, r["text"]) for r in reader["replies"]]
    side = job.get("side") or {}
    if side.get("runs"):
        i = [x["vendor"] for x in side["letters"]].index(vendor)
        names = "; ".join(f"{s['original']} shown as {s['replacements'][i]}" for s in side["swaps"])
        for run in side["runs"]:
            label = side["labels"][run["order"].index(vendor)]
            blocks.append((f"next to two other applicants; this letter is Candidate {label}, names changed: {names}", run["discussion"]))
    text = "\n\n".join(f"Read {n} ({how}):\n{t.strip()}" for n, (how, t) in enumerate(blocks, 1))
    return text, len(blocks)


def letter_feedback(job: Dict[str, Any], vendor: str, letter: str, client: BaseClient, embed=None) -> Dict[str, Any]:
    text, n = reactions(job, vendor)
    prompt = (
        f"========== Job offer:\n{job['job_text'].strip()}\n==========\n"
        f"========== Cover Letter to Check:\n{letter.strip()}\n==========\n"
        f"========== Reader reactions ({n} reads):\n{text}\n==========\n"
    )
    items = _call_vendor_feedback_items(client, ModelRole.FEEDBACK, SYSTEM, prompt, allowed_context_sources=SOURCES)
    attach_quote_spans_to_feedback({"reader": items}, letter, embed_fn=embed)
    return {"reads": n, "items": items}


def job_feedback(job: Dict[str, Any], client: BaseClient, embed=None) -> Dict[str, Dict[str, Any]]:
    letters = {x["vendor"]: x["text"] for x in job["letters"]}
    with ThreadPoolExecutor(max_workers=len(letters)) as pool:
        futures = {v: pool.submit(letter_feedback, job, v, t, client, embed) for v, t in letters.items()}
    return {v: f.result() for v, f in futures.items()}


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m letter_writer.persona_feedback", description=__doc__.split("\n")[0])
    p.add_argument("trace", help="trace/persona-judge-<ts>.json")
    p.add_argument("--writer", default="openai", help="vendor that writes the feedback items (default openai)")
    args = p.parse_args(argv)

    from .client import get_client
    from .clients.base import ModelVendor

    src = Path(args.trace)
    data = json.loads(src.read_text(encoding="utf-8"))
    client = get_client(ModelVendor(args.writer))
    data["method"]["feedback_model"] = f"{args.writer} {client.get_model_for_role(ModelRole.FEEDBACK)}"
    data["method"]["feedback_system"] = SYSTEM
    for job in data["jobs"]:
        job["feedback"] = job_feedback(job, client)
        for v, fb in job["feedback"].items():
            fixes = [it for it in fb["items"] if it["type"] == "PLEASE_FIX"]
            print(f"{job['company'][:24]:<24} · {v:<12} {len(fixes)} to fix, {len(fb['items']) - len(fixes)} to keep, from {fb['reads']} reads", flush=True)
    out = src.with_name(src.stem + "-feedback.json")
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Feedback cost: ${client.total_cost:.2f} · saved {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
