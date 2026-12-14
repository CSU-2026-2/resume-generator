"""Resume rendering: standalone HTML and Markdown documents from the profile."""
from __future__ import annotations

import html
import re
from urllib.parse import urlsplit

from app.avatar import initials
from app.events import FORMATS, TEMPLATES, ProfileData


class UnsupportedRenderError(ValueError):
    """The event asks for a template or format this service cannot render."""


THEMES = {
    "modern": {"font": "'Segoe UI', Arial, sans-serif", "accent": "#2563eb", "sidebar": True},
    "classic": {"font": "Georgia, 'Times New Roman', serif", "accent": "#1f2937", "sidebar": False},
    "minimal": {"font": "system-ui, sans-serif", "accent": "#000000", "sidebar": False},
}

SECTION_TITLES = {
    "summary": "О себе",
    "experience": "Опыт работы",
    "education": "Образование",
    "skills": "Навыки",
    "links": "Ссылки",
    "contacts": "Контакты",
}

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE = re.compile(r"^\+?[0-9 ()-]{3,}$")
_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>#])")


def render_resume(profile: ProfileData, *, template: str, fmt: str, avatar_uri: str) -> str:
    if template not in TEMPLATES:
        raise UnsupportedRenderError(f"unsupported template {template!r}")
    if fmt not in FORMATS:
        raise UnsupportedRenderError(f"unsupported format {fmt!r}")
    if fmt == "markdown":
        return _markdown(profile, template=template, avatar_uri=avatar_uri)
    return _html(profile, template=template, avatar_uri=avatar_uri)


def _contacts(profile: ProfileData) -> list[tuple[str, str | None]]:
    """(text, href) pairs; href only for addresses a document may link to."""
    contacts: list[tuple[str, str | None]] = []
    if profile.email:
        contacts.append((profile.email, f"mailto:{profile.email}" if _EMAIL.match(profile.email) else None))
    if profile.phone:
        contacts.append((profile.phone, f"tel:{profile.phone}" if _PHONE.match(profile.phone) else None))
    if profile.location:
        contacts.append((profile.location, None))
    return contacts


def _http_url(url: str) -> str | None:
    candidate = url.strip()
    parts = urlsplit(candidate)
    if parts.scheme in ("http", "https") and parts.netloc:
        return candidate
    return None


def _joined(*parts: str) -> str:
    return " — ".join(part for part in parts if part)


def _html(profile: ProfileData, *, template: str, avatar_uri: str) -> str:
    theme = THEMES[template]
    name = html.escape(profile.full_name)
    avatar = f'<img class="avatar" src="{avatar_uri}" alt="">'
    heading = f'<div><h1>{name}</h1><p class="title">{html.escape(profile.title)}</p></div>'

    sections: list[str] = []
    side: list[str] = []
    if profile.summary:
        sections.append(_section("summary", f"<p>{html.escape(profile.summary)}</p>"))
    if profile.experience:
        sections.append(
            _section(
                "experience",
                "".join(
                    f'<article class="item"><h3>{html.escape(item.role or item.company)}</h3>'
                    f'<p class="meta">{html.escape(_joined(item.company, item.period))}</p>'
                    f"<p>{html.escape(item.description)}</p></article>"
                    for item in profile.experience
                ),
            )
        )
    if profile.education:
        sections.append(
            _section(
                "education",
                "".join(
                    f'<article class="item"><h3>{html.escape(item.institution)}</h3>'
                    f'<p class="meta">{html.escape(_joined(item.degree, item.period))}</p></article>'
                    for item in profile.education
                ),
            )
        )
    if _contacts(profile):
        side.append(
            _section(
                "contacts",
                '<ul class="contacts">'
                + "".join(
                    f'<li>{_linked(text, href)}</li>' for text, href in _contacts(profile)
                )
                + "</ul>",
            )
        )
    if profile.skills:
        side.append(
            _section("skills", '<ul class="skills">' + "".join(f"<li>{html.escape(skill)}</li>" for skill in profile.skills) + "</ul>")
        )
    links = [(item.label, _http_url(item.url)) for item in profile.links if _http_url(item.url)]
    if links:
        side.append(_section("links", '<ul class="links">' + "".join(f"<li>{_linked(label, url)}</li>" for label, url in links) + "</ul>"))

    header = f'<header class="header">{avatar}{heading}</header>'
    if theme["sidebar"]:
        body = f"<aside>{avatar}{''.join(side)}</aside><main><header class=\"header\">{heading}</header>{''.join(sections)}</main>"
    else:
        body = header + "".join(sections) + "".join(side)

    return (
        "<!doctype html>\n"
        '<html lang="ru">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        f"<title>{name} — резюме</title>\n"
        f"<style>{_css(template)}</style>\n"
        "</head>\n"
        "<body>\n"
        f'<article class="sheet {template}">\n'
        f"{body}\n"
        "</article>\n"
        "</body>\n"
        "</html>\n"
    )


def _section(key: str, inner: str) -> str:
    return f'<section class="{key}"><h2>{SECTION_TITLES[key]}</h2>{inner}</section>'


def _linked(text: str, href: str | None) -> str:
    label = html.escape(text)
    return f'<a href="{html.escape(href, quote=True)}">{label}</a>' if href else label


def _css(template: str) -> str:
    theme = THEMES[template]
    columns = "grid-template-columns:260px 1fr;" if theme["sidebar"] else ""
    return (
        "body{margin:0;background:#f3f4f6;color:#111827;font-family:" + theme["font"] + "}"
        ".sheet{box-sizing:border-box;max-width:820px;margin:24px auto;padding:40px;background:#fff;display:grid;gap:28px;"
        + columns + "}"
        "h1{margin:0 0 4px;font-size:28px}"
        f"h2{{margin:0 0 10px;font-size:13px;letter-spacing:.08em;text-transform:uppercase;color:{theme['accent']};"
        f"border-bottom:2px solid {theme['accent']};padding-bottom:4px}}"
        "h3{margin:0;font-size:16px}"
        "p{margin:0 0 8px;line-height:1.5}"
        ".header{display:flex;align-items:center;gap:18px;margin-bottom:4px}"
        ".title{margin:0;font-size:16px;color:#4b5563}"
        ".avatar{width:96px;height:96px;border-radius:50%;flex:none}"
        ".modern .avatar{width:160px;height:160px}"
        ".item{margin:0 0 14px}"
        ".meta{margin:0 0 4px;font-size:13px;color:#6b7280}"
        "ul{margin:0;padding:0;list-style:none}"
        ".skills li{display:inline-block;margin:0 6px 6px 0;padding:3px 10px;border:1px solid #d1d5db;border-radius:12px;font-size:13px}"
        ".contacts li,.links li{margin:0 0 6px;line-height:1.4;word-break:break-word}"
        "a{color:inherit}"
        "@media print{body{background:#fff}.sheet{margin:0;max-width:none}}"
    )


def _md(text: str) -> str:
    return _MD_SPECIAL.sub(r"\\\1", text).replace("\r", " ").replace("\n", " ")


def _markdown(profile: ProfileData, *, template: str, avatar_uri: str) -> str:
    lines = [f"# {_md(profile.full_name)}", ""]
    if profile.title:
        lines += [f"**{_md(profile.title)}**", ""]
    lines += [f"![{_md(initials(profile.full_name))}]({avatar_uri})", ""]
    contacts = [text for text, _ in _contacts(profile)]
    if contacts:
        lines += [" · ".join(_md(text) for text in contacts), ""]
    if template != "minimal":
        lines += ["---", ""]

    if profile.summary:
        lines += [f"## {SECTION_TITLES['summary']}", "", _md(profile.summary), ""]
    if profile.experience:
        lines += [f"## {SECTION_TITLES['experience']}", ""]
        for item in profile.experience:
            lines += [f"### {_md(_joined(item.role, item.company))}", ""]
            if item.period:
                lines += [f"*{_md(item.period)}*", ""]
            if item.description:
                lines += [_md(item.description), ""]
    if profile.education:
        lines += [f"## {SECTION_TITLES['education']}", ""]
        for item in profile.education:
            detail = _md(_joined(item.degree, item.period))
            lines += [f"- {_md(item.institution)}" + (f" ({detail})" if detail else "")]
        lines += [""]
    if profile.skills:
        lines += [f"## {SECTION_TITLES['skills']}", ""]
        if template == "modern":
            lines += [f"- {_md(skill)}" for skill in profile.skills]
        else:
            lines += [", ".join(_md(skill) for skill in profile.skills)]
        lines += [""]
    links = [(item.label, _http_url(item.url)) for item in profile.links if _http_url(item.url)]
    if links:
        lines += [f"## {SECTION_TITLES['links']}", ""]
        lines += [f"- [{_md(label or url)}]({url})" for label, url in links]
        lines += [""]
    return "\n".join(lines).rstrip() + "\n"
