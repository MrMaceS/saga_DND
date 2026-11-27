"""Шаг 2: хп, атака, оружие, враги и боссы, способности героев на языке новой системы (разделы 7 и 7а)."""
import json
from pathlib import Path

import pytest

from app.engine import abilities, content
from engine import rules

DATA = Path(__file__).resolve().parent.parent / "data"
HEROES = content.heroes_catalog()
WEAPONS = {"ragnar": ("меч", 16), "astrid": ("топор", 20), "eirik": ("молот", 18), "sigrid": ("кинжал", 14),
           "torvald": ("абордажный крюк", 15), "bjorn": ("лук", 16), "halldora": ("копьё", 15),
           "gunnhild": ("руническая палка", 10), "leif": ("нож", 10), "vald": (None, 8), "helga": (None, 8)}


@pytest.mark.parametrize("hero_id,expected", WEAPONS.items())
def test_hero_has_100_hp_and_weapon_attack_from_the_specification(hero_id, expected):
    h = HEROES[hero_id]
    weapon, attack = expected
    assert h["hp"] == 100 and (h["weapon"], h["attack"]) == (weapon, attack)
    if weapon:
        assert weapon in h["start_items"]                       # оружие лежит в рюкзаке и помечено числом атаки


def test_leif_gets_a_knife_in_start_items():
    assert "нож" in HEROES["leif"]["start_items"] and {"отмычки", "тёмный плащ"} <= set(HEROES["leif"]["start_items"])


def test_halldora_shield_gives_defence_advantage_marker():
    assert HEROES["halldora"]["defense_advantage_item"] == "щит" and "щит" in HEROES["halldora"]["start_items"]


def test_attack_without_the_weapon_is_eight():
    assert rules.hero_attack("топор", 20, ["топор", "факел"]) == 20
    assert rules.hero_attack("топор", 20, ["факел"]) == 8                  # оружие потеряно или отдано
    assert rules.hero_attack(None, 8, []) == 8
    assert rules.hero_attack("Меч", 16, ["меч"]) == 16                      # регистр не важен


def test_heavy_armor_marker_for_server_items_and_keyword_fallback_for_old_ones():
    assert rules.armor_kind({"name": "плащ", "armor": "heavy"}) == "heavy"
    assert rules.armor_kind({"name": "кольчуга", "armor": "light"}) == "light"      # поле сервера главнее слов
    assert rules.armor_kind("тяжёлая кольчуга") == "heavy" and rules.armor_kind("боевые латы") == "heavy"
    assert rules.armor_kind("тёмный плащ") is None and rules.armor_kind(None) is None


def test_hp_constants():
    assert (rules.HERO_HP, rules.BOSS_HP, rules.UNARMED_ATTACK) == (100, 250, 8)


# ----------------------------------------------------------------------------------------------- враги
ENEMIES = content.enemies_catalog()


def test_enemies_have_the_hp_of_the_specification():
    # волк 30 (почти безопасен), обычные враги 100 хп по первому пункту раздела 7 (таблица с 50 и 60 даёт бой в 2-3 раунда,
    # см. tests/test_balance_sim.py), боссы 250
    expected = {"wolf": 30, "fog_guard": 100, "torch_raider": 100, "assassin": 100, "tyodvar": 100,
                "white_alpha": 250, "cold_debtor": 250}
    assert {k: v["hp"] for k, v in ENEMIES.items()} == expected


def test_bosses_have_250_hp_and_the_attack_from_the_specification():
    assert (ENEMIES["white_alpha"]["attack"], ENEMIES["cold_debtor"]["attack"]) == (75, 80)
    assert all(e["boss"] == (e["hp"] == rules.BOSS_HP) for e in ENEMIES.values())
    assert all(e["attack_source"] == "spec" for e in ENEMIES.values() if e["boss"])
    assert all(e["attack_source"] == "tuned" for e in ENEMIES.values() if not e["boss"])
    assert all(e["attack"] > 0 for e in ENEMIES.values())


def test_scenario_enemies_reference_known_kinds_and_get_numbers_at_load():
    scen = content.get_scenario("ship_without_crew")
    assert {e["kind"] for e in scen["enemies"]} <= set(ENEMIES)
    assert next(n for n in scen["npcs"] if n.get("kind"))["kind"] == "tyodvar"


# --------------------------------------------------------------------------------------------- способности
KEYS = abilities.SLOTS


@pytest.mark.parametrize("hero_id", sorted(HEROES))
def test_every_ability_has_machine_description(hero_id):
    h = HEROES[hero_id]
    for key in KEYS:
        ab = h[key]
        assert ab["name"] and ab["text"] and ab["effect"] in abilities.EFFECTS
        assert ab["applies_to"] and set(ab["applies_to"]) <= set(abilities.CHECK_KINDS)
        assert isinstance(ab["cost_hp"], int) and ab["cost_hp"] >= 0
        assert ab.get("once_per") in (None, "scene")
        for e in ab.get("also", []):
            assert e in abilities.EFFECTS or e in ("outcome_up", "fail_hurts")


def test_old_numbers_and_rounds_are_gone_from_ability_texts():
    banned = ("+2", "+3", "+4", "−2", "раунд", "Судьб", "Мораль", "Железо", "Вера", "Еда ")
    for h in HEROES.values():
        for key in KEYS:
            assert not any(w in h[key]["text"] for w in banned), (h["id"], key, h[key]["text"])
        for g in h["growth"]:
            assert not any(w in g["text"] for w in ("+2", "+3", "+4", "Судьб", "раунд")), g["text"]


def test_costs_follow_the_translation_table():
    assert HEROES["astrid"]["action_ability"]["cost_hp"] == 10                   # лёгкое ранение
    assert HEROES["helga"]["minor_ability"]["cost_hp"] == 10                     # «Судьба» стала 10 хп
    assert HEROES["gunnhild"]["action_ability"]["cost_hp"] == 10 and HEROES["halldora"]["action_ability"]["cost_hp"] == 10
    assert HEROES["eirik"]["action_ability"]["cost_hp"] == 10                    # Железо стало 10 хп
    assert HEROES["astrid"]["action_ability"]["effect"] == "damage_x2"           # «двойной удар»
    assert HEROES["gunnhild"]["gift"]["effect"] == "heal" and 10 <= HEROES["gunnhild"]["gift"]["heal_hp"] <= 30


def test_minor_abilities_are_once_per_scene_and_do_not_take_the_action():
    for h in HEROES.values():
        assert h["minor_ability"].get("once_per") == "scene", h["id"]


def test_ability_effects_match_the_translation_rules():
    assert HEROES["ragnar"]["action_ability"]["effect"] == "grant_advantage_allies"
    assert "outcome_up" in HEROES["astrid"]["action_ability"]["also"]            # «+4»: ступень выше
    assert "outcome_up" in HEROES["torvald"]["action_ability"]["also"]
    assert HEROES["eirik"]["weakness"]["effect"] == "disadvantage" and set(HEROES["eirik"]["weakness"]["applies_to"]) == {"pursuit", "stealth"}
    assert HEROES["helga"]["minor_ability"]["effect"] == "reroll"


def test_hero_abilities_doc_covers_every_ability():
    doc = (Path(__file__).resolve().parent.parent / "docs" / "HERO_ABILITIES.md").read_text(encoding="utf-8")
    for h in HEROES.values():
        for key in KEYS:
            assert h[key]["name"] in doc, (h["id"], h[key]["name"])


# --------------------------------------------------------------------------------- чистые правила способностей
def test_passive_edge_applies_by_check_kind_only():
    assert abilities.passive_edge(HEROES["torvald"], "water")[:2] == (True, False)
    assert abilities.passive_edge(HEROES["torvald"], "search")[:2] == (False, False)
    assert abilities.passive_edge(HEROES["eirik"], "stealth")[:2] == (False, True)
    assert abilities.passive_edge(HEROES["eirik"], "any")[:2] == (False, False)
    assert abilities.passive_edge(HEROES["bjorn"], "social")[:2] == (False, False)    # условная слабость отдана ИИ


def test_activation_error_checks_once_per_scene_cost_and_fire():
    h = HEROES["astrid"]
    st = abilities.empty_state()
    assert abilities.activation_error(h, st, "action_ability", 100) is None
    assert "Не хватит сил" in abilities.activation_error(h, st, "action_ability", 10)      # цена не убивает
    st["used"].append("minor_ability")
    assert "уже использована" in abilities.activation_error(h, st, "minor_ability", 100)
    assert "огонь" in abilities.activation_error(HEROES["eirik"], abilities.empty_state(), "action_ability", 100, has_fire=False)
    assert abilities.activation_error(h, st, "gift", 100) is not None                      # обычный дар не применяется
    assert abilities.activation_error(HEROES["gunnhild"], abilities.empty_state(), "gift", 100) is None


def test_resolve_key_by_name_or_key():
    assert abilities.resolve_key(HEROES["astrid"], "Ярость") == "action_ability"
    assert abilities.resolve_key(HEROES["astrid"], "minor_ability") == "minor_ability"
    assert abilities.resolve_key(HEROES["astrid"], "Строй клана") is None


def test_advantage_grants_reach_allies_and_are_spent_by_their_next_check():
    hero = HEROES["ragnar"]
    states = {"ragnar": abilities.empty_state(), "astrid": abilities.empty_state()}
    out = abilities.activate(hero, "ragnar", "action_ability", states, ["ragnar", "astrid"])
    assert out["targets"] == ["astrid"] and out["hp_cost"] == 0
    assert abilities.state_edge(states["astrid"], "astrid", "combat")[0] is True
    assert abilities.state_edge(states["ragnar"], "ragnar", "combat")[0] is False          # сам Рагнар не получает
    new, spent = abilities.consume_after_check(states["astrid"], "astrid")
    assert spent and abilities.state_edge(new, "astrid", "combat")[0] is False


def test_self_boost_gives_advantage_and_one_step_up_until_the_next_check():
    states = {"astrid": abilities.empty_state()}
    out = abilities.activate(HEROES["astrid"], "astrid", "action_ability", states, ["astrid"])
    assert out["hp_cost"] == 10 and states["astrid"]["self"]["damage_x2"] is True
    assert abilities.state_edge(states["astrid"], "astrid", "combat")[0] is True
    assert abilities.boost_of(states["astrid"], "astrid", "combat")["outcome_up"] is True
    assert abilities.apply_boost(rules.Outcome.HALF, {"outcome_up": True}) == rules.Outcome.THREE_QUARTERS
    new, _ = abilities.consume_after_check(states["astrid"], "astrid")
    assert not new["self"].get("advantage")


def test_step_up_never_rescues_a_natural_one_and_caps_at_full():
    assert rules.step_up(rules.Outcome.CRITICAL_FAIL) == rules.Outcome.CRITICAL_FAIL
    assert rules.step_up(rules.Outcome.FAIL) == rules.Outcome.QUARTER
    assert rules.step_up(rules.Outcome.THREE_QUARTERS) == rules.Outcome.FULL
    assert rules.step_up(rules.Outcome.FULL) == rules.Outcome.FULL


def test_one_ally_grant_needs_a_target_and_heal_leaves_a_side_effect():
    assert abilities.needs_target(HEROES["ragnar"]["minor_ability"]) and not abilities.needs_target(HEROES["ragnar"]["action_ability"])
    states = {"gunnhild": abilities.empty_state(), "astrid": abilities.empty_state()}
    assert abilities.resolve_key(HEROES["gunnhild"], "Травница") == "gift"                 # дар с пометкой usable применяется
    out = abilities.activate(HEROES["gunnhild"], "gunnhild", "gift", states, ["gunnhild", "astrid"], "astrid")
    assert out["heal"] == ("astrid", 20) and states["astrid"]["penalty"]
    assert abilities.state_edge(states["astrid"], "astrid", "search")[1] is True           # помеха на следующее действие


def test_summary_for_ai_passes_names_texts_and_availability():
    summary = abilities.summary_for_ai(HEROES["astrid"], abilities.empty_state(), 100)
    assert [a["key"] for a in summary] == list(abilities.SLOTS)
    assert next(a for a in summary if a["key"] == "action_ability")["name"] == "Ярость"
    low = abilities.summary_for_ai(HEROES["astrid"], abilities.empty_state(), 10)
    assert next(a for a in low if a["key"] == "action_ability")["available"] is False
