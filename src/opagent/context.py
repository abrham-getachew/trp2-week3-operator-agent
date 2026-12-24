"""Context architecture in code: each agent's context is built from its recipe, source by source, with a
size budget per source. What was built is returned with a manifest (source, form, tokens, budget, cut?)
that goes into the trace, so the traces show exactly what entered every agent's context.
"""
from __future__ import annotations


def tokens(text: str) -> int:
    """A stable estimate (4 characters per token). The same function measures every budget."""
    return max(0, (len(text or "") + 3) // 4)


class ContextBuilder:
    def __init__(self, agent: dict):
        self.agent = agent
        self.recipe = {s["source"]: s for s in agent.get("context", {}).get("sources", [])}
        self.budget = agent.get("context", {}).get("budget_tokens", 1500)
        self.parts: list[tuple[str, str]] = []
        self.manifest: list[dict] = []

    def add(self, source_key: str, text: str, label: str | None = None) -> "ContextBuilder":
        """source_key: the start of a recipe source name (e.g. 'the new reply'). Unknown sources are refused:
        an agent never sees a source its record does not list."""
        src = next((k for k in self.recipe if k.startswith(source_key)), None)
        if src is None:
            raise KeyError(f"agent {self.agent['id']}: source '{source_key}' is not in its context recipe")
        spec = self.recipe[src]
        cap = int(spec.get("max_tokens", 300))
        t = text or ""
        cut = False
        if tokens(t) > cap:
            t = t[: cap * 4 - 20] + " …[cut to budget]"
            cut = True
        self.parts.append((label or src, t))
        self.manifest.append({"source": src, "form": spec.get("form"), "tokens": tokens(t), "max_tokens": cap,
                              "cut": cut})
        return self

    def total(self) -> int:
        return sum(m["tokens"] for m in self.manifest)

    def render(self) -> str:
        return "\n\n".join(f"## {label}\n{text}" for label, text in self.parts)

    def summary(self, instructions_tokens: int = 0) -> dict:
        return {"sources": self.manifest, "total_tokens": self.total(), "budget_tokens": self.budget,
                "within_budget": self.total() <= self.budget, "instructions_tokens": instructions_tokens,
                "kept_out": self.agent.get("context", {}).get("kept_out", [])}
