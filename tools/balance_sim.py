"""Симулятор баланса боя (раздел 7): тот же движок, что в игре (`engine/rules.py`, `app/engine/combat.py`), без БД.

Модель хода: все живые герои бьют (фокус на первом враге на ногах), потом каждый враг на ногах бьёт одного героя
(того, кто его ударил, иначе первого живого), атакованный защищается, кровотечение берёт 5 хп за действие героя.
Способности, перевязка и воскрешение в модель не входят (это нижняя оценка живучести).

Запуск:  python tools/balance_sim.py            # таблица по сценариям
         python tools/balance_sim.py --n 20000   # больше боёв для точности
         python tools/balance_sim.py --dark      # помеха у всех героев (ночь без факела)
"""
import argparse
import json
import random
import statistics
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.engine import combat  # noqa: E402
from app.engine.dice import DiceRoller  # noqa: E402
from engine import rules  # noqa: E402

HEROES = {h["id"]: h for h in json.loads((ROOT / "data" / "heroes.json").read_text(encoding="utf-8"))["heroes"]}
ENEMIES = {e["kind"]: e for e in json.loads((ROOT / "data" / "enemies.json").read_text(encoding="utf-8"))["enemies"]}
MAX_ROUNDS = 40


@dataclass
class Fighter:
    hp: int
    wounds: list[rules.Wound] = field(default_factory=list)
    dead: bool = False


@dataclass
class BattleResult:
    rounds: int
    deaths: int
    wipe: bool
    won: bool
    wounded: int = 0       # герои, получившие рану
    heavy: int = 0         # герои с тяжёлой раной (кровотечение)


def _stat(hero: dict[str, Any]) -> int:
    return max(hero["stats"]["strength"], hero["stats"]["agility"])


def simulate_battle(party: list[str], enemies: list[dict[str, Any]], rng: random.Random, *, dark: bool = False,
                    shield_edge: bool = True) -> BattleResult:
    """Один бой. enemies: [{hp, attack, ...}] (копии, меняются). dark: у героев помеха на все проверки."""
    roller = DiceRoller(rng=rng)
    heroes = {h: Fighter(hp=rules.HERO_HP) for h in party}
    foes = [{"hp": e["hp"], "hp_max": e["hp"], "attack": e["attack"], "state": "active", "last": None} for e in enemies]
    rounds = 0
    while rounds < MAX_ROUNDS:
        rounds += 1
        living = [h for h in party if not heroes[h].dead]
        if not living:
            break
        for hid in living:                                         # ход героев
            me, hero = heroes[hid], HEROES[hid]
            if me.dead:
                continue
            target = next((f for f in foes if f["state"] not in ("defeated", "captive")), None)
            if target is None:
                break
            bleed = rules.bleeding_loss(me.wounds)
            arm = bool(rules.wound_disadvantage(me.wounds, "combat"))
            roll = roller.roll_scale(_stat(hero), rules.resolve_mode(False, arm or dark))
            attack = rules.hero_attack(hero.get("weapon"), hero["attack"], hero["start_items"])
            dmg = rules.damage_dealt(attack, roll.share)
            if dmg:
                combat.hit_enemy(target, dmg)
            target["state"] = "engaged" if target["state"] == "active" else target["state"]
            target["last"] = hid
            if bleed:
                me.hp -= bleed
                if me.hp <= 0:
                    me.hp, me.dead = 0, True
        standing = [f for f in foes if combat.can_retaliate(f)]
        if not standing:
            break
        for f in standing:                                         # ход врагов и защита
            alive = [h for h in party if not heroes[h].dead]
            if not alive:
                break
            victim = f["last"] if f["last"] in alive else alive[0]
            hero, me = HEROES[victim], heroes[victim]
            shield = shield_edge and hero.get("defense_advantage_item") is not None
            roll = roller.roll_scale(_stat(hero), rules.resolve_mode(shield, dark))
            dmg = rules.damage_taken(f["attack"], roll.share)
            if dmg:
                sev = rules.wound_severity_for_damage(dmg)
                if sev is not None:
                    part = rules.body_part_from_d6(roller.roll_d6())
                    me.wounds.append(rules.Wound(sev, part, bleeding=sev == rules.Severity.HEAVY))
                me.hp -= dmg
                if me.hp <= 0:
                    me.hp, me.dead = 0, True
    deaths = sum(1 for h in heroes.values() if h.dead)
    won = all(f["state"] in ("defeated", "captive") for f in foes)
    return BattleResult(rounds=rounds, deaths=deaths, wipe=deaths == len(party), won=won,
                        wounded=sum(bool(h.wounds) for h in heroes.values()),
                        heavy=sum(any(w.bleeding for w in h.wounds) for h in heroes.values()))


def run(party_kind: str, enemy_kinds: list[str], n: int, seed: int, *, overrides: dict[str, dict[str, int]] | None = None,
        dark: bool = False, thresholds: tuple[int, int] | None = None) -> dict[str, float]:
    """n боёв. party_kind: 'random4' (случайные четыре героя из одиннадцати) или список через запятую."""
    rng = random.Random(seed)
    over = overrides or {}
    saved = (rules.WOUND_MIN_DAMAGE, rules.HEAVY_WOUND_MIN_DAMAGE)
    if thresholds:
        rules.WOUND_MIN_DAMAGE, rules.HEAVY_WOUND_MIN_DAMAGE = thresholds
    try:
        results: list[BattleResult] = []
        for _ in range(n):
            party = rng.sample(sorted(HEROES), 4) if party_kind == "random4" else party_kind.split(",")
            enemies = [{**ENEMIES[k], **over.get(k, {})} for k in enemy_kinds]
            results.append(simulate_battle(party, enemies, rng, dark=dark))
    finally:
        rules.WOUND_MIN_DAMAGE, rules.HEAVY_WOUND_MIN_DAMAGE = saved
    rounds = [r.rounds for r in results]
    return {
        "mean_rounds": statistics.fmean(rounds),
        "rounds_4_6": sum(4 <= r <= 6 for r in rounds) / n,
        "p_any_death": sum(r.deaths > 0 for r in results) / n,
        "mean_deaths": statistics.fmean(r.deaths for r in results),
        "p_wipe": sum(r.wipe for r in results) / n,
        "p_win": sum(r.won for r in results) / n,
        "wounded": statistics.fmean(r.wounded for r in results),
        "heavy": statistics.fmean(r.heavy for r in results),
        "p_any_heavy": sum(r.heavy > 0 for r in results) / n,
    }


SCENARIOS = {
    "волк (1)": ["wolf"],
    "2 стража": ["fog_guard", "fog_guard"],
    "2 убийцы": ["assassin", "assassin"],
    "2 чужака": ["torch_raider", "torch_raider"],
    "3 стража": ["fog_guard"] * 3,
    "Белый вожак": ["white_alpha"],
    "Хладный Должник": ["cold_debtor"],
}


def table(n: int, seed: int, overrides: dict[str, dict[str, int]] | None = None, dark: bool = False) -> str:
    lines = [f"{'бой':<18}{'раундов':>9}{'4–6':>7}{'смерть':>8}{'погибших':>10}{'разгром':>9}{'победа':>8}"]
    for name, kinds in SCENARIOS.items():
        r = run("random4", kinds, n, seed, overrides=overrides, dark=dark)
        lines.append(f"{name:<18}{r['mean_rounds']:>9.1f}{r['rounds_4_6']:>7.0%}{r['p_any_death']:>8.1%}"
                     f"{r['mean_deaths']:>10.2f}{r['p_wipe']:>9.1%}{r['p_win']:>8.0%}")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=5000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--dark", action="store_true")
    args = ap.parse_args()
    print(table(args.n, args.seed, dark=args.dark))
