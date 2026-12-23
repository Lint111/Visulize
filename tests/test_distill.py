"""Distilling several finished jobs into one agent skill."""

from __future__ import annotations

import json

import pytest

from visulize import distill
from visulize.storage import Storage
from visulize.work.executor import ExecutorError
from visulize.work.models import Job, JobStatus, Task, TaskStatus, TaskType


def _finished_job(store: Storage, title: str, *, knowledge: bool = True, ops: dict | None = None) -> str:
    job = Job.create(source=f"https://youtube.com/watch?v={title[:11]}")
    job.update_status(JobStatus.READY)
    store.save_job(job)
    store.save_manifest(job.id, [], {"title": title, "url": f"https://x/{title}", "duration": 60})
    results = {TaskType.COMPILE_SUMMARY: {"compiled_summary": f"{title} summary"}}
    if knowledge:
        results[TaskType.EXTRACT_KNOWLEDGE] = {
            "skill": {"skill_tree": {"core_skills": [{"id": "s1", "name": f"{title} skill"}]}, "steps": ["Step 1"]},
            "abstract": {
                "core_principles": [{"name": f"{title} principle", "evidence": [{"technique": "Strv 103"}]}],
                "design_patterns": [], "optimization_strategies": [],
            },
        }
    if ops is not None:
        results[TaskType.CONSOLIDATE_OPERATIONS] = ops
    tasks = []
    for task_type, result in results.items():
        task = Task.create(job_id=job.id, task_type=task_type, context={})
        task.status = TaskStatus.COMPLETED
        task.result = result
        tasks.append(task)
    store.save_tasks(job.id, tasks)
    return job.id


CATALOG = {
    "entries": [
        {"id": "c1", "name": "Silhouette first", "kind": "principle", "statement": "Read the shape first.",
         "rules": ["Block the silhouette before detail"],
         "examples": [{"source": "S1", "detail": "Strv 103 turretless hull"},
                      {"source": "S9", "detail": "invented example"}],
         "sources": ["S1", "S9"], "tensions": []},
        {"id": "c2", "name": "Unbacked idea", "kind": "pattern", "statement": "x",
         "rules": [], "examples": [], "sources": ["S7"], "tensions": []},
        {"id": "c3", "name": "Scale cues", "kind": "technique", "statement": "Show familiar parts.",
         "rules": ["Add a known-size feature"], "examples": [], "sources": ["S2"], "tensions": []},
    ],
    "coverage": ["form"],
    "gaps": ["interiors"],
}

COMPOSITION = {
    "name": "Ship Authoring",
    "description": "Use when designing a spaceship.",
    "purpose": "Design ships that read clearly.",
    "workflow": [{"step": "Block out", "do": ["Sketch silhouettes"], "decide": [], "entries": ["c1", "c2"], "check": "One shape chosen"}],
    "rules": [{"entry": "c1", "rule": "Silhouette before detail"}, {"entry": "c99", "rule": "Made up"}],
    "checklists": [{"name": "Readability", "items": ["Is the front obvious?"]}],
    "pitfalls": [{"name": "Noise", "symptom": "Detail everywhere", "fix": "Leave rest areas", "entries": ["c3"]}],
    "vocabulary": [{"term": "Greeble", "meaning": "Small surface detail"}],
    "gaps": ["Interior layout"],
}


class ScriptedBackend:
    name = "scripted"

    def __init__(self, catalog=CATALOG, composition=COMPOSITION):
        self.catalog = catalog
        self.composition = composition
        self.requests = []

    def run(self, request):
        self.requests.append(request)
        if request.task_type == "distill_compose":
            return json.loads(json.dumps(self.composition))
        return json.loads(json.dumps(self.catalog))


@pytest.fixture
def store(tmp_path) -> Storage:
    return Storage(data_dir=tmp_path / "data")


class TestGather:
    def test_cards_carry_knowledge_and_demonstrated_workflows(self, store):
        ops = {"operations": [{"id": "op_001", "name": "draw_cutter"}],
               "sequences": [{"name": "Cut panel", "steps": [{"op": "op_001"}]}]}
        a = _finished_job(store, "Alpha", ops=ops)
        b = _finished_job(store, "Beta", knowledge=False)
        c = _finished_job(store, "Gamma")

        cards = distill.gather_sources(store, [a, b, c])

        assert [(card["id"], card["title"]) for card in cards] == [("S1", "Alpha"), ("S2", "Gamma")]
        assert cards[0]["summary"] == "Alpha summary"
        assert cards[0]["principles"][0]["name"] == "Alpha principle"
        assert cards[0]["demonstrated_workflows"] == [{"name": "Cut panel", "steps": ["draw_cutter"]}]
        assert cards[1]["demonstrated_workflows"] == []

    def test_batches_split_by_size_and_keep_order(self):
        cards = [{"id": f"S{i}", "job_id": "j", "title": "t", "summary": "x" * 100} for i in range(5)]
        batches = distill.batch_cards(cards, max_chars=300)
        assert [[c["id"] for c in b] for b in batches] == [["S0", "S1"], ["S2", "S3"], ["S4"]]


class TestCleaning:
    def test_unknown_sources_and_unbacked_entries_are_dropped(self):
        catalog, dropped = distill.clean_catalog(CATALOG, {"S1", "S2"})
        assert [e["id"] for e in catalog["entries"]] == ["c1", "c3"]
        assert catalog["entries"][0]["sources"] == ["S1"]
        assert [e["detail"] for e in catalog["entries"][0]["examples"]] == ["Strv 103 turretless hull"]
        assert dropped == {"citations": 2, "examples": 1, "entries": 1}

    def test_links_to_missing_entries_are_dropped(self):
        composition, dropped = distill.clean_composition(COMPOSITION, {"c1", "c3"})
        assert composition["workflow"][0]["entries"] == ["c1"]
        assert [r["entry"] for r in composition["rules"]] == ["c1"]
        assert dropped == 2


class TestDistillCollection:
    def test_writes_skill_references_and_synthesis(self, store):
        jobs = [_finished_job(store, "Alpha"), _finished_job(store, "Beta")]
        backend = ScriptedBackend()

        meta = distill.distill_collection(store, jobs, "Authoring spaceships", backend, slug="ships")

        assert [r.task_type for r in backend.requests] == ["distill_catalog", "distill_compose"]
        assert meta["state"] == "completed" and meta["entries"] == 2 and meta["sources"] == 2
        assert meta["dropped"] == {"citations": 2, "examples": 1, "entries": 1, "links": 2}
        out = store.synthesis_dir / "ships"
        skill = (out / "skill" / "SKILL.md").read_text()
        assert skill.startswith('---\nname: ship-authoring\ndescription: "Use when designing a spaceship."\n---')
        assert "(references/principles.md#c1-silhouette-first)" in skill
        assert "Made up" not in skill and "Unbacked idea" not in skill
        principles = (out / "skill" / "references" / "principles.md").read_text()
        assert '<a id="c1-silhouette-first"></a>' in principles
        assert "Strv 103 turretless hull [S1]" in principles and "invented example" not in principles
        sources = (out / "skill" / "references" / "sources.md").read_text()
        assert "| S1 | [Alpha](https://x/Alpha) | 1 |" in sources and "- interiors" in sources
        assert store.load_synthesis_doc("ships") == principles
        assert store.load_synthesis_meta("ships")["kind"] == "distillation"

    def test_many_sources_are_cataloged_in_batches_then_merged(self, store, monkeypatch):
        monkeypatch.setattr(distill, "CATALOG_BATCH_CHARS", 10)
        jobs = [_finished_job(store, name) for name in ("Alpha", "Beta", "Gamma")]
        backend = ScriptedBackend()
        distill.distill_collection(store, jobs, "goal", backend, slug="b")
        assert [r.task_type for r in backend.requests] == [
            "distill_catalog", "distill_catalog", "distill_catalog", "distill_merge", "distill_compose",
        ]

    def test_reuse_catalog_only_recomposes(self, store):
        jobs = [_finished_job(store, "Alpha"), _finished_job(store, "Beta")]
        distill.distill_collection(store, jobs, "goal", ScriptedBackend(), slug="r")
        backend = ScriptedBackend()
        distill.distill_collection(store, jobs, "goal", backend, slug="r", reuse_catalog=True)
        assert [r.task_type for r in backend.requests] == ["distill_compose"]

    def test_incomplete_result_records_error(self, store):
        jobs = [_finished_job(store, "Alpha")]
        with pytest.raises(ExecutorError):
            distill.distill_collection(store, jobs, "goal", ScriptedBackend(catalog={"entries": []}), slug="e")
        meta = store.load_synthesis_meta("e")
        assert meta["state"] == "error" and "missing" in meta["error"]


class TestServerHandler:
    def test_validates_input(self, store):
        from visulize.server import _handle_distill_collection

        job = _finished_job(store, "Alpha")
        assert "error" in _handle_distill_collection([], "goal", store, start_thread=False)
        assert "error" in _handle_distill_collection([job], " ", store, start_thread=False)
        assert "error" in _handle_distill_collection(["nope"], "goal", store, start_thread=False)
        assert "error" in _handle_distill_collection([job], "goal", store, executor="gpt", start_thread=False)
        started = _handle_distill_collection([job], "Ship Design!", store, executor="codex", start_thread=False)
        assert started == {"status": "started", "slug": "ship-design", "sources": 1, "executor": "codex"}
