"""Lectura de robots.txt según el RFC 9309, con comodines.

`urllib.robotparser` no entiende `*` ni `$` dentro de las rutas («Disallow: /*?», «*Bao_bob/*»), así que
dejaba pasar direcciones que la web prohíbe. Aquí:
- se usa el grupo cuyo User-agent coincide con nuestro nombre de producto («renthome»); si no hay, el de «*»;
- dentro del grupo manda la regla más larga que encaje con la ruta; si empatan, gana Allow;
- `*` vale cualquier secuencia y un `$` final ancla al final de la ruta.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit


@dataclass(frozen=True)
class Rule:
    allow: bool
    path: str
    pattern: re.Pattern[str]


def _compile(path: str) -> re.Pattern[str]:
    anchored = path.endswith("$")
    body = path[:-1] if anchored else path
    regex = ".*".join(re.escape(unquote(part)) for part in body.split("*"))
    return re.compile(regex + ("$" if anchored else ""))


@dataclass
class RobotsRules:
    groups: dict[str, list[Rule]] = field(default_factory=dict)

    @classmethod
    def parse(cls, text: str) -> RobotsRules:
        groups: dict[str, list[Rule]] = {}
        agents: list[str] = []
        in_rules = False          # tras una regla, un User-agent nuevo abre otro grupo
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (part.strip() for part in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if in_rules:
                    agents, in_rules = [], False
                agents.append(value.lower())
                for agent in agents:
                    groups.setdefault(agent, [])
            elif key in ("allow", "disallow") and agents:
                in_rules = True
                if value:             # «Disallow:» vacío no prohíbe nada
                    rule = Rule(allow=key == "allow", path=value, pattern=_compile(value))
                    for agent in agents:
                        groups[agent].append(rule)
        return cls(groups)

    def _rules_for(self, user_agent: str) -> list[Rule]:
        product = user_agent.split("/", 1)[0].strip().lower()
        for agent, rules in self.groups.items():
            if agent != "*" and agent and agent in product:
                return rules
        return self.groups.get("*", [])

    def can_fetch(self, user_agent: str, url: str) -> bool:
        parts = urlsplit(url)
        path = unquote(parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        best: Rule | None = None
        for rule in self._rules_for(user_agent):
            if rule.pattern.match(path) and (best is None or len(rule.path) > len(best.path)
                                             or (len(rule.path) == len(best.path) and rule.allow)):
                best = rule
        return best is None or best.allow
