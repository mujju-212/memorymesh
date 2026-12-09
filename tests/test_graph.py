"""Graph: multi-hop traverse, semantic contradictions, draft verifier, ask."""

from __future__ import annotations


def test_multihop_traverse(mm):
    mm.remember(subject="Rahul", predicate="owns_project", value="CampusConnect",
                quote="Rahul owns CampusConnect", source_id="s",
                source_class="DOCUMENT", agent_id="admin@local")
    mm.remember(subject="CampusConnect", predicate="framework", value="FastAPI",
                quote="CampusConnect uses FastAPI", source_id="s",
                source_class="DOCUMENT", agent_id="admin@local")
    paths = mm.traverse("Rahul", max_hops=3)
    assert paths, "expected at least one multi-hop path"
    assert any(p["answer_value"] == "FastAPI" for p in paths)


def test_semantic_contradiction_detected(mm):
    mm.remember(subject="App", predicate="auth_method", value="no cookies",
                quote="no cookies allowed", source_id="s",
                source_class="DOCUMENT", agent_id="admin@local")
    mm.remember(subject="App", predicate="database", value="HTTP-only cookies",
                quote="uses HTTP-only cookies", source_id="s",
                source_class="DOCUMENT", agent_id="admin@local")
    clashes = mm.detect_semantic_contradictions()
    assert clashes, "expected a NEGATION_CLASH"
    assert clashes[0]["kind"] == "NEGATION_CLASH"


def test_verify_draft_catches_contradiction(mm):
    mm.remember(subject="CampusConnect", predicate="framework", value="FastAPI",
                quote="CampusConnect uses FastAPI", source_id="s",
                source_class="DOCUMENT", agent_id="admin@local")
    verdict = mm.verify_draft("CampusConnect uses Flask")
    assert verdict["grounded"] is False
    assert verdict["contradictions"]


def test_ask_answers_from_memory(mm):
    mm.remember(subject="CampusConnect", predicate="framework", value="FastAPI",
                quote="CampusConnect uses FastAPI", source_id="s",
                source_class="DOCUMENT", agent_id="admin@local")
    ans = mm.ask("What framework does CampusConnect use?")
    assert ans["result"]["primary_beliefs"]
    assert ans["result"]["primary_beliefs"][0]["value"] == "FastAPI"
