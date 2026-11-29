"""Compare vendors' letters for a few jobs with persona reads, for a report to check by eye.

    python -m letter_writer.persona_compare <job id>[:vendor,vendor,...] ... [--reader gemini] [--samples 2] [--readers addressee]

For each job, the final letter (else the draft) of each listed vendor (default: all) is read by
the same reader vendor and reader(s) ``--samples`` times each. Pick a reader vendor that wrote none
of the letters, so no model rates its own. Writes trace/persona-compare-<time>.json (everything a
report needs: postings, letters, prompts, replies, per-anchor similarities, rankings) and .md, and
prints each letter's score as it comes in.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .config import EMBED_MODEL
from .persona_read import ANCHOR_SETS, QUESTION, format_read, load_job, persona_read, reader_personas

# shortcut: one reply's spread is never taken below the 0.20 measured for the addressee over 20
# replies (BKW job, openai reader, 2026-11-21); two replies can agree by chance. Re-measure per reader vendor.
MIN_REPLY_SD = 0.20
PROMPT_LAYOUT = "========== Job posting:\n<posting>\n==========\n========== Cover letter:\n<letter>\n==========\n\n" + QUESTION


def parse_spec(spec: str) -> Tuple[str, List[str]]:
    """``<job id>[:vendor,vendor]`` -> (job id, vendors; empty means all)."""
    job, _, vendors = spec.partition(":")
    return job.strip(), [v.strip() for v in vendors.split(",") if v.strip()]


def final_letters(letters: Sequence[Tuple[str, str]], vendors: Sequence[str]) -> Dict[str, Tuple[str, str]]:
    """vendor -> (version, text): each vendor's final letter, else its draft, in ``vendors`` order
    (default: all, as stored). ``letters`` are :func:`persona_read.letters_of` pairs."""
    found: Dict[str, Tuple[str, str]] = {}
    for title, text in letters:
        vendor, version = title.rsplit(" ", 1)
        if vendor not in found or version == "final":
            found[vendor] = (version, text)
    return {v: found[v] for v in vendors if v in found} if vendors else found


def ranking(scores: Dict[str, List[float]]) -> Dict[str, Any]:
    """Letters by mean reply score. A gap to the next letter is ``clear`` when it is more than twice
    its noise: with n replies per letter, a gap moves by about sd * sqrt(2/n), sd being one reply's
    spread (pooled within letters, at least MIN_REPLY_SD)."""
    pooled = math.sqrt(statistics.fmean(statistics.variance(v) for v in scores.values()))
    sd = max(pooled, MIN_REPLY_SD)
    gap_se = sd * math.sqrt(2 / min(len(v) for v in scores.values()))
    order = sorted(scores, key=lambda t: statistics.fmean(scores[t]), reverse=True)
    rows = []
    for i, t in enumerate(order):
        mean = statistics.fmean(scores[t])
        gap = mean - statistics.fmean(scores[order[i + 1]]) if i + 1 < len(order) else None
        rows.append({"letter": t, "mean": mean, "replies": scores[t], "gap_to_next": gap, "clear": gap is not None and gap > 2 * gap_se})
    return {"pooled_reply_sd": pooled, "reply_sd_used": sd, "gap_se": gap_se, "order": rows}


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m letter_writer.persona_compare", description=__doc__.split("\n")[0])
    p.add_argument("jobs", nargs="+", help="<job id>[:vendor,vendor,...]")
    p.add_argument("--reader", default="gemini", help="vendor playing the readers; best one that wrote none of the letters (default gemini)")
    p.add_argument("--samples", type=int, default=2, help="replies per reader and letter (default 2)")
    p.add_argument("--readers", default="addressee", help="comma-separated: addressee, screener, manager, peer, project_manager, senior, ceo")
    args = p.parse_args(argv)
    if args.samples < 2:
        p.error("--samples must be at least 2 (the ranking needs a spread)")

    from .client import get_client
    from .clients.base import ModelRole, ModelVendor

    client = get_client(ModelVendor(args.reader))
    keys = [k.strip() for k in args.readers.split(",") if k.strip()]
    stem = Path("trace", f"persona-compare-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
    stem.parent.mkdir(parents=True, exist_ok=True)
    out: Dict[str, Any] = {
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "method": {
            "paper": "Maier et al. 2025, arXiv:2510.08338",
            "reader_vendor": args.reader,
            "reader_model": client.get_model_for_role(ModelRole.FEEDBACK),
            "embed_model": EMBED_MODEL,
            "samples": args.samples,
            "question": QUESTION,
            "prompt_layout": PROMPT_LAYOUT,
            "anchor_sets": [list(s) for s in ANCHOR_SETS],
            "min_reply_sd": MIN_REPLY_SD,
        },
        "jobs": [],
    }
    report: List[str] = []

    def save() -> None:
        stem.with_suffix(".json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
        stem.with_suffix(".md").write_text("\n".join(report), encoding="utf-8")

    for spec in args.jobs:
        job_id, vendors = parse_spec(spec)
        meta, job_text, stored = load_job(job_id)
        letters = final_letters(stored, vendors)
        missing = [v for v in vendors if v not in letters]
        if missing or len(letters) < 2:
            print(f"{job_id}: skipped, letters missing for {missing or 'all but one vendor'}", file=sys.stderr)
            continue
        personas = reader_personas(meta, keys)
        job: Dict[str, Any] = {
            "id": job_id,
            "title": meta.get("job_title") or "",
            "company": meta.get("company_name") or "",
            "language": meta.get("language") or "",
            "readers": personas,
            "job_text": job_text,
            "letters": [],
        }
        out["jobs"].append(job)
        report.append(f"# {job['title']} at {job['company']} ({job_id})\n")
        for vendor, (version, text) in letters.items():
            record = persona_read(text, job_text=job_text, meta=meta, client=client, personas=personas, samples=args.samples)
            record.pop("user_prompt")  # = PROMPT_LAYOUT with this job's posting and this letter
            job["letters"].append({"vendor": vendor, "version": version, "text": text, "record": record})
            scores = [r["mean"] for reader in record["readers"] for r in reader["replies"]]
            print(f"{job['company'][:28]:28} · {vendor:11} {version:5} · {record['mean']:.2f} ({', '.join(f'{s:.2f}' for s in scores)})", flush=True)
            report.append(format_read(f"{vendor} {version}", text, record))
            save()
        job["ranking"] = ranking({l["vendor"]: [r["mean"] for rd in l["record"]["readers"] for r in rd["replies"]] for l in job["letters"]})
        rk = job["ranking"]
        line = " > ".join(f"{r['letter']} {r['mean']:.2f}" + ("" if r["gap_to_next"] is None else (" (clear)" if r["clear"] else " (within noise)")) for r in rk["order"])
        print(f"  ranking: {line} · gap noise ±{rk['gap_se']:.2f}", flush=True)
        report.append(f"Ranking: {line} · gap noise ±{rk['gap_se']:.2f}\n")
        save()
    print(f"Reader cost: ${client.total_cost:.2f} · saved {stem}.json and {stem}.md")
    return 0 if out["jobs"] else 1


if __name__ == "__main__":
    sys.exit(main())
