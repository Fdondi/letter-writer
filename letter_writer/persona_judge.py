"""Persona reads judged by a decision model, and blind side-by-side judging.

For each job, the final letter (else the draft) of each listed vendor:

1. Single reads. The addressee reads each letter ``--samples`` times and tells a colleague how they
   see it, aspect by aspect. The decision model (Jev) rates each reply: how convinced the reader
   sounds; how they rate technical skills, teamwork, genuineness and culture fit; whether they
   would invite. The paper's embedding score (SSR) stays next to it for comparison. While every
   reply of the job would invite, the reader is made stricter and the letters read again.
2. Side by side. The letters, each with the applicant's name and past employers swapped for
   different ones of the same standing (so they read as different applicants), go to the same
   reader together, who is told the careers look very alike and discusses whom to invite and hire.
   Run ``--samples`` times with the order rotated. The decision model then rates how convinced the
   discussion is by each candidate.

A rewrite stored with its chat preamble ("Here's the revised cover letter…:" and "---") is read
without it; the job's record keeps the removed text.

    python -m letter_writer.persona_judge <job id>[:vendor,...] ... [--reader gemini] [--samples 2]

Writes trace/persona-judge-<time>.json (everything a report needs) as it goes, and prints progress.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import prompts
from .clients.base import BaseClient, ModelRole
from .config import EMBED_MODEL
from .feedback_checks import _extract_json_value
from .persona_compare import final_letters, parse_spec
from .persona_read import ANCHOR_SETS, load_job, persona_read, reader_personas

DecideFn = Callable[[str, Dict[str, Any]], Dict[str, Any]]
Letters = Dict[str, Tuple[str, str]]  # vendor -> (version, text)

QUESTIONS: Dict[str, Any] = prompts.load_json("decision_model/persona_questions.json")
ASPECTS = ("convinced", "technical", "teamwork", "genuine", "culture")
INVITE_AT = 0.5
LABELS = "ABCDEFGH"

ASPECT_QUESTION = (
    "Based on this cover letter, would you invite the candidate to an interview? Tell a colleague in "
    "one short paragraph, in English: your decision, how you see their technical skills, how they "
    "would work in the team, whether the letter reads as genuine or as a template, and whether they "
    "fit our culture."
)
# The letters are one applicant's, so they share facts; without this the reader rejects look-alikes as templated.
SIDE_PREEMPT = (
    "Today, by chance, you got {n} candidates who seem to have had an extremely similar career. "
    "Can you still decide among them? "
)
NUMBER_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}
SIDE_QUESTION = (
    "These candidates applied for this role. Talk it through with a colleague: whom would you invite, "
    "and whom would you hire? Compare them on technical skills, how they would work in the team, "
    "whether each letter reads as genuine or as a template, and whether they fit our culture. Write a "
    "few paragraphs in English and end with what you would do."
)
# Appended to the reader's instructions; one step stricter each time every reply would invite.
STRICTNESS = (
    "",
    " You have very high standards.",
    " You have very high standards, and you were asked to invite only excellent candidates.",
    " You have very high standards, you were asked to invite only excellent candidates, and you"
    " already have many good candidates for this role.",
)
SWAP_SYSTEM = "You prepare cover letters for a blind comparison."
SWAP_PROMPT = (
    "Below are {n} cover letters by one applicant for a job at {company}. List every name in them that "
    "identifies the applicant: the applicant's own first and last names, and the names of employers, "
    "universities and products from the applicant's past. Leave out {company}, its products, and "
    "technologies (programming languages, frameworks, clouds).\n\n"
    "For each name give {n} different replacements of the same kind and standing, one per letter: a "
    "famous company gets other famous companies of the same kind (Google: Microsoft, Amazon, Apple), a "
    "little-known company gets other little-known companies or realistic invented names, a first name "
    "gets other first names of the same language and gender. Keep related names consistent within each "
    "position (if Google becomes Microsoft, YouTube becomes a Microsoft product such as LinkedIn). No "
    "replacement may appear in the letters.\n\n"
    'Reply with JSON only: {{"swaps": [{{"original": "...", "kind": "...", "replacements": ["...", ...]}}]}}\n'
)


def side_question(n: int) -> str:
    return SIDE_PREEMPT.format(n=NUMBER_WORDS.get(n, str(n))) + SIDE_QUESTION


def strip_preamble(text: str) -> Tuple[str, str]:
    """(letter, removed): a rewrite stored as "Here's the revised cover letter…:" then the letter
    between "---" lines becomes just the letter. Any other text comes back unchanged."""
    parts = re.split(r"(?m)^[ \t]*---[ \t]*$", text)
    head = parts[0].strip()
    if len(parts) >= 2 and head.endswith(":") and len(head) < 300 and parts[1].strip():
        return parts[1].strip(), head
    return text, ""


def _parse(data: Dict[str, Any], questions: Dict[str, Any]) -> Dict[str, Any]:
    """Score answers on 1..5 (criterion index + 1), noul answers as probability of yes."""
    answers: Dict[str, float] = {}
    confidence: Dict[str, float] = {}
    for qid, q in questions.items():
        a = (data.get("answers") or {}).get(qid)
        if not isinstance(a, dict):
            continue
        if q["type"] == "score" and isinstance(a.get("score"), (int, float)):
            answers[qid] = float(a["score"]) + 1
        elif q["type"] == "noul" and isinstance(a.get("noul"), (int, float)):
            answers[qid] = float(a["noul"])
        if isinstance(a.get("confidence"), (int, float)):
            confidence[qid] = float(a["confidence"])
    usage = data.get("usage") or {}
    return {"answers": answers, "confidence": confidence, "model": data.get("model"), "input_tokens": int(usage.get("input_tokens") or 0)}


def _ask(decide: DecideFn, state: str, questions: Dict[str, Any]) -> Dict[str, Any]:
    try:
        return {**_parse(decide(state, questions), questions), "state": state}
    except Exception as exc:  # one failed rating never loses the run
        return {"error": f"{type(exc).__name__}: {exc}", "state": state, "answers": {}}


def strict(persona: Dict[str, str], level: int) -> Dict[str, str]:
    if not level:
        return persona
    return {
        **persona,
        "key": f"{persona['key']}_strict{level}",
        "label": f"{persona['label']} (strictness {level})",
        "system": persona["system"] + STRICTNESS[level],
    }


def summarize(replies: Sequence[Dict[str, Any]]) -> Dict[str, Optional[float]]:
    """Per letter: the embedding score and each decision answer, averaged over its replies."""
    out: Dict[str, Optional[float]] = {"ssr": statistics.fmean(r["mean"] for r in replies)}
    for q in (*ASPECTS, "invite"):
        vals = [r["decision"]["answers"][q] for r in replies if q in (r.get("decision") or {}).get("answers", {})]
        out[q] = statistics.fmean(vals) if vals else None
    return out


def single_reads(
    letters: Letters,
    *,
    job_text: str,
    meta: Dict[str, Any],
    client: BaseClient,
    decide: DecideFn,
    samples: int = 2,
    embed: Optional[Callable[[List[str]], List[List[float]]]] = None,
    on_level: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> List[Dict[str, Any]]:
    """One entry per strictness level read; stops at the first level where some reply would not
    invite (or the decision model failed), or after the strictest."""
    base = reader_personas(meta, ("addressee",))[0]
    levels: List[Dict[str, Any]] = []
    for level in range(len(STRICTNESS)):
        persona = strict(base, level)
        records = {}
        for vendor, (_, text) in letters.items():
            rec = persona_read(
                text, job_text=job_text, meta=meta, client=client, embed=embed,
                samples=samples, personas=[persona], question=ASPECT_QUESTION,
            )
            rec.pop("user_prompt")  # posting + letter + ASPECT_QUESTION
            records[vendor] = rec
        replies = [r for rec in records.values() for r in rec["readers"][0]["replies"]]
        state = "A hiring reader ({label}) read a cover letter and told a colleague:\n\n{text}"
        with ThreadPoolExecutor(max_workers=len(replies)) as pool:
            ratings = list(pool.map(lambda r: _ask(decide, state.format(label=persona["label"], text=r["text"]), QUESTIONS["reply"]), replies))
        for r, rating in zip(replies, ratings):
            r["decision"] = rating
        all_invite = all(r["decision"]["answers"].get("invite", 0.0) >= INVITE_AT for r in replies)
        levels.append({
            "level": level,
            "strictness": STRICTNESS[level].strip(),
            "persona": persona,
            "letters": records,
            "summary": {v: summarize(rec["readers"][0]["replies"]) for v, rec in records.items()},
            "all_invite": all_invite,
        })
        if on_level:
            on_level(levels[-1])
        if not all_invite:
            break
    return levels


def apply_swaps(text: str, swaps: Sequence[Dict[str, Any]], i: int) -> str:
    """``text`` with every swap's original (whole word) replaced by its ``i``-th replacement, in one
    pass so a replacement is never replaced again."""
    if not swaps:
        return text
    by_original = {s["original"]: s["replacements"][i] for s in swaps}
    pattern = "|".join(re.escape(o) for o in sorted(by_original, key=len, reverse=True))
    return re.sub(rf"(?<!\w)(?:{pattern})(?!\w)", lambda m: by_original[m.group(0)], text)


def find_swaps(texts: Sequence[str], company: str, client: BaseClient) -> List[Dict[str, Any]]:
    """The model's list of identifying names with ``len(texts)`` replacements each."""
    prompt = SWAP_PROMPT.format(n=len(texts), company=company or "the company") + "".join(
        f"\n========== Letter {i + 1}:\n{t.strip()}\n==========\n" for i, t in enumerate(texts)
    )
    data = _extract_json_value(client.call(ModelRole.EXTRACTION, SWAP_SYSTEM, [prompt]))
    swaps = []
    for s in (data.get("swaps") if isinstance(data, dict) else None) or []:
        original = str((s or {}).get("original") or "").strip()
        reps = [str(r).strip() for r in (s or {}).get("replacements") or []][: len(texts)]
        if original and len(reps) == len(texts) and all(reps):
            swaps.append({"original": original, "kind": str(s.get("kind") or ""), "replacements": reps})
    return swaps


def side_by_side(
    letters: Letters,
    *,
    job_text: str,
    meta: Dict[str, Any],
    client: BaseClient,
    decide: DecideFn,
    samples: int = 2,
    swap_client: Optional[BaseClient] = None,
) -> Dict[str, Any]:
    vendors = list(letters)
    texts = [letters[v][1] for v in vendors]
    found = find_swaps(texts, str(meta.get("company_name") or ""), swap_client or client)
    # A name the posting also mentions stays: swapping it would cut the letter's link to the job.
    swaps = [s for s in found if s["original"].lower() not in job_text.lower()]
    blind = [apply_swaps(t, swaps, i) for i, t in enumerate(texts)]
    persona = reader_personas(meta, ("addressee",))[0]
    labels = LABELS[: len(vendors)]
    spec = QUESTIONS["side_by_side"]
    questions = {
        f"{q}_{lab}": {
            **s,
            "instructions": s["instructions"].replace("{label}", lab),
            **({"criteria": [c.replace("{label}", lab) for c in s["criteria"]]} if "criteria" in s else {}),
        }
        for lab in labels
        for q, s in spec.items()
    }

    question = side_question(len(vendors))

    def run(order: List[int]) -> Dict[str, Any]:
        prompt = (
            "========== Job posting:\n" + job_text.strip() + "\n==========\n"
            + "".join(f"========== Candidate {labels[k]}:\n{blind[j].strip()}\n==========\n" for k, j in enumerate(order))
            + "\n" + question
        )
        discussion = client.call(ModelRole.FEEDBACK, persona["system"], [prompt]).strip()
        decision = _ask(decide, f"A hiring reader compared candidates {', '.join(labels)} for a job and wrote:\n\n{discussion}", questions)
        answers = decision["answers"]
        return {
            "order": [vendors[j] for j in order],
            "discussion": discussion,
            "decision": decision,
            "by_vendor": {vendors[j]: {q: answers.get(f"{q}_{labels[k]}") for q in spec} for k, j in enumerate(order)},
        }

    n = len(vendors)
    with ThreadPoolExecutor(max_workers=samples) as pool:
        runs = list(pool.map(run, [[(r + k) % n for k in range(n)] for r in range(samples)]))
    summary = {}
    for v in vendors:
        conv = [r["by_vendor"][v]["convinced"] for r in runs if r["by_vendor"][v]["convinced"] is not None]
        inv = [r["by_vendor"][v]["invite"] for r in runs if r["by_vendor"][v]["invite"] is not None]
        firsts = 0
        for r in runs:
            scores = {u: x["convinced"] for u, x in r["by_vendor"].items() if x["convinced"] is not None}
            if scores.get(v) is not None and all(scores[v] > s for u, s in scores.items() if u != v):
                firsts += 1
        summary[v] = {"convinced": statistics.fmean(conv) if conv else None, "invite": statistics.fmean(inv) if inv else None, "first_choices": firsts}
    return {
        "persona": persona,
        "question": question,
        "labels": list(labels),
        "swaps": swaps,
        "kept_names": [s for s in found if s not in swaps],
        "letters": [
            {"vendor": v, "blind_text": blind[i], "leftover": [s["original"] for s in swaps if s["original"].lower() in blind[i].lower()]}
            for i, v in enumerate(vendors)
        ],
        "runs": runs,
        "summary": summary,
    }


def _f(x: Optional[float], spec: str = ".2f") -> str:
    return "–" if x is None else format(x, spec)


def _decision_tokens(job: Dict[str, Any]) -> int:
    total = 0
    for level in job.get("single") or []:
        for rec in level["letters"].values():
            total += sum(r["decision"].get("input_tokens", 0) for r in rec["readers"][0]["replies"])
    total += sum(r["decision"].get("input_tokens", 0) for r in (job.get("side") or {}).get("runs", []))
    return total


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m letter_writer.persona_judge", description=__doc__.split("\n")[0])
    p.add_argument("jobs", nargs="+", help="<job id>[:vendor,vendor,...]")
    p.add_argument("--reader", default="gemini", help="vendor playing the reader; best one that wrote none of the letters (default gemini)")
    p.add_argument("--samples", type=int, default=2, help="replies per letter, and side-by-side runs (default 2)")
    args = p.parse_args(argv)
    if args.samples < 1:
        p.error("--samples must be at least 1")

    from .client import get_client
    from .clients.base import ModelVendor
    from .decision_model import PRICE_PER_MTOK_INPUT, decide

    # Fails here, before any reader call is paid for, when the key or the endpoint is wrong.
    probe = decide("A hiring reader said: I would invite them, a strong candidate.", {"invite": QUESTIONS["reply"]["invite"]})
    print(f"decision model {probe.get('model')}: reachable", flush=True)
    client = get_client(ModelVendor(args.reader))
    swapper = get_client(ModelVendor.OPENAI)  # finding names only, no judging, so a letter's vendor is fine
    stem = Path("trace", f"persona-judge-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
    stem.parent.mkdir(parents=True, exist_ok=True)
    out: Dict[str, Any] = {
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "method": {
            "paper": "Maier et al. 2025, arXiv:2510.08338",
            "reader_vendor": args.reader,
            "reader_model": client.get_model_for_role(ModelRole.FEEDBACK),
            "swap_model": "openai " + swapper.get_model_for_role(ModelRole.EXTRACTION),
            "decision_model": probe.get("model"),
            "embed_model": EMBED_MODEL,
            "samples": args.samples,
            "aspect_question": ASPECT_QUESTION,
            "side_question": SIDE_PREEMPT + SIDE_QUESTION,
            "strictness": list(STRICTNESS),
            "invite_at": INVITE_AT,
            "questions": QUESTIONS,
            "anchor_sets": [list(s) for s in ANCHOR_SETS],
            "swap_prompt": SWAP_PROMPT,
        },
        "jobs": [],
    }

    def save() -> None:
        stem.with_suffix(".json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")

    for job_spec in args.jobs:
        job_id, vendors = parse_spec(job_spec)
        meta, job_text, stored = load_job(job_id)
        stripped = {v: (ver, *strip_preamble(t)) for v, (ver, t) in final_letters(stored, vendors).items()}
        letters = {v: (ver, t) for v, (ver, t, _) in stripped.items()}
        missing = [v for v in vendors if v not in letters]
        if missing or len(letters) < 2:
            print(f"{job_id}: skipped, letters missing for {missing or 'all but one vendor'}", file=sys.stderr)
            continue
        name = str(meta.get("company_name") or job_id)
        job: Dict[str, Any] = {
            "id": job_id,
            "title": meta.get("job_title") or "",
            "company": meta.get("company_name") or "",
            "language": meta.get("language") or "",
            "job_text": job_text,
            "letters": [{"vendor": v, "version": ver, "text": t, "removed_preamble": cut} for v, (ver, t, cut) in stripped.items()],
        }
        out["jobs"].append(job)

        def on_level(lv: Dict[str, Any]) -> None:
            cells = " | ".join(
                f"{v} convinced {_f(s['convinced'])} invite {_f(s['invite'], '.0%')} ssr {_f(s['ssr'])}" for v, s in lv["summary"].items()
            )
            print(f"{name[:24]:24} · single, strictness {lv['level']} · {cells}", flush=True)
            job["single"] = job.get("single", []) + [lv]
            save()

        single_reads(letters, job_text=job_text, meta=meta, client=client, decide=decide, samples=args.samples, on_level=on_level)
        try:
            job["side"] = side_by_side(letters, job_text=job_text, meta=meta, client=client, decide=decide, samples=args.samples, swap_client=swapper)
            cells = " | ".join(f"{v} convinced {_f(s['convinced'])} first {s['first_choices']}/{args.samples}" for v, s in job["side"]["summary"].items())
            print(f"{name[:24]:24} · side by side · {cells}", flush=True)
        except Exception as exc:  # the single reads are already saved
            job["side"] = {"error": f"{type(exc).__name__}: {exc}"}
            print(f"{name[:24]:24} · side by side failed: {job['side']['error']}", file=sys.stderr, flush=True)
        save()
    tokens = sum(_decision_tokens(j) for j in out["jobs"])
    print(
        f"Reader cost: ${client.total_cost:.2f} · name swaps: ${swapper.total_cost:.2f} · decision model: {tokens} input tokens, ${tokens / 1e6 * PRICE_PER_MTOK_INPUT:.4f}"
        f" · saved {stem}.json"
    )
    return 0 if out["jobs"] else 1


if __name__ == "__main__":
    sys.exit(main())
