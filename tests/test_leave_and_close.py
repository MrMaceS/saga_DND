"""Выход игрока из саги и закрытие саги хостом (чтобы можно было менять партии без чистки базы)."""
import pytest
from starlette.websockets import WebSocketDisconnect

from helpers import Game, act, collect_until, until, until_state


def leave(client, code, token):
    return client.post(f"/api/sessions/{code}/leave", json={"device_token": token})


def test_leaving_the_lobby_frees_the_hero_and_the_seat(client):
    g = Game(client, players=("Анна", "Борис", "Вера"), heroes=("astrid", "eirik", "sigrid"))
    assert client.get(f"/api/sessions/{g.code}").json()["lobby"]["taken_heroes"]["sigrid"] == "Вера"
    r = leave(client, g.code, g.tokens["sigrid"])
    assert r.status_code == 200 and r.json()["outcome"] == "removed"
    lobby = client.get(f"/api/sessions/{g.code}").json()["lobby"]
    assert "sigrid" not in lobby["taken_heroes"] and len(lobby["players"]) == 2
    # старый токен больше не действует, а герой свободен для другого
    assert client.get(f"/api/hand/{g.code}", params={"device_token": g.tokens["sigrid"]}).status_code == 401
    new = client.post(f"/api/sessions/{g.code}/join", json={"player_name": "Глеб"}).json()["device_token"]
    assert client.post(f"/api/sessions/{g.code}/claim", json={"hero_id": "sigrid", "device_token": new}).status_code == 200


def test_leave_with_bad_token_or_unknown_session(client):
    g = Game(client)
    assert leave(client, g.code, "bad").status_code == 401
    assert leave(client, "NOSUCHCD", "x").status_code == 404


def test_leaving_removes_the_players_vote_and_unblocks_the_rest(client):
    g = Game(client, players=("Анна", "Борис", "Вера"), heroes=("astrid", "eirik", "sigrid"))
    a, e = g.connect("astrid"), g.connect("eirik")
    g.send("astrid", "setting.propose", key="cruelty", value="bloody")
    vote = until_state(e, lambda s: s["votes"])["votes"][0]
    g.send("eirik", "setting.vote", vote_id=vote["id"], agree=True)
    until_state(a, lambda s: s["votes"] and len(s["votes"][0]["votes"]) == 2)
    assert g.hand_state("astrid")["session"]["settings"]["cruelty"] == "restrained"      # третий ещё не ответил
    assert leave(client, g.code, g.tokens["sigrid"]).status_code == 200
    until_state(a, lambda s: s["session"]["settings"]["cruelty"] == "bloody")             # «все» теперь двое
    g.close()


def test_leaving_mid_game_hands_the_hero_to_the_narrator_and_never_blocks_the_round(client):
    g = Game(client)
    g.start()
    a, e, t = g.connect("astrid"), g.connect("eirik"), g.connect_table()
    r = leave(client, g.code, g.tokens["astrid"])
    assert r.status_code == 200 and r.json()["outcome"] == "ai"
    with pytest.raises(WebSocketDisconnect):                                  # сокет закрыт сервером
        for _ in range(60):
            a.receive_json()
    assert client.get(f"/api/hand/{g.code}", params={"device_token": g.tokens["astrid"]}).status_code == 401
    with pytest.raises(WebSocketDisconnect):                                  # со старым токеном назад не вернуться
        with client.websocket_connect(f"/ws/hand/{g.code}?token={g.tokens['astrid']}"):
            pass
    ts = g.table_state()
    astrid = next(p for p in ts["players"] if p["hero_id"] == "astrid")
    assert astrid["left"] is True and "ведёт диктор" in astrid["turn_label"]
    assert any("покидает сагу" in f["text"] for f in ts["feed"])
    act(g, "eirik", "Готовлю похлёбку")                                      # остался один: ход ждёт только его
    assert g.hand_state("eirik")["session"]["round_no"] == 2
    g.close()


def test_when_everyone_leaves_the_saga_is_finished(client):
    g = Game(client)
    g.start()
    leave(client, g.code, g.tokens["astrid"])
    leave(client, g.code, g.tokens["eirik"])
    assert client.get(f"/api/sessions/{g.code}").json()["status"] == "finished"
    assert not any(s["code"] == g.code for s in client.get("/api/sessions/resumable").json())


def test_host_can_close_a_saga_and_everything_is_deleted(client):
    g = Game(client)
    g.start()
    a = g.connect("astrid")
    until(a, "hero.state")
    assert client.delete(f"/api/sessions/{g.code}").status_code == 401
    assert client.delete(f"/api/sessions/{g.code}", headers={"X-Table-Token": "bad"}).status_code == 401
    assert client.delete(f"/api/sessions/{g.code}", headers={"X-Table-Token": g.table_token}).status_code == 200
    closed = until(a, "session.closed")
    assert closed["payload"]["reason"] == "host"
    with pytest.raises(WebSocketDisconnect):
        for _ in range(20):
            a.receive_json()
    assert client.get(f"/api/sessions/{g.code}").status_code == 404
    import os
    from sqlalchemy import create_engine, text
    path = os.environ["DATABASE_URL"].replace("sqlite+aiosqlite:///", "")
    with create_engine(f"sqlite:///{path}").connect() as conn:
        for table in ("player_binding", "hero_state", "save_slot", "ws_event", "clock", "fact"):
            left = conn.execute(text(f"SELECT COUNT(*) FROM {table} WHERE session_id NOT IN (SELECT id FROM game_session)")).scalar()
            assert left == 0, f"в {table} остались данные закрытой саги"
    g.stack.close()


def test_closed_lobby_saga_can_be_removed_before_start(client):
    g = Game(client)
    assert client.delete(f"/api/sessions/{g.code}", headers={"X-Table-Token": g.table_token}).status_code == 200
    assert client.get(f"/api/sessions/{g.code}").status_code == 404


def test_shutdown_closes_sockets_the_test_forgot_to_close():
    """Забытый сокет не должен вешать остановку: lifespan сам закрывает соединения и отменяет их обработчики."""
    import time
    from fastapi.testclient import TestClient
    from app.main import app
    from app.ws.hub import hub
    t0 = time.monotonic()
    with TestClient(app) as c:
        g = Game(c)
        ws = c.websocket_connect(f"/ws/hand/{g.code}?token={g.tokens['astrid']}").__enter__()   # намеренно не закрываем
        until(ws, "hero.state")
        assert hub.hands and hub.handlers
    assert not hub.hands and not hub.handlers and hub.busy == 0
    assert time.monotonic() - t0 < 10
