"""Помощник для интеграционных тестов: ведёт партию через REST и WebSocket, как настоящие клиенты."""
from contextlib import ExitStack

from app.engine import dice_provider
from app.engine.dice import DiceRoller


class Game:
    def __init__(self, client, players=("Анна", "Борис"), heroes=("astrid", "eirik"), story="ship_without_crew"):
        self.client = client
        r = client.post("/api/sessions", json={"name": "Тестовая сага", "story_id": story, "player_count": len(players)})
        assert r.status_code == 200, r.text
        data = r.json()
        self.code, self.table_token = data["join_code"], data["table_token"]
        self.tokens: dict[str, str] = {}
        for name, hero in zip(players, heroes):
            tok = client.post(f"/api/sessions/{self.code}/join", json={"player_name": name}).json()["device_token"]
            assert client.post(f"/api/sessions/{self.code}/claim", json={"hero_id": hero, "device_token": tok}).status_code == 200
            self.tokens[hero] = tok
        self.stack = ExitStack()
        self.hands: dict[str, object] = {}
        self.table = None

    def swear_and_ready(self):
        for tok in self.tokens.values():
            assert self.client.post(f"/api/sessions/{self.code}/oath", json={"device_token": tok}).status_code == 200
            assert self.client.post(f"/api/sessions/{self.code}/ready", json={"device_token": tok, "is_ready": True}).status_code == 200

    def start(self):
        self.swear_and_ready()
        return self.client.post(f"/api/sessions/{self.code}/start", headers={"X-Table-Token": self.table_token})

    def connect(self, hero):
        ws = self.stack.enter_context(self.client.websocket_connect(f"/ws/hand/{self.code}?token={self.tokens[hero]}"))
        self.hands[hero] = ws
        return ws

    def connect_table(self):
        self.table = self.stack.enter_context(self.client.websocket_connect(f"/ws/table/{self.code}?token={self.table_token}"))
        return self.table

    def send(self, hero, type_, **payload):
        self.hands[hero].send_json({"type": type_, "payload": payload})

    def drain(self, ws, until=None, limit=60):
        """Читает сообщения до нужного типа (или пока не получено limit)."""
        seen = []
        for _ in range(limit):
            msg = ws.receive_json()
            seen.append(msg)
            if until and msg["type"] == until:
                break
        return seen

    def hand_state(self, hero):
        return self.client.get(f"/api/hand/{self.code}", params={"device_token": self.tokens[hero]}).json()

    def table_state(self):
        return self.client.get(f"/api/table/{self.code}", headers={"X-Table-Token": self.table_token}).json()

    def table_map(self):
        return self.client.get(f"/api/maps/{self.code}/table", headers={"X-Table-Token": self.table_token}).json()

    def hand_map(self, hero):
        return self.client.get(f"/api/maps/{self.code}/hand", params={"device_token": self.tokens[hero]}).json()

    def say(self, hero, text_):
        """Отправить текст, получить карточку, подтвердить."""
        self.send(hero, "action.submit_text", raw_text=text_)
        msgs = self.drain(self.hands[hero], until="action.recognized")
        card_msg = next(m for m in msgs if m["type"] == "action.recognized")
        return card_msg["payload"]

    def confirm(self, hero, action_id):
        self.send(hero, "action.confirm", action_id=action_id)
        self.hands[hero].receive_json()

    def dice(self, *values):
        dice_provider.set_roller(DiceRoller(preset=list(values)))

    def close(self):
        import time
        from app.ws.hub import hub
        self.stack.close()
        for _ in range(100):  # дожидаемся, пока сервер доработает обработчики отключения
            if not hub.hands and not hub.tables.get(self.client.get(f"/api/sessions/{self.code}").json().get("code"), []) and hub.busy == 0:
                break
            time.sleep(0.05)
        time.sleep(0.1)


def until(ws, type_, limit=120):
    """Читает сообщения сокета, пока не встретится нужный тип."""
    for _ in range(limit):
        msg = ws.receive_json()
        if msg["type"] == type_:
            return msg
    raise AssertionError(f"не пришло сообщение {type_}")


def collect_until(ws, type_, limit=200):
    """Возвращает все сообщения до нужного типа включительно."""
    seen = []
    for _ in range(limit):
        msg = ws.receive_json()
        seen.append(msg)
        if msg["type"] == type_:
            return seen
    raise AssertionError(f"не пришло сообщение {type_}")


def wait_disconnected(game, hero, tries=60):
    import time
    from app.ws.hub import hub
    sid = game.client.get(f"/api/sessions/{game.code}").json()
    for _ in range(tries):
        if not any(c.hero_id == hero for c in hub.hands.values()):
            return
        time.sleep(0.05)
    raise AssertionError("отключение не обработано")


def until_state(ws, predicate, limit=200):
    """Читает hero.state, пока состояние не удовлетворит условию (старые состояния в очереди пропускаются)."""
    for _ in range(limit):
        msg = ws.receive_json()
        if msg["type"] == "hero.state" and predicate(msg["payload"]):
            return msg["payload"]
    raise AssertionError("нужное состояние не пришло")


def until_text(ws, fragment, limit=200):
    """Ждёт feed.message или narration.public, текст которого содержит фрагмент."""
    for _ in range(limit):
        msg = ws.receive_json()
        if msg["type"] in ("feed.message", "narration.public") and fragment in msg["payload"].get("text", ""):
            return msg["payload"]
    raise AssertionError(f"не пришло сообщение с текстом «{fragment}»")


def narration(ws, limit=300):
    """Сообщения до реплики диктора о действии героя (кат-сцены и системные тексты пропускаются)."""
    seen = []
    for _ in range(limit):
        msg = ws.receive_json()
        seen.append(msg)
        if msg["type"] == "narration.public" and msg["payload"].get("hero_id"):
            return seen
    raise AssertionError("диктор не ответил")


def wait_for(predicate, tries=100, pause=0.05):
    import time
    for _ in range(tries):
        if predicate():
            return
        time.sleep(pause)
    raise AssertionError("условие не наступило")


def skip_others(g, hero):
    """Хост (Стол) пропускает всех остальных героев, чтобы ход дошёл до нужного игрока."""
    for other in g.tokens:
        if other != hero:
            r = g.client.post(f"/api/sessions/{g.code}/skip/{other}", headers={"X-Table-Token": g.table_token})
            assert r.status_code == 200, r.text


def defend_all(g, hero):
    """Нажать кнопку защиты героя, пока его атакуют."""
    for _ in range(6):
        if (g.hand_state(hero).get("pending_defense")) is None:          # у вышедшего героя состояния нет
            return
        left = g.hand_state(hero)["pending_defense"]["count"]
        g.send(hero, "defense.roll")
        wait_for(lambda: (g.hand_state(hero)["pending_defense"] or {"count": 0})["count"] < left)


def roll_it(g, hero, card, *, skip=True, defend=True):
    """Подтвердить карточку, дать ходу дойти до бросков (остальных пропускает хост), бросить кубик, защититься
    от ответного удара; вернуть сообщения до реплики диктора."""
    g.send(hero, "action.confirm", action_id=card["action_id"])
    wait_for(lambda: g.hand_state(hero)["turn"]["declared"])
    if skip:
        skip_others(g, hero)
    wait_for(lambda: g.hand_state(hero)["turn"]["phase"] == "rolling", tries=160)      # при ИИ сначала идёт разбор заявок
    g.send(hero, "roll.perform", action_id=card["action_id"])
    msgs = narration(g.hands[hero])
    if defend:
        for h in list(g.hands):                              # защищаются все подключённые, кого ударил враг
            defend_all(g, h)
        wait_for(lambda: g.hand_state(hero)["turn"]["phase"] == "declaring")
    return msgs


def act(g, hero, text_, die=15):
    """Заявка -> подтверждение -> бросок целиком. die — натуральное значение d20."""
    g.dice(die, 3, 3, 3)
    return roll_it(g, hero, g.say(hero, text_))


def set_hero_hp(hero_id: str, hp: int, *, dead: bool = False) -> None:
    """Тестовая правка БД: хп героя (и статус «погиб»). Идёт синхронным sqlite3 мимо приложения."""
    import os
    import sqlite3
    path = os.environ["DATABASE_URL"].split("///", 1)[1]
    con = sqlite3.connect(path)
    try:
        con.execute("UPDATE hero_state SET hp = ? WHERE hero_id = ?", (hp, hero_id))
        if dead:
            con.execute("UPDATE player_binding SET turn_status = 'downed' WHERE hero_id = ?", (hero_id,))
        con.commit()
    finally:
        con.close()


def set_enemy_hp(npc_id: str, hp: int) -> None:
    """Тестовая правка БД: хп врага (его состояние хранится в JSON)."""
    import json
    import os
    import sqlite3
    con = sqlite3.connect(os.environ["DATABASE_URL"].split("///", 1)[1])
    try:
        row = con.execute("SELECT state_json FROM npc WHERE id = ?", (npc_id,)).fetchone()
        st = json.loads(row[0])
        st["hp"] = hp
        con.execute("UPDATE npc SET state_json = ? WHERE id = ?", (json.dumps(st, ensure_ascii=False), npc_id))
        con.commit()
    finally:
        con.close()


def enemy_numbers(kind: str) -> dict:
    """Хп и атака вида врага из data/enemies.json (числа настраивает симулятор, тесты не зашивают их)."""
    from app.engine import content
    return content.enemies_catalog()[kind]
