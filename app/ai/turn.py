"""Два общих запроса ИИ за ход: №1 разбор заявок всех игроков, №2 описание исходов всех игроков (раздел 2)."""
import json
import logging
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.ai.client import AIClient, AIClientError, current_role
from app.ai.interpreter import validate_against_context
from app.ai.schemas import BatchParse, TurnNarration
from app.config import settings

logger = logging.getLogger(__name__)
_PROMPTS = Path(__file__).resolve().parent.parent.parent / "prompts"
_PARSE_PROMPT = (_PROMPTS / "interpreter_system.md").read_text(encoding="utf-8")
_NARRATE_PROMPT = (_PROMPTS / "narrator_system.md").read_text(encoding="utf-8")
MAX_ATTEMPTS = 2


def parse_tokens(n_players: int) -> int:
    return settings.ai_parse_tokens_base + settings.ai_parse_tokens_per_player * n_players


def narrate_tokens(n_players: int) -> int:
    return settings.ai_narrate_tokens_base + settings.ai_narrate_tokens_per_player * n_players


async def parse_turn(client: AIClient, model: str, players: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Запрос ИИ №1. players: [{hero_id, text, context}]. Возвращает проверенные разборы только тех героев, у кого
    разбор целый; остальные остаются со своим локальным разбором (каждый разбор проверяется отдельно)."""
    contexts = {p["hero_id"]: p["context"] for p in players}
    body = {"players": [{"hero_id": p["hero_id"], "text": p["text"], "context": p["context"]} for p in players]}
    prompt = f"ЗАЯВКИ ХОДА:\n{json.dumps(body, ensure_ascii=False, separators=(',', ':'))}"
    schema = BatchParse.model_json_schema()
    current_role.set("interpreter")
    good: dict[str, dict[str, Any]] = {}
    feedback = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            raw = await client.generate(model=model, system_prompt=_PARSE_PROMPT, user_prompt=prompt + feedback,
                                        temperature=0.0, response_schema=schema, max_tokens=parse_tokens(len(players)))
            actions = BatchParse(**raw).actions
        except AIClientError as e:
            logger.error("Разбор заявок недоступен: %s", e)
            return good
        except (ValidationError, TypeError, ValueError) as e:
            feedback = f"\n\nОшибка схемы: {str(e)[:300]}. Верни корректный JSON."
            logger.warning("Разбор заявок, попытка %s, схема: %s", attempt, e)
            continue
        broken: list[str] = []
        for a in actions:
            hero_id = a.hero_id
            if hero_id not in contexts or hero_id in good:
                continue
            parsed = a.model_dump()
            problems = validate_against_context(parsed, contexts[hero_id])
            if problems:
                broken.append(f"{hero_id}: {'; '.join(problems)}")
            else:
                good[hero_id] = parsed
        missing = [h for h in contexts if h not in good]
        if not missing or attempt == MAX_ATTEMPTS:
            return good
        feedback = "\n\nИсправь разборы: " + " | ".join(broken or [f"{h}: нет разбора" for h in missing])
    return good


async def narrate_turn(client: AIClient, model: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Запрос ИИ №2: один общий рассказ, по блоку на каждого игрока и предложения предметов. Блоки проверяет вызывающий."""
    n = len(payload.get("players", []))
    prompt = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    schema = TurnNarration.model_json_schema()
    current_role.set("narrator")
    feedback = ""
    last: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            raw = await client.generate(model=model, system_prompt=_NARRATE_PROMPT, user_prompt=prompt + feedback,
                                        temperature=0.9, response_schema=schema, max_tokens=narrate_tokens(n))
            return TurnNarration(**raw).model_dump()
        except AIClientError:
            raise
        except (ValidationError, TypeError, ValueError) as e:
            last = e
            feedback = f"\n\nОшибка схемы: {str(e)[:300]}. Верни корректный JSON."
            logger.warning("Рассказ хода, попытка %s: %s", attempt, e)
    raise ValueError(f"ответ диктора не разобран: {last}")
