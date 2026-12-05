"""Defense / military veto names from deny-companies.json and 04-job-evaluation.md."""
import json
import re

from autopilot.ledger import norm_company as norm


class DenyList:
    def __init__(self, names: set):
        self.names = {n for n in (norm(x) for x in names) if n}

    @classmethod
    def load(cls, settings) -> "DenyList":
        names = set()
        data = json.loads(settings.deny_simplify.read_text(encoding="utf-8"))
        for c in data.get("companies", []):
            names.add(c["name"])
            names.update(c.get("aliases", []))
        text = settings.eval_framework.read_text(encoding="utf-8")
        for m in re.finditer(r"defense contractor[^|]*?e\.g\.\s*(.+?)(?:,\s*and similar|\|)", text):
            for part in m.group(1).split(","):
                part = part.strip()
                inner = re.findall(r"\(([^)]+)\)", part)
                names.update(inner)
                names.add(re.sub(r"\([^)]*\)", "", part).strip())
        return cls(names)

    def is_denied(self, company: str) -> bool:
        n = norm(company)
        return any(n == d or n.startswith(d + " ") for d in self.names)
