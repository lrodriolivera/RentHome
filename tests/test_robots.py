"""robots.txt con comodines (RFC 9309): lo que urllib.robotparser dejaba pasar."""
from __future__ import annotations

from renthome.web.robots import RobotsRules

AGENT = "RentHome/2.0 (buscador privado de vivienda; revision semanal de convocatorias publicas)"


def test_wildcards_and_query_strings_are_respected():
    rules = RobotsRules.parse("User-agent: *\nDisallow: /*?\nDisallow: *lehendakaritza/Bao_bob/*\n")
    assert not rules.can_fetch(AGENT, "https://www.araba.eus/botha/inicio?lang=es")
    assert rules.can_fetch(AGENT, "https://www.araba.eus/botha/Boletines/2026/145/2026_145_S_C.pdf")
    assert not rules.can_fetch(AGENT, "https://www.bizkaia.eus/lehendakaritza/Bao_bob/2026/05/14/I-946.pdf")


def test_longest_rule_wins_and_allow_wins_ties():
    rules = RobotsRules.parse("User-agent: *\nDisallow: /bop/\nAllow: /bop/sumario\nDisallow: /x\nAllow: /x\n")
    assert not rules.can_fetch(AGENT, "https://b.test/bop/anuncio/1")
    assert rules.can_fetch(AGENT, "https://b.test/bop/sumario/2026")
    assert rules.can_fetch(AGENT, "https://b.test/x")


def test_dollar_anchors_the_end():
    rules = RobotsRules.parse("User-agent: *\nDisallow: /*.pdf$\n")
    assert not rules.can_fetch(AGENT, "https://b.test/a/b.pdf")
    assert rules.can_fetch(AGENT, "https://b.test/a/b.pdf?descarga=1")


def test_our_own_group_beats_the_general_one_and_ai_bot_groups_do_not_apply():
    text = ("User-agent: ClaudeBot\nUser-agent: GPTBot\nDisallow: /\n\n"
            "User-agent: renthome\nDisallow: /privado/\n\nUser-agent: *\nDisallow: /todo/\n")
    rules = RobotsRules.parse(text)
    assert rules.can_fetch(AGENT, "https://b.test/todo/1")          # nuestro grupo, no el general
    assert not rules.can_fetch(AGENT, "https://b.test/privado/1")
    assert not rules.can_fetch("ClaudeBot/1.0", "https://b.test/cualquiera")


def test_one_group_for_several_agents_and_empty_disallow():
    shared = RobotsRules.parse("User-agent: *\nUser-agent: AdsBot-Google\nDisallow: /\n")
    assert not shared.can_fetch(AGENT, "https://s2.test/servicios/bope_web/")
    open_site = RobotsRules.parse("User-Agent: *\nDisallow:\n")
    assert open_site.can_fetch(AGENT, "https://b.test/anything")
