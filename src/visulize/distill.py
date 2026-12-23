"""Distill many finished jobs into one focused agent skill.

Per-video outputs repeat each other and each covers one slice of a subject. This
module turns a set of finished jobs into a single skill an agent can load:

1. gather   — one source card per job (title, URL, summary, extracted principles,
              patterns, skill tree, demonstrated operations), with an id S1..Sn.
2. catalog  — LLM, map-reduce: merge the ideas across sources into distinct
              entries; every example cites the source it came from.
3. compose  — LLM: turn the catalog into a skill: when to use it, a workflow,
              rules, checklists and pitfalls, all pointing back at catalog entries.
4. render   — deterministic markdown. Citations to unknown sources and links to
              unknown entries are dropped, so nothing reaches the skill that the
              sources do not back.

Output lives in ``<data>/synthesis/<slug>/``: ``skill/SKILL.md`` plus
``skill/references/`` (a skill folder that can be copied as is), ``catalog.json``,
``composition.json``, and ``synthesis.md`` + ``meta.json`` so search_knowledge
serves the distilled reference as a synthesis document.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from visulize.storage import Storage
from visulize.work.executor import (
    DEFAULT_TIMEOUT_SECONDS,
    Backend,
    ExecRequest,
    ExecutorError,
    result_json_schema,
)
from visulize.work.models import TaskStatus, TaskType

logger = logging.getLogger("visulize.distill")

# One catalog call takes at most this many characters of source cards; more
# sources are cataloged in batches and the batch catalogs merged.
CATALOG_BATCH_CHARS = 120_000

_SOURCE_REF = re.compile(r"^S\d+$")

CATALOG_TEMPLATE: dict = {
    "_prompt": (
        "You are merging knowledge extracted from several videos about one subject into a "
        "catalog of DISTINCT ideas. Each source card has an id (S1, S2, ...). "
        "MERGE ideas that several sources state in different words into one entry and list "
        "every source that supports it; keep genuinely different ideas apart. "
        "Kinds: principle (why something works), pattern (a reusable arrangement or move), "
        "technique (how to do something concrete), workflow_step (a stage of the process), "
        "pitfall (a mistake and its fix). "
        "For each entry give: a short imperative 'rules' list (do / avoid) an agent can "
        "follow while designing; 'examples' that keep each source's named, specific cases "
        "(real objects, works, products, people) with the detail that makes the point, each "
        "with its source id; 'sources' (ids); and 'tensions' where sources disagree or the "
        "idea trades off against another entry. "
        "GROUNDING: Use only what the source cards contain. Never invent examples, values or "
        "sources; cite only ids that appear in the cards. Drop filler and generic advice "
        "that carries no information. "
        "Also report 'coverage': topics the sources cover well, and 'gaps': parts of the "
        "goal the sources do not cover or cover thinly."
    ),
    "entries": [
        {
            "id": "c1",
            "name": "Short name",
            "kind": "principle|pattern|technique|workflow_step|pitfall",
            "statement": "1-2 sentences",
            "rules": ["Do ...", "Avoid ..."],
            "examples": [{"source": "S1", "detail": "Named example and what it shows"}],
            "sources": ["S1", "S3"],
            "tensions": ["Trades off against ... (S2)"],
        }
    ],
    "coverage": ["Topic covered well"],
    "gaps": ["Part of the goal the sources do not cover"],
}

MERGE_PROMPT = (
    "You receive several partial catalogs built from different batches of sources about one "
    "subject. Merge them into one catalog with the same shape: combine entries that state the "
    "same idea (union their rules, examples, sources and tensions, keep the clearest "
    "statement), keep distinct ideas apart, renumber ids c1, c2, ... and merge coverage and "
    "gaps. Keep every source citation exactly as given; never add new examples or sources."
)

COMPOSE_TEMPLATE: dict = {
    "_prompt": (
        "Turn the catalog into ONE focused skill that an AI agent loads while doing the work "
        "described by the goal. Write for the agent at work, not for a reader learning the "
        "subject: imperative, specific, no filler. "
        "'name': kebab-case skill name. 'description': one sentence starting 'Use when' that "
        "says which requests should load this skill (under 300 characters). "
        "'workflow': the order to work in, each step with what to do, the decisions to make, "
        "the catalog entry ids it applies ('entries') and a check that tells the step is done. "
        "'rules': the most important catalog entries as one-line rules, each with its entry id. "
        "'checklists': review lists to run on a finished design. "
        "'pitfalls': symptom and fix, with entry ids. "
        "'vocabulary': terms the sources use that the agent should use the same way. "
        "Reference only entry ids that exist in the catalog. Do not add knowledge the catalog "
        "lacks; where the goal needs something the catalog does not cover, list it under "
        "'gaps' instead of filling it in."
    ),
    "name": "kebab-case-skill-name",
    "description": "Use when ...",
    "purpose": "2-3 sentences: what the skill helps the agent produce and the approach it takes",
    "workflow": [
        {
            "step": "Step name",
            "do": ["Action"],
            "decide": ["Decision and what it depends on"],
            "entries": ["c1"],
            "check": "How to tell this step is done",
        }
    ],
    "rules": [{"entry": "c1", "rule": "One-line rule"}],
    "checklists": [{"name": "Checklist name", "items": ["Question to ask of the design"]}],
    "pitfalls": [{"name": "Pitfall", "symptom": "What it looks like", "fix": "What to do", "entries": ["c2"]}],
    "vocabulary": [{"term": "Term", "meaning": "Meaning in this subject"}],
    "gaps": ["What the sources do not cover"],
}


# ---------------------------------------------------------------------------
# Gather
# ---------------------------------------------------------------------------


def _latest_result(tasks, task_type: TaskType) -> dict:
    done = [t for t in tasks if t.type == task_type and t.status == TaskStatus.COMPLETED]
    return (done[-1].result or {}) if done else {}


def _operations_digest(ops_result: dict) -> list[dict]:
    """Keep only what a demonstrated workflow needs: operation names and sequence steps."""
    ops = ops_result.get("operations") or []
    names = {o.get("id"): o.get("name") for o in ops if isinstance(o, dict)}
    digest = []
    for seq in ops_result.get("sequences") or []:
        if not isinstance(seq, dict):
            continue
        steps = []
        for step in seq.get("steps") or []:
            op_id = step.get("op") if isinstance(step, dict) else step
            steps.append(names.get(op_id, op_id))
        digest.append({"name": seq.get("name"), "steps": steps})
    if not digest and ops:
        digest.append({"name": "operations", "steps": [o.get("name") for o in ops if isinstance(o, dict)]})
    return digest


def gather_sources(storage: Storage, job_ids: list[str]) -> list[dict]:
    """Build one source card per finished job. Jobs without extracted knowledge are skipped."""
    cards: list[dict] = []
    for job_id in job_ids:
        tasks = storage.load_tasks(job_id)
        knowledge = _latest_result(tasks, TaskType.EXTRACT_KNOWLEDGE)
        if not knowledge:
            logger.warning("Skipping job %s: no completed extract_knowledge", job_id)
            continue
        meta = (storage.load_manifest(job_id) or {}).get("video_meta", {})
        ops = _latest_result(tasks, TaskType.CONSOLIDATE_OPERATIONS) or _latest_result(
            tasks, TaskType.EXTRACT_OPERATIONS
        )
        skill = knowledge.get("skill") or {}
        cards.append({
            "id": f"S{len(cards) + 1}",
            "job_id": job_id,
            "title": meta.get("title") or job_id,
            "url": meta.get("url", ""),
            "duration_seconds": meta.get("duration"),
            "summary": _latest_result(tasks, TaskType.COMPILE_SUMMARY).get("compiled_summary", ""),
            "principles": (knowledge.get("abstract") or {}).get("core_principles", []),
            "patterns": (knowledge.get("abstract") or {}).get("design_patterns", []),
            "strategies": (knowledge.get("abstract") or {}).get("optimization_strategies", []),
            "skills": (skill.get("skill_tree") or {}).get("core_skills", []),
            "steps": skill.get("steps", []),
            "demonstrated_workflows": _operations_digest(ops),
        })
    return cards


def _card_for_prompt(card: dict) -> dict:
    return {k: v for k, v in card.items() if k not in ("job_id", "duration_seconds")}


def batch_cards(cards: list[dict], max_chars: int | None = None) -> list[list[dict]]:
    max_chars = max_chars or CATALOG_BATCH_CHARS
    batches: list[list[dict]] = [[]]
    size = 0
    for card in cards:
        card_size = len(json.dumps(_card_for_prompt(card), ensure_ascii=False))
        if batches[-1] and size + card_size > max_chars:
            batches.append([])
            size = 0
        batches[-1].append(card)
        size += card_size
    return [b for b in batches if b]


# ---------------------------------------------------------------------------
# LLM steps
# ---------------------------------------------------------------------------


def _prompt(instructions: str, goal: str, payload_name: str, payload: object, template: dict) -> str:
    shape = {k: v for k, v in template.items() if not k.startswith("_")}
    return "\n\n".join([
        "You are one step of Visulize's distillation of many videos into one agent skill.",
        instructions,
        f"## Goal\n{goal}",
        f"## {payload_name}\n```json\n{json.dumps(payload, indent=2, ensure_ascii=False)}\n```",
        "## Output\nReturn ONLY one JSON object with this shape (values are examples or allowed "
        "options separated by '|'). No prose, no code fences.\n```json\n"
        + json.dumps(shape, indent=2, ensure_ascii=False) + "\n```",
    ])


class Distiller:
    def __init__(
        self,
        backend: Backend,
        workdir: Path,
        *,
        model: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS * 2,
        log: Callable[[str], None] = logger.info,
    ) -> None:
        self._backend = backend
        self._workdir = workdir.resolve()
        self._model = model
        self._timeout = timeout
        self._log = log

    def _ask(self, step: str, prompt: str, template: dict) -> dict:
        request = ExecRequest(
            task_type=f"distill_{step}",
            prompt=prompt,
            image_paths=[],
            json_schema=result_json_schema(template),
            workdir=self._workdir,
            timeout=self._timeout,
            model=self._model,
        )
        result = self._backend.run(request)
        missing = [k for k in template if not k.startswith("_") and k not in result]
        if missing:
            raise ExecutorError(f"distill {step} result is missing {missing}")
        return result

    def catalog(self, goal: str, cards: list[dict]) -> dict:
        batches = batch_cards(cards)
        partials = []
        for i, batch in enumerate(batches, 1):
            self._log(f"catalog batch {i}/{len(batches)}: {[c['id'] for c in batch]}")
            partials.append(self._ask(
                "catalog",
                _prompt(CATALOG_TEMPLATE["_prompt"], goal, "Source cards",
                        [_card_for_prompt(c) for c in batch], CATALOG_TEMPLATE),
                CATALOG_TEMPLATE,
            ))
        if len(partials) == 1:
            return partials[0]
        self._log(f"merging {len(partials)} partial catalogs")
        return self._ask(
            "merge", _prompt(MERGE_PROMPT, goal, "Partial catalogs", partials, CATALOG_TEMPLATE),
            CATALOG_TEMPLATE,
        )

    def compose(self, goal: str, catalog: dict, cards: list[dict]) -> dict:
        self._log("composing skill")
        payload = {
            "sources": [{"id": c["id"], "title": c["title"]} for c in cards],
            "catalog": catalog,
        }
        return self._ask(
            "compose", _prompt(COMPOSE_TEMPLATE["_prompt"], goal, "Catalog", payload, COMPOSE_TEMPLATE),
            COMPOSE_TEMPLATE,
        )


# ---------------------------------------------------------------------------
# Validation and rendering
# ---------------------------------------------------------------------------


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def clean_catalog(catalog: dict, source_ids: set[str]) -> tuple[dict, dict]:
    """Drop citations to unknown sources and entries no source supports."""
    dropped = {"citations": 0, "examples": 0, "entries": 0}
    entries = []
    for entry in _as_list(catalog.get("entries")):
        if not isinstance(entry, dict):
            continue
        sources = [s for s in _as_list(entry.get("sources")) if s in source_ids]
        dropped["citations"] += len(_as_list(entry.get("sources"))) - len(sources)
        examples = [
            e for e in _as_list(entry.get("examples"))
            if isinstance(e, dict) and e.get("source") in source_ids and e.get("detail")
        ]
        dropped["examples"] += len(_as_list(entry.get("examples"))) - len(examples)
        sources = sorted(set(sources) | {e["source"] for e in examples}, key=lambda s: int(s[1:]))
        if not sources:
            dropped["entries"] += 1
            continue
        entries.append({**entry, "sources": sources, "examples": examples})
    return {**catalog, "entries": entries}, dropped


def clean_composition(composition: dict, entry_ids: set[str]) -> tuple[dict, int]:
    """Keep only links to catalog entries that exist; rules must point at one."""
    dropped = 0

    def keep(ids) -> list[str]:
        nonlocal dropped
        ids = _as_list(ids)
        valid = [i for i in ids if i in entry_ids]
        dropped += len(ids) - len(valid)
        return valid

    workflow = [{**s, "entries": keep(s.get("entries"))} for s in _as_list(composition.get("workflow")) if isinstance(s, dict)]
    rules = []
    for rule in _as_list(composition.get("rules")):
        if isinstance(rule, dict) and rule.get("entry") in entry_ids and rule.get("rule"):
            rules.append(rule)
        else:
            dropped += 1
    pitfalls = [{**p, "entries": keep(p.get("entries"))} for p in _as_list(composition.get("pitfalls")) if isinstance(p, dict)]
    return {**composition, "workflow": workflow, "rules": rules, "pitfalls": pitfalls}, dropped


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "distilled-skill"


def _cite(sources: list[str]) -> str:
    return " ".join(f"[{s}]" for s in sources)


def _entry_anchor(entry: dict) -> str:
    return _slug(f"{entry['id']} {entry.get('name', '')}")


def render_skill(composition: dict, catalog: dict, cards: list[dict]) -> str:
    entries = {e["id"]: e for e in catalog["entries"]}

    def links(ids: list[str]) -> str:
        return ", ".join(
            f"[{entries[i].get('name', i)}](references/principles.md#{_entry_anchor(entries[i])})"
            for i in ids if i in entries
        )

    name = _slug(composition.get("name") or "distilled-skill")
    description = " ".join(str(composition.get("description", "")).split())
    lines = [
        "---",
        f"name: {name}",
        f"description: {json.dumps(description, ensure_ascii=False)}",
        "---",
        "",
        f"# {name.replace('-', ' ').title()}",
        "",
        str(composition.get("purpose", "")).strip(),
        "",
        f"Distilled from {len(cards)} sources ([list](references/sources.md)). Every rule links to "
        "its catalog entry in [references/principles.md](references/principles.md), which holds "
        "the reasoning, the sources' examples and the citations.",
        "",
        "## Workflow",
        "",
    ]
    for n, step in enumerate(composition["workflow"], 1):
        lines.append(f"### {n}. {step.get('step', '')}")
        lines.append("")
        lines += [f"- {a}" for a in _as_list(step.get("do"))]
        lines += [f"- **Decide:** {d}" for d in _as_list(step.get("decide"))]
        if step.get("check"):
            lines.append(f"- **Done when:** {step['check']}")
        if step["entries"]:
            lines.append(f"- **Applies:** {links(step['entries'])}")
        lines.append("")
    if composition["rules"]:
        lines += ["## Rules", ""]
        lines += [f"- {r['rule']} ({links([r['entry']])})" for r in composition["rules"]]
        lines.append("")
    checklists = [c for c in _as_list(composition.get("checklists")) if isinstance(c, dict)]
    if checklists:
        lines += ["## Review checklists", ""]
        for checklist in checklists:
            lines += [f"### {checklist.get('name', '')}", ""]
            lines += [f"- [ ] {item}" for item in _as_list(checklist.get("items"))]
            lines.append("")
    if composition["pitfalls"]:
        lines += ["## Pitfalls", ""]
        for p in composition["pitfalls"]:
            tail = f" ({links(p['entries'])})" if p["entries"] else ""
            lines.append(f"- **{p.get('name', '')}.** {p.get('symptom', '')} **Fix:** {p.get('fix', '')}{tail}")
        lines.append("")
    vocabulary = [v for v in _as_list(composition.get("vocabulary")) if isinstance(v, dict)]
    if vocabulary:
        lines += ["## Vocabulary", ""]
        lines += [f"- **{v.get('term', '')}**: {v.get('meaning', '')}" for v in vocabulary]
        lines.append("")
    gaps = _as_list(composition.get("gaps"))
    if gaps:
        lines += ["## Not covered by the sources", ""]
        lines += [f"- {g}" for g in gaps]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_principles(goal: str, catalog: dict, cards: list[dict]) -> str:
    lines = [
        "# Principles and techniques",
        "",
        f"Goal: {goal}",
        "",
        "Merged across sources; [S#] cites [sources.md](sources.md).",
        "",
    ]
    by_kind: dict[str, list[dict]] = {}
    for entry in catalog["entries"]:
        by_kind.setdefault(entry.get("kind", "principle"), []).append(entry)
    order = ["workflow_step", "principle", "pattern", "technique", "pitfall"]
    for kind in sorted(by_kind, key=lambda k: order.index(k) if k in order else len(order)):
        lines += [f"## {kind.replace('_', ' ').title()}s", ""]
        for entry in by_kind[kind]:
            lines += [
                f'<a id="{_entry_anchor(entry)}"></a>',
                f"### {entry.get('name', entry['id'])} {_cite(entry['sources'])}",
                "",
                str(entry.get("statement", "")).strip(),
                "",
            ]
            lines += [f"- {r}" for r in _as_list(entry.get("rules"))]
            if entry["examples"]:
                lines += ["", "**Examples:**", ""]
                lines += [f"- {e['detail']} [{e['source']}]" for e in entry["examples"]]
            tensions = _as_list(entry.get("tensions"))
            if tensions:
                lines += ["", "**Tensions:**", ""]
                lines += [f"- {t}" for t in tensions]
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_sources(catalog: dict, cards: list[dict]) -> str:
    counts: dict[str, int] = {}
    for entry in catalog["entries"]:
        for s in entry["sources"]:
            counts[s] = counts.get(s, 0) + 1
    lines = ["# Sources", "", "| Id | Title | Entries | Job |", "|----|-------|---------|-----|"]
    for card in cards:
        title = card["title"].replace("|", "/")
        link = f"[{title}]({card['url']})" if card.get("url") else title
        lines.append(f"| {card['id']} | {link} | {counts.get(card['id'], 0)} | `{card['job_id']}` |")
    for heading, key in (("Covered well", "coverage"), ("Gaps", "gaps")):
        items = _as_list(catalog.get(key))
        if items:
            lines += ["", f"## {heading}", ""] + [f"- {i}" for i in items]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def distill_collection(
    storage: Storage,
    job_ids: list[str],
    goal: str,
    backend: Backend,
    *,
    slug: str = "",
    model: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS * 2,
    reuse_catalog: bool = False,
    log: Callable[[str], None] = logger.info,
) -> dict:
    """Run gather → catalog → compose → render and write the skill. Returns meta."""
    slug = _slug(slug or goal)
    out_dir = storage.synthesis_dir / slug
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "topic": goal, "slug": slug, "kind": "distillation", "state": "running",
        "created_at": datetime.now(timezone.utc).isoformat(), "source_jobs": list(job_ids),
        "backend": backend.name, "pending_feedback_count": 0, "rewrite_threshold": 3,
        "total_feedbacks": 0, "total_reads": 0, "rewrite_count": 0, "last_rewrite": None,
        "source_queries": [goal],
    }
    storage.save_synthesis_meta(slug, meta)
    try:
        cards = gather_sources(storage, job_ids)
        if not cards:
            raise ExecutorError("None of the jobs has completed extract_knowledge")
        (out_dir / "sources.json").write_text(json.dumps(cards, indent=2, ensure_ascii=False))
        distiller = Distiller(backend, out_dir, model=model, timeout=timeout, log=log)
        source_ids = {c["id"] for c in cards}

        catalog_path = out_dir / "catalog.json"
        if reuse_catalog and catalog_path.exists():
            raw_catalog = json.loads(catalog_path.read_text())
        else:
            raw_catalog = distiller.catalog(goal, cards)
            catalog_path.write_text(json.dumps(raw_catalog, indent=2, ensure_ascii=False))
        catalog, dropped = clean_catalog(raw_catalog, source_ids)

        raw_composition = distiller.compose(goal, catalog, cards)
        (out_dir / "composition.json").write_text(json.dumps(raw_composition, indent=2, ensure_ascii=False))
        composition, dropped_links = clean_composition(raw_composition, {e["id"] for e in catalog["entries"]})

        skill_dir = out_dir / "skill"
        if skill_dir.exists():
            shutil.rmtree(skill_dir)
        (skill_dir / "references").mkdir(parents=True)
        principles = render_principles(goal, catalog, cards)
        (skill_dir / "SKILL.md").write_text(render_skill(composition, catalog, cards))
        (skill_dir / "references" / "principles.md").write_text(principles)
        (skill_dir / "references" / "sources.md").write_text(render_sources(catalog, cards))
        storage.save_synthesis_doc(slug, principles)

        meta.update({
            "state": "completed",
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "skill_name": _slug(composition.get("name") or slug),
            "skill_dir": str(skill_dir),
            "sources": len(cards),
            "entries": len(catalog["entries"]),
            "dropped": {**dropped, "links": dropped_links},
        })
    except Exception as exc:
        meta.update({"state": "error", "error": f"{type(exc).__name__}: {exc}"})
        storage.save_synthesis_meta(slug, meta)
        raise
    storage.save_synthesis_meta(slug, meta)
    return meta


def main(argv: list[str] | None = None) -> int:
    import argparse
    import os

    from visulize.work.executor import BACKEND_NAMES, make_backend

    parser = argparse.ArgumentParser(
        prog="python -m visulize.distill",
        description="Distill finished jobs into one agent skill.",
    )
    parser.add_argument("goal", help="What the skill is for, in a sentence")
    parser.add_argument("job_ids", nargs="+", help="Finished jobs to distill")
    parser.add_argument("--slug", default="", help="Output folder name (default: from the goal)")
    parser.add_argument("--executor", default="claude", choices=BACKEND_NAMES)
    parser.add_argument("--model", default=None)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS * 2)
    parser.add_argument("--reuse-catalog", action="store_true",
                        help="Skip the catalog step and recompose from the saved catalog.json")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    storage = Storage(data_dir=Path(os.environ.get("VISULIZE_DATA_DIR", "./data")))
    meta = distill_collection(
        storage, args.job_ids, args.goal, make_backend(args.executor, args.model),
        slug=args.slug, model=args.model, timeout=args.timeout, reuse_catalog=args.reuse_catalog,
    )
    print(json.dumps(meta, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
