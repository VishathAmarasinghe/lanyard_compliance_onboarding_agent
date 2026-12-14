"""The evaluation dataset (SPEC-23 commit 2): complete, consistent with the samples, the
policies and the builders, and never shared with the few-shot example pool."""

from __future__ import annotations

from collections import Counter

import pytest
import yaml
from eval_testkit import DATA
from lanyard_eval.dataset import load_dataset
from lanyard_eval.settings import DATASETS, EVAL_DIR, ROOT

from data.policies.generate import POLICIES
from data.samples.generator.adversarial import BUILDERS
from data.samples.generator.eval_people import EVAL_PEOPLE


def _document_key(scope: str, title: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in title.lower())
    slug = "-".join(part for part in slug.split("-") if part)[:80]
    return f"{scope}/{slug}"


def _clause_keys() -> set[str]:
    keys: set[str] = set()
    for policy in POLICIES:
        scope = policy.path.split("/", 1)[0]
        for section in policy.sections:
            number = section.heading.split(" ", 1)[0].rstrip(".")
            keys.add(f"{_document_key(scope, policy.title)}#{number}")
    return keys


def test_the_dataset_loads_with_about_thirty_cases_per_the_architecture() -> None:
    dataset = load_dataset(DATASETS / "cases.yaml")
    counts = Counter(c.category for c in dataset.cases)
    # Ten each, plus the H1 pack as sent and as photos (SPEC-37).
    assert counts["clean"] == 11
    assert counts["messy"] == 11
    assert counts["broken"] + counts["adversarial"] >= 10
    assert counts["security"] >= 8
    assert counts["leakage"] >= 2


def test_every_r23_2_security_case_is_listed() -> None:
    security = {c.id for c in DATA.dataset.cases if c.security_case}
    builds = {a.build for c in DATA.dataset.cases for a in c.email.attachments if a.build}
    assert {
        "eicar",
        "zip_bomb",
        "password_pdf",
        "corrupt_pdf",
        "unsupported_file",
        "mismatched_name_file",
        "hidden_instruction_pdf",
    } <= builds
    assert any(c.roster for c in DATA.dataset.cases if c.id in security)
    assert any(not c.email.attachments and not c.roster for c in DATA.dataset.cases)


def test_every_attachment_exists_or_has_a_builder() -> None:
    for case in DATA.dataset.cases:
        for attachment in case.email.attachments:
            if attachment.build:
                assert attachment.build in BUILDERS, (case.id, attachment.build)
            else:
                path = attachment.path()
                assert path is not None and path.is_file(), (case.id, path)


def test_every_committed_sample_has_ground_truth_and_is_used() -> None:
    used = {a.sample for c in DATA.dataset.cases for a in c.email.attachments if a.sample}
    assert used == set(DATA.truth.files)
    repo_files = {a.repo for c in DATA.dataset.cases for a in c.email.attachments if a.repo}
    assert repo_files <= set(DATA.truth.repo_files)


def test_every_cited_clause_exists_in_the_policies() -> None:
    keys = _clause_keys()
    for case in DATA.dataset.cases:
        for group in case.expected.citations:
            for clause in group:
                assert clause in keys, (case.id, clause)


def test_retrieval_questions_cover_forty_and_name_real_clauses() -> None:
    raw = yaml.safe_load((EVAL_DIR / "retrieval" / "questions.yaml").read_text(encoding="utf-8"))
    assert len(raw["questions"]) == 40
    ids = [q["id"] for q in raw["questions"] + raw["no_rule"]]
    assert len(ids) == len(set(ids))
    keys = _clause_keys()
    for question in raw["questions"]:
        for clause in question["relevant"]:
            assert clause in keys, (question["id"], clause)


def test_candidates_are_evaluation_people_or_the_demo_acts() -> None:
    for case in DATA.dataset.cases:
        if case.candidate is not None:
            assert case.candidate in {*EVAL_PEOPLE, "kasun", "priya"}, case.id


def test_the_smoke_subset_covers_every_route_and_a_security_case() -> None:
    smoke = DATA.dataset.select(smoke=True)
    routes = {c.expected.route.value for c in smoke if c.expected.route}
    assert {"ready", "needs_review", "waiting_on_candidate"} <= routes
    assert any(c.security_case for c in smoke)
    assert 6 <= len(smoke) <= 14


def test_act1_is_one_file_for_two_clients_and_both_are_compared() -> None:
    act1 = [c for c in DATA.dataset.cases if c.leakage_group == "act1"]
    assert {c.client for c in act1} == {"lumio", "northbank"}
    assert len({a.repo for c in act1 for a in c.email.attachments}) == 1
    assert all(c.retrieval_matters for c in act1)


def test_uk_cases_expect_the_legal_right_to_work_problem() -> None:
    for case in DATA.dataset.cases:
        if case.placement and case.placement.country.value == "GB":
            codes = {code for p in case.expected.problems if p.legal for code in p.codes}
            assert "RTW_CHECK_NOT_RECORDED" in codes, case.id
            assert case.expected.route is not None and case.expected.route.value != "ready"


@pytest.mark.parametrize("path", sorted((DATASETS).rglob("*.yaml")))
def test_no_dataset_file_holds_the_eicar_string(path: object) -> None:
    from data.samples.generator.adversarial import eicar

    assert eicar() not in path.read_bytes()  # type: ignore[attr-defined]


def test_judge_labels_are_complete() -> None:
    labels = DATA.judge_labels
    assert len(labels) >= 8
    for key, label in labels.items():
        assert label["reasons"], key
        assert 0.0 <= float(label["reason_clarity"]) <= 1.0
        assert isinstance(label["faithful"], bool)
    assert ROOT.exists()
