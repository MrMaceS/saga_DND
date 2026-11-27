"""Фронтенд не должен возвращаться к заглушкам: данные только с сервера, кубики только серверные."""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"
JS = [p for p in WEB.rglob("*.js")]
HTML = [p for p in WEB.rglob("*.html")]


def test_pages_are_served(client):
    for path in ("/web/", "/web/table/", "/web/hand/", "/web/shared/styles.css", "/web/shared/map.js", "/web/table/table.js",
                 "/web/hand/hand.js"):
        assert client.get(path).status_code == 200, path
    assert client.get("/", follow_redirects=False).status_code in (302, 307)
    assert client.get("/assets/heroes/.gitkeep").status_code == 200


def test_no_client_side_dice_or_random_game_state():
    for f in JS:
        assert "Math.random" not in f.read_text(encoding="utf-8"), f"{f.name}: кубики и состояние бросает только сервер"


def test_no_hardcoded_hero_or_story_data_in_frontend():
    for f in JS + HTML:
        src = f.read_text(encoding="utf-8")
        assert not re.search(r"const\s+HEROES\s*=", src), f.name
        assert "Сигрид" not in src and "Эйрик Молот" not in src, f"{f.name}: имена героев приходят из /api/heroes"
        assert "Корабль без команды" not in src and "Тьёдвар" not in src, f"{f.name}: истории и тайны приходят с сервера"


def test_pages_talk_to_the_backend():
    table = (WEB / "table" / "table.js").read_text(encoding="utf-8")
    hand = (WEB / "hand" / "hand.js").read_text(encoding="utf-8")
    shared = (WEB / "shared" / "api.js").read_text(encoding="utf-8")
    assert "/api/stories" in shared and "/api/heroes" in shared and "/api/maps/" in shared
    assert "/ws/table/" in table and "/ws/hand/" in hand and "renderMap" in table and "renderMap" in hand
    assert "X-Table-Token" in table and "device_token" in hand


def test_zone_names_are_never_hardcoded_in_the_map_renderer():
    src = (WEB / "shared" / "map.js").read_text(encoding="utf-8")
    for word in ("трюм", "Трюм", "палуб", "Палуб", "каюта", "Каюта", "мачта", "Мачта"):
        assert word not in src, f"map.js не должен знать название зоны «{word}»"


def test_no_mock_markers_left_anywhere():
    app_dir = Path(__file__).resolve().parent.parent / "app"
    markers = ("TODO", "FIXME", "заглушк", "stub", "mock_", "в реальном коде", "to_http_exception")
    for f in list(app_dir.rglob("*.py")) + JS + HTML:
        src = f.read_text(encoding="utf-8")
        for m in markers:
            assert m.lower() not in src.lower(), f"{f}: найден маркер заглушки «{m}»"


@pytest.mark.skipif(sys.platform == "win32", reason="сценарий запускается через bash и /tmp: на Windows путь ломается (WSL не видит C:\\); запускайте в WSL/Linux/CI")
@pytest.mark.skipif(not shutil.which("node") or not (Path(__file__).parent / "e2e" / "node_modules" / "jsdom").exists(),
                    reason="нужен node и `npm install` в tests/e2e")
@pytest.mark.skipif(not shutil.which("bash") or not shutil.which("curl"), reason="нужны bash и curl")
def test_browser_scenario_end_to_end():
    """Стол и два телефона проходят общие ходы до второго хода (jsdom против живого сервера)."""
    run = subprocess.run(["bash", (Path(__file__).parent / "e2e" / "run.sh").as_posix()], capture_output=True, text=True, timeout=240)
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-1500:]


def test_start_pages_have_a_cover_picture_with_a_safe_fallback():
    css = (WEB / "shared" / "styles.css").read_text(encoding="utf-8")
    assert "body.cover" in css and "/assets/cutscenes/stills/small/cs_prologue.webp" in css and "var(--bg)" in css
    assert "/assets/ui/cover.webp" not in css, "несуществующий файл нельзя просить из CSS: это лавина 404 на Android"
    cover_js = (WEB / "shared" / "cover.js").read_text(encoding="utf-8")
    assert "/api/assets/manifest" in cover_js and "ui/cover.webp" in cover_js
    assert 'class="cover"' in (WEB / "index.html").read_text(encoding="utf-8")
    assert "'cover'" in (WEB / "table" / "table.js").read_text(encoding="utf-8")
    assert "'cover'" in (WEB / "hand" / "hand.js").read_text(encoding="utf-8")


def test_hand_has_a_leave_button_with_confirmation_and_cleans_the_device():
    src = (WEB / "hand" / "hand.js").read_text(encoding="utf-8")
    assert "/leave" in src and "askConfirm" in src and "btn-leave" in src
    assert "tokenStore.del()" in src and "session.closed" in src


def test_table_plays_cutscenes_one_at_a_time_and_stops_media():
    src = (WEB / "table" / "table.js").read_text(encoding="utf-8")
    assert "cutQueue" in src and "enqueueCutscene" in src and "stopMedia" in src
    assert "new Audio(" in src and src.count("new Audio(") == 1          # один плеер на кат-сцену


def _css_rules(css: str):
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for m in re.finditer(r"([^{}@]+)\{([^{}]*)\}", css):
        yield [x.strip() for x in m.group(1).split(",")], m.group(2)


def test_hand_page_scrolls_with_one_finger_on_android():
    """body не должен становиться scroll-контейнером с overscroll contain: Chrome Android тогда не прокручивает страницу."""
    css = (WEB / "hand" / "hand.css").read_text(encoding="utf-8")
    for selectors, body in _css_rules(css):
        if "body" in selectors:
            assert not re.search(r"overflow(-x|-y)?\s*:\s*(hidden|auto|scroll)", body), "body с overflow создаёт вложенный скролл"
            assert "overscroll-behavior" not in body, "overscroll-behavior на body запирает свайп"
        assert not (set(selectors) & {"html", "body", ".wrap", ".heroes", ".hero-pick"}) or "touch-action:none" not in body.replace(" ", "")
    assert "touch-action:none" not in css.replace(" ", ""), "touch-action:none блокирует вертикальный свайп"


def test_no_script_blocks_native_touch_scroll():
    for f in JS:
        src = f.read_text(encoding="utf-8")
        for ev in ("touchmove", "wheel", "touchstart"):
            for m in re.finditer(r"addEventListener\(\s*['\"]" + ev + r"['\"][^;]*;", src):
                assert "passive: true" in m.group(0), f"{f.name}: {ev} должен быть passive"
        assert not re.search(r"(document|window)\.addEventListener\([^;]*preventDefault", src), f.name
