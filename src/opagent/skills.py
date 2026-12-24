"""Skills: know-how as files that load in stages (Agent Skills 2025).

Stage 1: an agent's context gets only the name and description of each skill in its record.
Stage 2: when a step uses a skill, its body (and its template, if it has one) is loaded.
A template's version is part of its id (first-message@1); the owner approves a version, and an owner's
edit becomes the next version, approved by that edit.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "skills"


def _front(text: str) -> tuple[dict, str]:
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, m.group(2)


class Skills:
    def __init__(self, root: Path = ROOT):
        self.root = root
        self.index = {}
        for p in sorted(root.glob("*/SKILL.md")):
            meta, body = _front(p.read_text(encoding="utf-8"))
            self.index[meta.get("name", p.parent.name)] = {"description": meta.get("description", ""),
                                                           "path": p, "template": meta.get("template")}
        self.templates: dict[str, dict] = {}
        for p in sorted(root.glob("*/template.md")):
            meta, body = _front(p.read_text(encoding="utf-8"))
            tid = meta.get("id", p.parent.name)
            self.templates[tid] = {"id": tid, "version": int(meta.get("version", 1)), "text": body.strip("\n")}

    def stage1(self, names: list[str]) -> str:
        return "\n".join(f"- {n}: {self.index[n]['description']}" for n in names if n in self.index)

    def body(self, name: str) -> str:
        meta, body = _front(self.index[name]["path"].read_text(encoding="utf-8"))
        return body.strip()

    def template(self, tid: str, overrides: dict | None = None) -> dict:
        """The template in force: the owner's latest edit (stored as a new version) wins over the file."""
        if overrides and tid in overrides:
            return overrides[tid]
        return self.templates[tid]


def fill(template_text: str, values: dict) -> str:
    out = template_text
    for k, v in values.items():
        out = out.replace("{" + k + "}", str(v) if v is not None else "")
    out = re.sub(r"\{[a-z_]+\}", "", out)
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()
