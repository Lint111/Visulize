"""Tests for visulize.search.topic_matcher."""

from visulize.search.topic_matcher import (
    find_matching_topic,
    should_merge,
    slugify,
)


def test_slugify():
    assert slugify("Procedural Grass Rendering") == "procedural-grass-rendering"
    # Strips punctuation
    assert slugify("Hello, World! (test)") == "hello-world-test"


def test_match_exact_query():
    """Query found verbatim in a topic's source_queries returns that topic."""
    topic = {
        "name": "Grass Techniques",
        "source_queries": ["grass shading", "lawn rendering"],
    }
    result = find_matching_topic("grass shading", [topic])
    assert result is topic


def test_match_topic_jaccard():
    """Query with Jaccard >= 0.5 against topic name matches."""
    topic = {"name": "Procedural Grass Rendering"}
    result = find_matching_topic("grass rendering techniques", [topic])
    assert result is topic


def test_no_match():
    """Unrelated query returns None."""
    topic = {"name": "Grass Rendering"}
    result = find_matching_topic("water simulation", [topic])
    assert result is None


def test_match_bidirectional_containment():
    """Short query contained in a longer source_query matches."""
    topic = {
        "name": "Stylized Grass",
        "source_queries": ["stylized grass UE5"],
    }
    result = find_matching_topic("grass", [topic])
    assert result is topic


def test_should_merge_yes():
    """High Jaccard overlap triggers merge."""
    existing = ["Procedural Grass Rendering"]
    # Jaccard: {"procedural","grass","rendering","techniques"} ∩ {"procedural","grass","rendering"} = 3/4 = 0.75
    result = should_merge("Procedural Grass Rendering Techniques", existing)
    assert result == "Procedural Grass Rendering"


def test_should_merge_no():
    """Unrelated topic does not trigger merge."""
    existing = ["Procedural Grass Rendering"]
    result = should_merge("Water Simulation Physics", existing)
    assert result is None
