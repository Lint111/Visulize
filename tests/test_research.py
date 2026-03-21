"""Tests for ResearchGatherer context builder."""

from visulize.pipeline.research import ResearchGatherer


def test_research_gatherer_init():
    rg = ResearchGatherer(topic="tree procedural generation", budget=5)
    assert rg.topic == "tree procedural generation"
    assert rg.budget == 5
    assert rg.depth_limit == 2
    assert rg.current_depth == 0
    assert rg.processed_urls == set()


def test_build_search_context():
    rg = ResearchGatherer(topic="L-systems plant growth", budget=10)
    ctx = rg.build_search_context(existing_topics=["L-systems basics"])
    assert ctx["topic"] == "L-systems plant growth"
    assert ctx["budget"] == 10
    assert "L-systems basics" in ctx["existing_topics"]


def test_build_search_context_defaults():
    rg = ResearchGatherer(topic="shaders", budget=3)
    ctx = rg.build_search_context()
    assert ctx["existing_topics"] == []
    assert ctx["deferred_sources"] == []
    assert ctx["depth"] == 0
    assert ctx["depth_limit"] == 2


def test_build_search_context_with_deferred():
    rg = ResearchGatherer(topic="shaders", budget=3)
    deferred = [{"url": "https://d.com", "title": "D"}]
    ctx = rg.build_search_context(deferred_sources=deferred)
    assert ctx["deferred_sources"] == deferred


def test_build_triage_context():
    rg = ResearchGatherer(topic="tree generation", budget=5)
    candidates = [
        {"url": "https://example.com/a", "title": "Paper A", "relevance_score": 0.9},
        {"url": "https://example.com/b", "title": "Paper B", "relevance_score": 0.5},
    ]
    ctx = rg.build_triage_context(candidates, existing_topics=[])
    assert ctx["topic"] == "tree generation"
    assert len(ctx["candidates"]) == 2
    assert ctx["budget"] == 5


def test_build_triage_context_defaults():
    rg = ResearchGatherer(topic="noise", budget=4)
    candidates = [{"url": "https://x.com", "title": "X"}]
    ctx = rg.build_triage_context(candidates)
    assert ctx["existing_topics"] == []


def test_build_triage_context_filters_processed_urls():
    rg = ResearchGatherer(topic="noise", budget=4)
    rg.processed_urls.add("https://already.com")
    candidates = [
        {"url": "https://already.com", "title": "Already seen"},
        {"url": "https://new.com", "title": "New"},
    ]
    ctx = rg.build_triage_context(candidates)
    assert len(ctx["candidates"]) == 1
    assert ctx["candidates"][0]["url"] == "https://new.com"


def test_apply_triage_result():
    rg = ResearchGatherer(topic="trees", budget=2)
    triage_result = {
        "prioritized": [
            {"url": "https://a.com", "title": "A", "priority": 1, "score": 0.95},
            {"url": "https://b.com", "title": "B", "priority": 2, "score": 0.8},
        ],
        "deferred": [
            {"url": "https://c.com", "title": "C", "score": 0.4, "defer_reason": "low relevance"},
        ],
    }
    to_process, deferred = rg.apply_triage_result(triage_result)
    assert len(to_process) == 2
    assert len(deferred) == 1
    assert to_process[0]["url"] == "https://a.com"


def test_apply_triage_result_respects_budget():
    rg = ResearchGatherer(topic="trees", budget=1)
    triage_result = {
        "prioritized": [
            {"url": "https://a.com", "title": "A", "priority": 1, "score": 0.95},
            {"url": "https://b.com", "title": "B", "priority": 2, "score": 0.8},
        ],
        "deferred": [],
    }
    to_process, deferred = rg.apply_triage_result(triage_result)
    assert len(to_process) == 1
    assert len(deferred) == 1
    assert deferred[0]["url"] == "https://b.com"


def test_apply_triage_result_tracks_processed_urls():
    rg = ResearchGatherer(topic="trees", budget=5)
    triage_result = {
        "prioritized": [
            {"url": "https://a.com", "title": "A", "priority": 1, "score": 0.95},
        ],
        "deferred": [],
    }
    rg.apply_triage_result(triage_result)
    assert "https://a.com" in rg.processed_urls


def test_apply_triage_result_skips_already_processed():
    rg = ResearchGatherer(topic="trees", budget=5)
    rg.processed_urls.add("https://a.com")
    triage_result = {
        "prioritized": [
            {"url": "https://a.com", "title": "A", "priority": 1, "score": 0.95},
            {"url": "https://b.com", "title": "B", "priority": 2, "score": 0.8},
        ],
        "deferred": [],
    }
    to_process, deferred = rg.apply_triage_result(triage_result)
    assert len(to_process) == 1
    assert to_process[0]["url"] == "https://b.com"


def test_research_runner_spawn_search(tmp_path):
    from visulize.storage import Storage
    from visulize.work.models import Job, TaskType
    from visulize.pipeline.research_runner import start_research_pipeline

    storage = Storage(data_dir=tmp_path)
    job = Job.create(source="tree procedural generation", options={"mode": "research", "budget": 5})
    storage.save_job(job)
    start_research_pipeline(job.id, storage)
    tasks = storage.load_tasks(job.id)
    search_tasks = [t for t in tasks if t.type == TaskType.SEARCH_SOURCES]
    assert len(search_tasks) == 1
    assert search_tasks[0].context["topic"] == "tree procedural generation"
    assert search_tasks[0].context["budget"] == 5
