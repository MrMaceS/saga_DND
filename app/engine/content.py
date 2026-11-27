"""Каталоги контента: герои, истории, сценарии, кат-сцены (кеш в памяти, данные из data/)."""
import json
from functools import lru_cache
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from app.engine.scene import ScenarioLoader, ScenarioValidationError

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
ASSETS_DIR = Path(__file__).resolve().parent.parent.parent / "assets"
_loader = ScenarioLoader(DATA_DIR / "scenarios")


@lru_cache(maxsize=1)
def heroes_catalog() -> dict[str, dict[str, Any]]:
    data = json.loads((DATA_DIR / "heroes.json").read_text(encoding="utf-8"))
    return {h["id"]: h for h in data["heroes"]}


@lru_cache(maxsize=1)
def enemies_catalog() -> dict[str, dict[str, Any]]:
    """Враги по виду: хп, атака, босс ли (раздел 7). Состав сцены в сценарии, числа здесь."""
    data = json.loads((DATA_DIR / "enemies.json").read_text(encoding="utf-8"))
    return {e["kind"]: e for e in data["enemies"]}


@lru_cache(maxsize=1)
def god_hints() -> list[str]:
    """Намёки богов о смерти героя (раздел 9)."""
    return json.loads((DATA_DIR / "god_hints.json").read_text(encoding="utf-8"))["hints"]


def god_hint(death_no: int) -> str:
    """Намёк для n-й смерти партии: по кругу, чтобы подряд не повторялся."""
    hints = god_hints()
    return hints[death_no % len(hints)]


@lru_cache(maxsize=1)
def stories_catalog() -> list[dict[str, Any]]:
    stories = json.loads((DATA_DIR / "stories.json").read_text(encoding="utf-8"))
    for s in stories:
        # «Играбельна» только история, для которой есть валидный сценарий.
        s["playable"] = bool(s.get("playable")) and (DATA_DIR / "scenarios" / f"{s['id']}.yaml").exists()
    return stories


def story_by_id(story_id: str) -> dict[str, Any] | None:
    return next((s for s in stories_catalog() if s["id"] == story_id), None)


@lru_cache(maxsize=8)
def get_scenario(story_id: str) -> dict[str, Any]:
    """Загружает и валидирует сценарий. Бросает FileNotFoundError / ScenarioValidationError."""
    data = _loader.load(story_id).data
    catalog = enemies_catalog()
    for e in [*data["enemies"], *(n for n in data["npcs"] if n.get("kind"))]:
        if e.get("kind") not in catalog:
            raise ScenarioValidationError(f"Враг {e['id']}: вида {e.get('kind')!r} нет в data/enemies.json")
    return data


@lru_cache(maxsize=1)
def cutscenes_catalog() -> dict[str, dict[str, Any]]:
    return json.loads((DATA_DIR / "cutscenes.json").read_text(encoding="utf-8"))


def small_image_url(image: str | None) -> str | None:
    """URL картинки для телефона: облегчённая копия `small/` (если есть), иначе оригинал; нет файла: None."""
    if not image:
        return None
    rel = to_posix(image)
    small = rel.parent / "small" / f"{rel.name}.webp"
    if (ASSETS_DIR / small).exists():
        return f"/assets/{small.as_posix()}"
    return f"/assets/{rel.as_posix()}.webp" if (ASSETS_DIR / f"{rel.as_posix()}.webp").exists() else None


def to_posix(path: str | Path) -> PurePosixPath:
    """Путь из данных (хоть `a\\b`, хоть `a/b`) в POSIX-вид для URL и сравнения."""
    return PurePosixPath(PureWindowsPath(str(path)).as_posix())


def cutscene_payload(cutscene_id: str) -> dict[str, Any] | None:
    cs = cutscenes_catalog().get(cutscene_id)
    if not cs:
        return None
    out = dict(cs)
    base = to_posix(cs["audio"]).with_suffix("").as_posix()      # в URL всегда прямые слэши, в том числе на Windows
    out["audio_url"] = next((f"/assets/{base}{ext}" for ext in (".mp3", ".ogg", ".wav") if (ASSETS_DIR / f"{base}{ext}").exists()), None)
    still = f"cutscenes/stills/{cs['id']}.webp"
    video = f"cutscenes/video/{cs['id']}.mp4"
    out["still_url"] = f"/assets/{still}" if (ASSETS_DIR / still).exists() else None   # без файлов остаются субтитры
    out["video_url"] = f"/assets/{video}" if (ASSETS_DIR / video).exists() else None
    return out


def zone_to_location(scenario: dict[str, Any]) -> dict[str, str]:
    return {z: loc_id for loc_id, loc in scenario["locations"].items() for z in loc["zones"]}


def hero_first_name(hero: dict[str, Any]) -> str:
    return hero["name"].split()[0]
