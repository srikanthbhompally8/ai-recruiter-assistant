"""Semantic tier wired into SkillMatcherService (feature-flagged, off by default).

Uses a stub session (empty alias table, so the built-in dictionary applies) and
plain objects for candidates and jobs, so these tests need no database.
"""
from dataclasses import asdict
from types import SimpleNamespace

from app.services.skill_matcher_service import SkillMatcherService


class _EmptyQuery:
    def all(self):
        return []


class _StubSession:
    def query(self, *args, **kwargs):
        return _EmptyQuery()


def _candidate(skills):
    return SimpleNamespace(skills=skills, profile_json=None)


def _job(required, preferred=""):
    return SimpleNamespace(required_skills=required, nice_to_have_skills=preferred)


def _table_lookup(table, calls=None):
    """Lookup backed by a dict of normalized skill -> (canonical, similarity)."""

    def lookup(key):
        if calls is not None:
            calls.append(key)
        return table.get(key)

    return lookup


def _failing_lookup(key):
    raise AssertionError(f"semantic lookup must not be called (got {key!r})")


def _matcher(**kwargs):
    return SkillMatcherService(_StubSession(), **kwargs)


# A mix of exact, alias, related and missing skills.
CANDIDATE = _candidate("Python, k8s, terraformer, React, postgres")
JOB = _job("python, kubernetes, terraform, java", "docker, react")


def test_flag_off_output_is_identical_and_lookup_is_never_called():
    baseline = asdict(_matcher().match_skills(CANDIDATE, JOB))
    flagged_off = _matcher(semantic_lookup=_failing_lookup, semantic_enabled=False)
    assert asdict(flagged_off.match_skills(CANDIDATE, JOB)) == baseline


def test_default_settings_keep_the_tier_off():
    calls = []
    service = _matcher(semantic_lookup=_table_lookup({}, calls))
    result = service.match_skills(CANDIDATE, JOB)
    assert calls == []
    assert result.semantic_matches == [] and result.needs_review == []
    assert "semantic_match_count" not in result.gap_analysis


def test_flag_on_without_lookup_changes_nothing():
    baseline = asdict(_matcher().match_skills(CANDIDATE, JOB))
    service = _matcher(semantic_lookup=None, semantic_enabled=True)
    assert asdict(service.match_skills(CANDIDATE, JOB)) == baseline


def test_exact_and_alias_matches_are_never_overridden():
    # A lookup that would map every skill elsewhere with high similarity.
    calls = []
    lookup = _table_lookup({"python": ("java", 0.99), "k8s": ("docker", 0.99)}, calls)
    service = _matcher(semantic_lookup=lookup, semantic_enabled=True)
    result = service.match_skills(_candidate("Python, k8s"), _job("python, kubernetes"))
    assert {m.skill_name for m in result.exact_matches} == {"python", "kubernetes"}
    assert result.semantic_matches == [] and result.needs_review == []
    # Known aliases and canonical names never reach the lookup.
    assert calls == []


def test_accept_threshold_counts_as_semantic_match():
    lookup = _table_lookup({"terraformer": ("terraform", 0.60)})
    service = _matcher(semantic_lookup=lookup, semantic_enabled=True)
    off = _matcher().match_skills(_candidate("terraformer"), _job("terraform"))
    on = service.match_skills(_candidate("terraformer"), _job("terraform"))

    assert [m.skill_name for m in off.missing_required] == ["terraform"]
    assert [(m.skill_name, m.similarity) for m in on.semantic_matches] == [
        ("terraform", 0.6)
    ]
    assert on.missing_required == [] and on.exact_matches == []
    assert on.skills_match_score > off.skills_match_score
    assert on.gap_analysis["semantic_match_count"] == 1


def test_job_side_skill_can_resolve_semantically():
    lookup = _table_lookup({"tf": ("terraform", 0.80)})
    service = _matcher(semantic_lookup=lookup, semantic_enabled=True)
    result = service.match_skills(_candidate("terraform"), _job("tf"))
    assert [(m.skill_name, m.similarity) for m in result.semantic_matches] == [
        ("tf", 0.8)
    ]


def test_review_band_is_suggested_but_not_scored():
    lookup = _table_lookup({"terraformer": ("terraform", 0.55)})
    service = _matcher(semantic_lookup=lookup, semantic_enabled=True)
    off = _matcher().match_skills(_candidate("terraformer"), _job("terraform"))
    on = service.match_skills(_candidate("terraformer"), _job("terraform"))

    assert on.semantic_matches == []
    assert [(m.skill_name, m.similarity) for m in on.needs_review] == [
        ("terraform", 0.55)
    ]
    assert [m.skill_name for m in on.missing_required] == ["terraform"]
    assert on.skills_match_score == off.skills_match_score
    assert on.gap_analysis["needs_review_count"] == 1


def test_below_review_threshold_is_ignored():
    lookup = _table_lookup({"terraformer": ("terraform", 0.49)})
    service = _matcher(semantic_lookup=lookup, semantic_enabled=True)
    off = _matcher().match_skills(_candidate("terraformer"), _job("terraform"))
    on = service.match_skills(_candidate("terraformer"), _job("terraform"))
    assert on.semantic_matches == [] and on.needs_review == []
    assert on.skills_match_score == off.skills_match_score


def test_semantic_match_scores_below_exact_match():
    lookup = _table_lookup({"terraformer": ("terraform", 0.95)})
    service = _matcher(semantic_lookup=lookup, semantic_enabled=True)
    exact = service.match_skills(_candidate("terraform"), _job("terraform"))
    semantic = service.match_skills(_candidate("terraformer"), _job("terraform"))
    assert semantic.skills_match_score < exact.skills_match_score


def test_thresholds_can_be_overridden():
    lookup = _table_lookup({"terraformer": ("terraform", 0.65)})
    service = _matcher(
        semantic_lookup=lookup,
        semantic_enabled=True,
        semantic_accept=0.70,
        semantic_review=0.60,
    )
    result = service.match_skills(_candidate("terraformer"), _job("terraform"))
    assert result.semantic_matches == []
    assert [m.similarity for m in result.needs_review] == [0.65]


def test_lookup_errors_fall_back_to_no_semantic_match():
    def broken(key):
        raise RuntimeError("embedding service unavailable")

    off = _matcher().match_skills(_candidate("terraformer"), _job("terraform"))
    service = _matcher(semantic_lookup=broken, semantic_enabled=True)
    on = service.match_skills(_candidate("terraformer"), _job("terraform"))
    assert on.semantic_matches == [] and on.needs_review == []
    assert on.skills_match_score == off.skills_match_score


def test_lookups_are_cached_per_service():
    calls = []
    lookup = _table_lookup({"terraformer": ("terraform", 0.9)}, calls)
    service = _matcher(semantic_lookup=lookup, semantic_enabled=True)
    for _ in range(3):
        service.match_skills(_candidate("terraformer"), _job("terraform"))
    assert calls.count("terraformer") == 1
