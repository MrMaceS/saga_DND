"""Фронтенд Free-Flow: единый модульный hand.js, нет «Закончить ход», мобильная вёрстка, звук Стола."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HAND_JS = (ROOT / "web/hand/hand.js").read_text(encoding="utf-8")
HAND_CSS = (ROOT / "web/hand/hand.css").read_text(encoding="utf-8")
HAND_HTML = (ROOT / "web/hand/index.html").read_text(encoding="utf-8")
TABLE_JS = (ROOT / "web/table/table.js").read_text(encoding="utf-8")


def test_hand_is_loaded_as_a_module_and_is_one_app():
    assert re.search(r'<script[^>]+type="module"[^>]+src="/web/hand/hand\.js"', HAND_HTML)
    assert HAND_JS.count("new Socket(") == 1, "в hand.js должен быть один сокет"
    assert HAND_JS.count("async function leaveGame") == 1 and HAND_JS.count("const KEY = ") == 1


def test_end_turn_button_is_gone_and_roll_button_exists():
    assert "turn.end" not in HAND_JS and "Закончить ход" not in HAND_JS
    assert "БРОСИТЬ 1d20" in HAND_JS and "roll.perform" in HAND_JS


def test_mobile_layout_rules():
    for needle in ("100dvh", "safe-area-inset-bottom", "touch-action:manipulation", "min-height:48px"):
        assert needle in HAND_CSS.replace(" ", ""), needle
    assert "visualViewport" in HAND_JS and "--kb" in HAND_JS


def test_table_uses_the_sound_controller():
    assert "sound.setMusic(" in TABLE_JS and "sound.duck()" in TABLE_JS and "sound.unduck()" in TABLE_JS
    assert "sound.playVoice(" in TABLE_JS


@pytest.mark.skipif(shutil.which("node") is None, reason="нужен node")
def test_sound_controller_behaviour_in_node():
    r = subprocess.run(["node", str(ROOT / "tests/js/sound_check.mjs")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "SOUND_OK" in r.stdout, r.stdout + r.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="нужен node")
@pytest.mark.parametrize("rel", ["web/hand/hand.js", "web/table/table.js", "web/shared/sound.js"])
def test_scripts_are_valid_es_modules(rel, tmp_path):
    copy = tmp_path / "m.mjs"
    copy.write_text((ROOT / rel).read_text(encoding="utf-8"), encoding="utf-8")
    r = subprocess.run(["node", "--check", str(copy)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr


INDEX_HTML = (ROOT / "web/hand/index.html").read_text(encoding="utf-8")


def test_mobile_meta_and_safe_areas():
    assert "viewport-fit=cover" in INDEX_HTML and "apple-mobile-web-app-capable" in INDEX_HTML
    css = HAND_CSS.replace(" ", "")
    for needle in ("env(safe-area-inset-top)", "env(safe-area-inset-bottom)", "overflow-x:hidden", "font-size:16px"):
        assert needle in css, needle
    assert "height:100%" not in css, "жёсткая высота ломает экран с адресной строкой и клавиатурой"


def test_no_hero_modal_token_storage_and_onboarding_exist():
    assert "Вы не выбрали персонажа" in HAND_JS and "Выбрать героя" in HAND_JS
    assert "sessionStorage" in HAND_JS and "localStorage" in HAND_JS            # токен на вкладку и на телефон
    assert "Как играть" in HAND_JS and "Шаг 1 из 3" in HAND_JS and "class: 'spin'" in HAND_JS


DOM_DIR = ROOT / "tests/js/dom"


@pytest.mark.skipif(shutil.which("node") is None or not (DOM_DIR / "node_modules").exists(),
                    reason="нужен node и `npm install` в tests/js/dom")
@pytest.mark.parametrize("script", ["lobby_and_no_hero.mjs", "play_hints_and_roll.mjs"])
def test_hand_ui_in_jsdom(script):
    r = subprocess.run(["node", script], cwd=DOM_DIR, capture_output=True, text=True, timeout=90)
    assert r.returncode == 0 and "_OK" in r.stdout, r.stdout + r.stderr


def test_enemy_card_and_narrator_prompt_are_shown_on_table_and_hand():
    assert "enemy-card" in TABLE_JS and "enemy.condition" in TABLE_JS and "last.prompt" in TABLE_JS
    assert "enemy-card" in HAND_JS and "foe.condition" in HAND_JS and "lastPrompt" in HAND_JS
    assert "Раунд" not in TABLE_JS and "Закончить ход" not in TABLE_JS


ASSETS = ROOT / "assets"
STYLES = (ROOT / "web/shared/styles.css").read_text(encoding="utf-8")
AVATAR = (ROOT / "web/shared/avatar.js").read_text(encoding="utf-8")


def test_android_safety_no_heavy_gpu_effects_and_small_portraits():
    """Регрессия «Android перезагружает страницу»: fixed-фон, backdrop-filter и 190 МБ растров портретов."""
    cover_rule = STYLES[STYLES.index("body.cover{"):STYLES.index("body.cover h1")]
    assert "fixed" not in cover_rule and "backdrop-filter" not in HAND_CSS and "backdrop-filter:" not in STYLES.split("/*")[0]
    assert "/assets/heroes/small/" in AVATAR and "decoding" in AVATAR
    assert "/assets/heroes/small/" in (ROOT / "web/shared/mapavatar.js").read_text(encoding="utf-8")


def test_every_big_image_has_a_light_copy():
    from PIL import Image
    for folder in ("heroes", "enemies", "views", "cutscenes/stills"):
        for big in sorted((ASSETS / folder).glob("*.webp")):
            small = big.parent / "small" / big.name
            assert small.exists(), f"нет облегчённой копии {small.relative_to(ASSETS)}: python tools/make_small_assets.py"
            assert small.stat().st_size < big.stat().st_size
            with Image.open(small) as im:
                assert im.size[0] * im.size[1] * 4 <= 1280 * 720 * 4 + 4096, "декодированная картинка слишком тяжёлая для телефона"


def test_hero_portraits_decode_to_a_few_megabytes_in_total():
    from PIL import Image
    total = 0
    for small in (ASSETS / "heroes" / "small").glob("*.webp"):
        with Image.open(small) as im:
            total += im.size[0] * im.size[1] * 4
    assert total < 8 * 1024 * 1024, "11 портретов в списке выбора героя не должны занимать больше ~8 МБ"


def test_view_image_url_prefers_the_light_copy():
    from app.engine import content
    assert content.small_image_url("views/hold_1") == "/assets/views/small/hold_1.webp"
    assert content.small_image_url("views/нет_такой") is None and content.small_image_url(None) is None


def test_diagnostics_and_protected_render_are_wired():
    assert "installDiagnostics('hand')" in HAND_JS and "function renderScreen" in HAND_JS and "diag.fatal" in HAND_JS
    assert "installDiagnostics('table')" in TABLE_JS
    diag = (ROOT / "web/shared/diag.js").read_text(encoding="utf-8")
    assert "/api/client-log" in diag and "prev-crash" in diag and "wasDiscarded" in diag and "isSecureContext" in diag


def test_no_secure_context_only_apis_on_the_phone_screen():
    """Рука открывается по http://192.168.x.x (небезопасный контекст): эти API там отсутствуют или бросают ошибку."""
    for api in ("navigator.vibrate", "AudioContext", "Notification", "wakeLock", "navigator.clipboard", "crypto.randomUUID",
                "navigator.share", "serviceWorker", "requestFullscreen"):
        assert api not in HAND_JS and api not in (ROOT / "web/shared/dom.js").read_text(encoding="utf-8"), api


def test_death_ui_hooks_exist_in_hand_and_table():
    """Погибший шепчет духом (до 50 знаков), Стол показывает «Голос богов» и кнопку «Начать сцену заново»."""
    hand = (ROOT / "web" / "hand" / "hand.js").read_text(encoding="utf-8")
    table = (ROOT / "web" / "table" / "table.js").read_text(encoding="utf-8")
    assert "spirit.whisper" in hand and "spirit-box" in hand and "maxlength: sp.limit" in hand
    assert "gods-voice" in table and "restart-scene" in table and "btn-restart-scene" in table
    assert "gods.hint" in hand and "gods.hint" in table
