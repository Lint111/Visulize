"""Tests for TopicIndex data model and heuristic matching."""

import json

from visulize.topic_index import TopicIndex


class TestTopicIndexAdd:
    def test_add_new_topic(self):
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        assert "color ramp" in idx._entries
        entry = idx._entries["color ramp"]
        assert entry["canonical"] == "Color Ramp"
        assert entry["variants"] == ["Color Ramp"]
        assert entry["sections"] == [0]

    def test_add_exact_duplicate_case_insensitive(self):
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        idx.add("color ramp", task_id="t2", section_index=1)
        assert len(idx._entries) == 1
        assert idx._entries["color ramp"]["sections"] == [0, 1]

    def test_add_does_not_duplicate_sections(self):
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        idx.add("Color Ramp", task_id="t2", section_index=0)
        assert idx._entries["color ramp"]["sections"] == [0]

    def test_add_stores_variant(self):
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        idx.add("color ramp for shading", task_id="t2", section_index=1)
        # "color ramp for shading" won't prefix-match "Color Ramp" (only 2 shared words)
        # So it creates a new entry
        assert len(idx._entries) == 2


class TestTopicIndexPrefixMatch:
    def test_prefix_match_merges_topics(self):
        idx = TopicIndex()
        idx.add("Distribute Points on Faces for object scattering", task_id="t1", section_index=0)
        idx.add("Distribute Points on Faces for surface scattering", task_id="t2", section_index=2)
        # 5 shared prefix words ("Distribute Points on Faces for") → merge
        assert len(idx._entries) == 1
        key = list(idx._entries.keys())[0]
        entry = idx._entries[key]
        assert entry["canonical"] == "Distribute Points on Faces for"
        assert len(entry["variants"]) == 2
        assert set(entry["sections"]) == {0, 2}

    def test_short_prefix_does_not_merge(self):
        """Fewer than 4 shared prefix words should NOT merge."""
        idx = TopicIndex()
        idx.add("Mix Color for blending", task_id="t1", section_index=0)
        idx.add("Mix Color for shading", task_id="t2", section_index=1)
        # "Mix Color for" = 3 shared words < threshold of 4
        assert len(idx._entries) == 2


class TestTopicIndexContainment:
    def test_containment_merges_shorter_canonical(self):
        idx = TopicIndex()
        idx.add("Data Transfer modifier", task_id="t1", section_index=0)
        idx.add("Data Transfer modifier for vertex normal baking", task_id="t2", section_index=1)
        # "Data Transfer modifier" is a substring → merge under shorter
        assert len(idx._entries) == 1
        entry = list(idx._entries.values())[0]
        assert entry["canonical"] == "Data Transfer modifier"
        assert len(entry["variants"]) == 2

    def test_containment_min_length(self):
        """Very short substrings (< 3 words) should not trigger containment."""
        idx = TopicIndex()
        idx.add("Set Position", task_id="t1", section_index=0)
        idx.add("Set Position node limited to Z-axis via Combine XYZ", task_id="t2", section_index=1)
        # "Set Position" = 2 words, below containment threshold of 3
        assert len(idx._entries) == 2


class TestTopicIndexSerialization:
    def test_round_trip(self):
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        idx.add("Distribute Points on Faces for scattering", task_id="t2", section_index=1)

        data = idx.to_dict()
        restored = TopicIndex.from_dict(data)
        assert len(restored._entries) == len(idx._entries)
        assert restored.to_dict() == data

    def test_to_compact_list(self):
        idx = TopicIndex()
        idx.add("Color Ramp", task_id="t1", section_index=0)
        idx.add("Color Ramp", task_id="t2", section_index=2)
        compact = idx.to_compact_list()
        assert len(compact) == 1
        assert compact[0]["name"] == "Color Ramp"
        assert compact[0]["seen_in"] == 2


class TestTopicIndexExtractFromResult:
    def test_extract_analyze_frames(self):
        idx = TopicIndex()
        result = {
            "analysis": {
                "techniques_observed": ["Color Ramp", "Noise Texture"]
            }
        }
        idx.extract_and_add(result, task_id="t1", section_index=0)
        assert len(idx._entries) == 2

    def test_extract_annotate_section(self):
        idx = TopicIndex()
        result = {
            "key_techniques": ["Distribute Points on Faces", "Instance on Points"]
        }
        idx.extract_and_add(result, task_id="t1", section_index=0)
        assert len(idx._entries) == 2

    def test_extract_handles_empty(self):
        idx = TopicIndex()
        idx.extract_and_add({}, task_id="t1", section_index=0)
        assert len(idx._entries) == 0
