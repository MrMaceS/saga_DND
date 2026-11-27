"""Шаг 7: экраны Руки и Стола рисуют НАСТОЯЩЕЕ состояние сервера (две части рюкзака, способности, лента бросков, полоски хп)."""
import json
import shutil
from pathlib import Path
import subprocess

import pytest

from helpers import Game, roll_it, until_state, wait_for

DOM_DIR = Path(__file__).resolve().parent / "js" / "dom"


@pytest.mark.skipif(shutil.which("node") is None or not (DOM_DIR / "node_modules").exists(),
                    reason="нужен node и `npm ci` в tests/js/dom")
def test_screens_render_the_real_server_state(client, tmp_path):
    g = Game(client)
    g.start()
    a, e = g.connect("astrid"), g.connect("eirik")
    g.connect_table()
    g.send("astrid", "move.step", target_zone="rocks")
    until_state(a, lambda s: s["view"]["zone_id"] == "rocks")
    g.dice(20, 20)
    roll_it(g, "astrid", g.say("astrid", "Бью стража"))                      # страж ранен и бьёт каждый ход
    card = g.say("astrid", "Осматриваюсь на камнях")                         # новый ход: Астрид написала, Эйрик молчит
    g.send("astrid", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: g.hand_state("astrid")["turn"]["declared"])
    hand, table = g.hand_state("astrid"), g.table_state()
    assert [i["name"] for i in hand["hero"]["gear"]] == ["топор", "факел"] and hand["hero"]["gear"][0]["attack"] == 20
    assert hand["hero"]["finds"] == []
    assert [r["text"] for r in table["roll_feed"]] == ["Астрид: 24, полный ответ", "Астрид: защита 24, полный ответ"]
    assert table["combat"]["enemy"]["hp_pct"] == 80 and "hp" not in table["combat"]["enemy"]     # 20 урона из 100 хп
    (tmp_path / "hand.json").write_text(json.dumps(hand, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "table.json").write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")
    r = subprocess.run(["node", "real_state_render.mjs", str(tmp_path / "hand.json"), str(tmp_path / "table.json")],
                       cwd=DOM_DIR, capture_output=True, text=True, timeout=120)
    assert "HAND_OK" in r.stdout and "TABLE_OK" in r.stdout, r.stdout + r.stderr
    g.close()
