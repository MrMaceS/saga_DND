from engine import rules


class InterrogationManager:
    """Управляет допросом пленных."""

    @staticmethod
    def is_allowed(enemy_state: str, enemy_zone: str, hero_zone: str) -> bool:
        """Можно ли допросить этого врага."""
        return rules.interrogation_allowed(enemy_state, enemy_zone, hero_zone)

    @staticmethod
    def edge_for(method: str, has_leverage: bool) -> tuple[bool, bool, list[str]]:
        """Преимущество и помеха по способу: рычаг (улика) даёт преимущество, пытка шумная и даёт помеху."""
        return rules.interrogation_edge(method, has_leverage)

    reveals = staticmethod(lambda state: normalize_reveals(state.get("reveals")))
    auto_levels = staticmethod(lambda done, reveals, count, unyielding: levels_without_roll(done, reveals, count, unyielding))
    roll_is_hard = staticmethod(lambda done, reveals, unyielding: roll_is_hard(done, reveals, unyielding))

    @staticmethod
    def reveal_level(outcome: rules.Outcome, total_levels: int = 3) -> int:
        """Сколько слоёв правды выдаёт пленный: round(доля × число слоёв), минимум один при любом успехе."""
        return rules.levels_revealed(rules.share_of(outcome), total_levels)


# ------------------------------------------------------------ рычаг и важность тайн (раздел 6)
COMMON, IMPORTANT = "common", "important"


def normalize_reveals(raw: dict | None) -> dict[int, dict[str, str]]:
    """Слои правды пленного: {уровень: {text, importance}}. Старый формат (просто строки): первый слой обычный,
    остальные важные."""
    out: dict[int, dict[str, str]] = {}
    for k, v in (raw or {}).items():
        level = int(k)
        if isinstance(v, dict):
            out[level] = {"text": v["text"], "importance": v.get("importance", IMPORTANT)}
        else:
            out[level] = {"text": v, "importance": COMMON if level == 1 else IMPORTANT}
    return out


def levels_without_roll(done: int, reveals: dict[int, dict[str, str]], leverage_count: int, unyielding: bool) -> list[int]:
    """Рычаг и обычная тайна: ответ без броска. Упрямого пленного рычаг не берёт. Два рычага дают ещё один слой
    (иногда с бонусом), если и он обычный."""
    if leverage_count < 1 or unyielding:
        return []
    limit = 2 if leverage_count >= 2 else 1
    out: list[int] = []
    nxt = done + 1
    while nxt in reveals and reveals[nxt]["importance"] == COMMON and len(out) < limit:
        out.append(nxt)
        nxt += 1
    return out


def roll_is_hard(done: int, reveals: dict[int, dict[str, str]], unyielding: bool) -> bool:
    """Бросок идёт с помехой, если пленный упрямый или следующая тайна важная."""
    nxt = reveals.get(done + 1)
    return unyielding or bool(nxt and nxt["importance"] == IMPORTANT)
