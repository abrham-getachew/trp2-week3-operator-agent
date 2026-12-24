"""Registries: owner, products and agents are DATA, checked against their schemas.

An entry that fails its schema is never read by an agent (it is reported and skipped).
Agents inherit from a base record and change only what differs (deep merge, lists replaced).
Every entry keeps its version; changing a price or a rule is a new version of the entry, and the
old version stays readable so each message can record which version it used.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parents[2]
REG = ROOT / "registries"


class RegistryError(ValueError):
    pass


def _schema(name: str) -> dict:
    return json.loads((REG / "schemas" / f"{name}.schema.json").read_text(encoding="utf-8"))


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


@dataclass
class Registry:
    owner: dict
    products: dict[str, dict]
    agents: dict[str, dict]
    rejected: list[str] = field(default_factory=list)
    history: dict[str, list[dict]] = field(default_factory=dict)   # "product:<id>" -> every version seen
    raw_agents: dict[str, dict] = field(default_factory=dict)

    def shared_instructions(self, agent_id: str) -> str:
        """The instructions of every ancestor (the base's hard rules first), then the agent's own."""
        chain, a = [], self.raw_agents.get(agent_id)
        while a:
            chain.append(a.get("instructions", ""))
            a = self.raw_agents.get(a.get("inherits")) if a.get("inherits") else None
        return "\n".join(reversed([c for c in chain if c]))

    # ---- loading -------------------------------------------------------
    @classmethod
    def load(cls, root: Path = REG) -> "Registry":
        rejected: list[str] = []
        owner = None
        for p in sorted((root / "owner").glob("*.yaml")):
            doc = yaml.safe_load(p.read_text(encoding="utf-8"))
            err = _validate(doc, "owner")
            if err:
                rejected.append(f"{p.name}: {err}")
                continue
            owner = doc
        if owner is None:
            raise RegistryError("no valid owner entry: " + "; ".join(rejected))
        products = {}
        for p in sorted((root / "products").glob("*.yaml")):
            doc = yaml.safe_load(p.read_text(encoding="utf-8"))
            err = _validate(doc, "product")
            if err:
                rejected.append(f"{p.name}: {err}")
                continue
            if doc["status"] in ("live", "paused"):
                products[doc["id"]] = doc
        raw = []
        for p in sorted((root / "agents").glob("*.yaml")):
            items = yaml.safe_load(p.read_text(encoding="utf-8"))
            raw.extend(items if isinstance(items, list) else [items])
        agents = {}
        by_id = {a["id"]: a for a in raw}
        for a in raw:
            err = _validate(a, "agent")
            if err:
                rejected.append(f"agent {a.get('id')}: {err}")
                continue
            merged = a
            parent = a.get("inherits")
            seen = {a["id"]}
            while parent:
                if parent in seen or parent not in by_id:
                    raise RegistryError(f"agent {a['id']}: bad inherits chain at {parent}")
                seen.add(parent)
                merged = _merge(by_id[parent], merged)
                parent = by_id[parent].get("inherits")
            if not a.get("abstract"):        # "abstract" is never inherited
                merged = {k: v for k, v in merged.items() if k != "abstract"}
                agents[merged["id"]] = merged
        reg = cls(owner=owner, products=products, agents=agents, rejected=rejected)
        reg.raw_agents = by_id
        for pid, prod in products.items():
            reg.history[f"product:{pid}"] = [copy.deepcopy(prod)]
        reg.history["owner"] = [copy.deepcopy(owner)]
        return reg

    # ---- reads ---------------------------------------------------------
    def product(self, pid: str) -> dict:
        return self.products[pid]

    def claims(self, pid: str) -> dict[str, dict]:
        return {c["id"]: c for c in self.products[pid]["evidence"]}

    def rule(self, rid: str) -> dict | None:
        return next((r for r in self.owner["rules"] if r["id"] == rid and not r.get("replaced_by")), None)

    def versions(self) -> dict[str, int]:
        """The versions every message records: owner and each product."""
        out = {"owner": self.owner["version"]}
        out.update({f"product:{k}": v["version"] for k, v in self.products.items()})
        return out

    # ---- changes (the owner's change is a new version, checked against the schema) ----
    def apply_product_change(self, pid: str, changes: dict, by: str, why: str, when: str) -> dict:
        new = _merge(self.products[pid], changes)
        new["version"] = self.products[pid]["version"] + 1
        new["lineage"] = list(self.products[pid]["lineage"]) + [
            {"version": new["version"], "when": when, "by": by, "why": why}]
        err = _validate(new, "product")
        if err:
            raise RegistryError(f"change to {pid} refused: {err}")
        self.products[pid] = new
        self.history.setdefault(f"product:{pid}", []).append(copy.deepcopy(new))
        return new

    def add_owner_rule(self, rule: dict, by: str, why: str, when: str) -> dict:
        new = copy.deepcopy(self.owner)
        new["rules"].append(rule)
        new["version"] += 1
        new["lineage"].append({"version": new["version"], "when": when, "by": by, "why": why})
        err = _validate(new, "owner")
        if err:
            raise RegistryError(f"rule refused: {err}")
        self.owner = new
        self.history.setdefault("owner", []).append(copy.deepcopy(new))
        return new


    def add_product(self, doc: dict, by: str, why: str, when: str) -> dict:
        """A new product is a new entry: checked against the schema, then sold by the same agents."""
        doc = copy.deepcopy(doc)
        doc.setdefault("lineage", [{"version": doc.get("version", 1), "when": when, "by": by, "why": why}])
        err = _validate(doc, "product")
        if err:
            raise RegistryError(f"product {doc.get('id')} refused: {err}")
        self.products[doc["id"]] = doc
        self.history.setdefault(f"product:{doc['id']}", []).append(copy.deepcopy(doc))
        return doc

    def replace_owner_rule(self, rid: str, new_text: str, by: str, why: str, when: str,
                           check: dict | None = None) -> dict:
        """The old rule stays, marked replaced_by the new one (history is kept, the new one is used)."""
        new = copy.deepcopy(self.owner)
        old = next(r for r in new["rules"] if r["id"] == rid and not r.get("replaced_by"))
        nid = f"R{max(int(r['id'][1:]) for r in new['rules']) + 1}"
        rule = {k: v for k, v in old.items() if k not in ("replaced_by",)}
        rule.update({"id": nid, "text": new_text, "since": when, "source": by})
        if check is not None:
            rule["check"] = check
        old["replaced_by"] = nid
        new["rules"].append(rule)
        new["version"] += 1
        new["lineage"].append({"version": new["version"], "when": when, "by": by, "why": why})
        err = _validate(new, "owner")
        if err:
            raise RegistryError(f"rule change refused: {err}")
        self.owner = new
        self.history.setdefault("owner", []).append(copy.deepcopy(new))
        return rule

    def live_rules(self) -> list[dict]:
        return [r for r in self.owner["rules"] if not r.get("replaced_by")]

    def checks(self, kind: str) -> list[dict]:
        return [r for r in self.live_rules() if (r.get("check") or {}).get("kind") == kind]

    def snapshot(self) -> dict:
        return {"owner": copy.deepcopy(self.owner), "products": copy.deepcopy(self.products),
                "history": copy.deepcopy(self.history)}

    def restore(self, snap: dict) -> None:
        """Resume after a restart with the versions in force when the run stopped (and their history)."""
        self.owner = snap["owner"]
        self.products = snap["products"]
        if snap.get("history"):
            self.history = snap["history"]


def _validate(doc, schema: str) -> str | None:
    try:
        jsonschema.validate(doc, _schema(schema))
        return None
    except jsonschema.ValidationError as e:
        return f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message[:200]}"
