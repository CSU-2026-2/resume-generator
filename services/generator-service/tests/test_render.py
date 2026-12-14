"""Tests for HTML and Markdown rendering."""
from __future__ import annotations

import pytest

from app.events import FORMATS, TEMPLATES, ProfileData
from app.render import UnsupportedRenderError, render_resume

AVATAR = "data:image/png;base64,AAAA"


def profile(**overrides) -> ProfileData:
    data = {
        "full_name": "Иван Петров",
        "title": "Backend Engineer",
        "email": "ivan@example.com",
        "phone": "+7 900 123-45-67",
        "location": "Челябинск",
        "summary": "Опыт разработки <script>alert(1)</script> & CI/CD",
        "experience": [
            {"company": "Acme Corp", "role": "Python Developer", "period": "2024 — н.в.", "description": "FastAPI, Kafka"}
        ],
        "education": [{"institution": "ЧелГУ", "degree": "Магистратура", "period": "2025 — 2027"}],
        "skills": ["Python", "Kubernetes"],
        "links": [{"label": "GitHub", "url": "https://github.com/example"}, {"label": "Bad", "url": "javascript:alert(1)"}],
    }
    data.update(overrides)
    return ProfileData.model_validate(data)


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("template", TEMPLATES)
def test_every_template_and_format_renders_the_profile(template, fmt):
    document = render_resume(profile(), template=template, fmt=fmt, avatar_uri=AVATAR)

    for text in ("Иван Петров", "Backend Engineer", "ivan@example.com", "Acme Corp", "ЧелГУ", "Kubernetes", AVATAR):
        assert text in document


@pytest.mark.parametrize("template", TEMPLATES)
def test_html_escapes_profile_text_and_drops_unsafe_links(template):
    document = render_resume(profile(), template=template, fmt="html", avatar_uri=AVATAR)

    assert document.startswith("<!doctype html>")
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; CI/CD" in document
    assert "<script>" not in document
    assert '<a href="https://github.com/example">GitHub</a>' in document
    assert "javascript:" not in document
    assert 'href="mailto:ivan@example.com"' in document


def test_markdown_has_no_raw_html_or_unsafe_links():
    document = render_resume(profile(), template="modern", fmt="markdown", avatar_uri=AVATAR)

    assert document.startswith("# Иван Петров\n")
    assert "<script>" not in document
    assert r"\<script\>alert(1)\</script\> & CI/CD" in document
    assert "[GitHub](https://github.com/example)" in document
    assert "javascript:" not in document


def test_templates_produce_different_documents():
    documents = {
        template: render_resume(profile(), template=template, fmt="html", avatar_uri=AVATAR) for template in TEMPLATES
    }

    assert len(set(documents.values())) == len(TEMPLATES)
    assert "<aside>" in documents["modern"]
    assert "<aside>" not in documents["classic"]


def test_empty_sections_are_left_out():
    bare = profile(summary="", experience=[], education=[], skills=[], links=[])

    document = render_resume(bare, template="classic", fmt="html", avatar_uri=AVATAR)

    for title in ("О себе", "Опыт работы", "Образование", "Навыки", "Ссылки"):
        assert title not in document


@pytest.mark.parametrize(("template", "fmt"), [("unknown", "html"), ("modern", "pdf")])
def test_unsupported_template_or_format(template, fmt):
    with pytest.raises(UnsupportedRenderError):
        render_resume(profile(), template=template, fmt=fmt, avatar_uri=AVATAR)
