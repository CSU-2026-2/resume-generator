"""Validation tests for profile-service request and response models."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas import ExperienceItem, GenerateRequest, Profile, ProfileForm


def sample_form(**overrides) -> dict:
    """Return the contract example of a profile with optional overrides."""
    data = {
        "full_name": "Иван Петров",
        "title": "Backend Engineer (Python / Kubernetes)",
        "email": "ivan@example.com",
        "phone": "+7 900 123-45-67",
        "location": "Челябинск",
        "summary": "Опыт разработки распределённых сервисов, CI/CD и Kubernetes.",
        "experience": [
            {
                "company": "Acme Corp",
                "role": "Python Developer",
                "period": "2024 — настоящее время",
                "description": "Разработка микросервисов на FastAPI, Kafka и PostgreSQL.",
            }
        ],
        "education": [
            {"institution": "ЧелГУ", "degree": "Магистратура, Прикладная информатика", "period": "2025 — 2027"}
        ],
        "skills": ["Python", "FastAPI", "PostgreSQL", "Kafka", "Kubernetes", "Helm"],
        "links": [{"label": "GitHub", "url": "https://github.com/example"}],
    }
    data.update(overrides)
    return data


def test_contract_example_round_trips():
    payload = sample_form()

    form = ProfileForm.model_validate(payload)

    assert form.model_dump(mode="json") == payload


def test_minimal_form_defaults_optional_fields_to_empty():
    form = ProfileForm.model_validate(
        {"full_name": "Иван Петров", "title": "Backend Engineer", "email": "ivan@example.com"}
    )

    assert (form.phone, form.location, form.summary) == ("", "", "")
    assert (form.experience, form.education, form.skills, form.links) == ([], [], [], [])


@pytest.mark.parametrize(
    "overrides",
    [
        {"full_name": "   "},
        {"full_name": "x" * 121},
        {"title": ""},
        {"title": "x" * 201},
        {"email": "not-an-email"},
    ],
)
def test_required_fields_are_validated(overrides):
    with pytest.raises(ValidationError):
        ProfileForm.model_validate(sample_form(**overrides))


def test_missing_required_fields_are_rejected():
    with pytest.raises(ValidationError):
        ProfileForm.model_validate({"title": "Backend Engineer", "email": "ivan@example.com"})


def test_text_fields_are_stripped():
    form = ProfileForm.model_validate(sample_form(full_name="  Иван Петров  ", location="  Челябинск "))

    assert form.full_name == "Иван Петров"
    assert form.location == "Челябинск"


def test_partial_nested_entry_is_accepted():
    form = ProfileForm.model_validate(
        sample_form(
            experience=[{"company": "Acme Corp", "role": "Intern"}],
            education=[{"institution": "ЧелГУ"}],
            links=[{"url": "https://example.com"}],
        )
    )

    assert form.experience == [ExperienceItem(company="Acme Corp", role="Intern")]
    assert form.education[0].institution == "ЧелГУ"
    assert form.links[0].label == ""


@pytest.mark.parametrize("field", ["experience", "education"])
def test_blank_nested_entries_are_rejected(field):
    with pytest.raises(ValidationError):
        ProfileForm.model_validate(sample_form(**{field: [{}]}))


@pytest.mark.parametrize("url", ["javascript:alert(1)", "ftp://example.com/x", "github.com/example", ""])
def test_link_url_requires_http_scheme(url):
    with pytest.raises(ValidationError):
        ProfileForm.model_validate(sample_form(links=[{"label": "GitHub", "url": url}]))


def test_link_entry_without_url_is_rejected():
    with pytest.raises(ValidationError):
        ProfileForm.model_validate(sample_form(links=[{"label": "GitHub"}]))


@pytest.mark.parametrize("skills", [["Python", "   "], ["x" * 51], ["Python"] * 61])
def test_invalid_skill_lists_are_rejected(skills):
    with pytest.raises(ValidationError):
        ProfileForm.model_validate(sample_form(skills=skills))


def test_list_size_limits():
    with pytest.raises(ValidationError):
        ProfileForm.model_validate(sample_form(experience=[{"company": "Acme Corp"}] * 31))
    with pytest.raises(ValidationError):
        ProfileForm.model_validate(sample_form(education=[{"institution": "ЧелГУ"}] * 21))
    with pytest.raises(ValidationError):
        ProfileForm.model_validate(sample_form(links=[{"url": "https://example.com"}] * 21))


def test_profile_adds_owner_and_timestamp():
    form = ProfileForm.model_validate(sample_form())

    profile = Profile(
        user_id="550e8400-e29b-41d4-a716-446655440000",
        updated_at="2026-12-13T07:10:00Z",
        **form.model_dump(mode="json"),
    )

    assert profile.user_id == "550e8400-e29b-41d4-a716-446655440000"
    assert profile.updated_at.year == 2026
    assert profile.updated_at.tzinfo is not None
    assert profile.skills == form.skills


def test_generate_request_defaults_and_values():
    request = GenerateRequest()

    assert (request.template, request.format) == ("modern", "html")
    assert GenerateRequest(template="minimal", format="markdown").format == "markdown"
    with pytest.raises(ValidationError):
        GenerateRequest(template="fancy")
    with pytest.raises(ValidationError):
        GenerateRequest(format="pdf")
