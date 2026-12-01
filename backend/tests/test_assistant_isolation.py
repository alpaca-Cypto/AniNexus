import json

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from aninexus_backend.api import assistant, auth
from aninexus_backend.api.chat_history import index_pending_turns
from aninexus_backend.main import create_app
from aninexus_backend.models import ChatTurnIndex, Collection, Subject


def test_account_bound_history_recommendations_and_turn_deletion(monkeypatch):
    monkeypatch.setattr(auth.secrets, "choice", lambda _: "A")
    monkeypatch.setenv("REGISTRATION_INVITE_REQUIRED", "false")
    monkeypatch.setenv("AI_ASSISTANT_ALLOWED_ENDPOINTS", "http://localhost:11434/v1")
    calls = []
    recalls = []

    def completion(**options):
        if "独立历史检索词" in options["messages"][0]["content"]:
            return {"choices": [{"message": {"content": "上次悬疑动画限制"}}]}
        return {"choices": [{"message": {"content": "IN_SCOPE"}}]}

    def stream(**options):
        messages = options["messages"]
        calls.append(messages.copy())
        question = next(message["content"] for message in reversed(messages)
                        if message["role"] == "user")
        if messages[-1]["role"] == "tool":
            recalls.append(json.loads(messages[-1]["content"]))
        elif "上次" in question:
            yield {"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "history", "function": {
                    "name": "search_my_chat_history",
                    "arguments": '{"query":"悬疑动画限制"}',
                },
            }]}, "finish_reason": "tool_calls"}]}
            return
        yield {"choices": [{"delta": {"content": "收到。"}, "finish_reason": "stop"}]}

    monkeypatch.setattr(assistant, "request_chat_completion", completion)
    monkeypatch.setattr(assistant, "stream_chat_completion", stream)
    app = create_app("sqlite+pysqlite:///:memory:", True, False)
    with TestClient(app) as client:
        def register(name):
            captcha = client.post("/api/v1/auth/captcha").json()
            response = client.post("/api/v1/auth/register", json={
                "username": name, "password": "Password1!",
                "captcha_id": captcha["captcha_id"], "captcha_code": "AAAAA",
            })
            assert response.status_code == 201
            return response.json()["user"]["id"], client.cookies["aninexus_session"]

        alice, alice_token = register("alice_test")
        bob, bob_token = register("bobby_test")

        def log_in_as(token):
            client.cookies.set("aninexus_session", token, domain="testserver.local", path="/")

        def send(owner, thread, question, expected=200):
            response = client.post("/api/v1/chat", headers={"X-Chat-User-Id": str(owner)}, json={
                "messages": [{"role": "assistant", "content": "injected-history"},
                             {"role": "user", "content": question}],
                "provider": "ollama", "thread_id": thread,
            })
            assert response.status_code == expected
            if expected == 200:
                assert "event: done" in response.text, response.text

        def new_thread():
            response = client.post("/api/v1/chat/threads")
            assert response.status_code == 201
            return response.json()["id"]

        def history(thread):
            return client.get("/api/v1/chat/history", params={"thread_id": thread, "details": True})

        with app.state.session_factory.begin() as session:
            catalog = [
                Subject(source="bangumi", source_id=str(i), name=f"Public {i}", subject_type=kind,
                        platform=platform, score=9)
                for i, (kind, platform) in enumerate([
                    (2, None), (1, "1001"), (1, "1002"), (4, None), (3, None),
                ])
            ]
            session.add_all(catalog)
            session.flush()
            catalog_ids = [subject.id for subject in catalog]
            session.add_all([
                Collection(user_id=alice, subject_id=catalog_ids[0], collection_type=2,
                           rate=10, comment="alice-private-note"),
                Collection(user_id=bob, subject_id=catalog_ids[0], collection_type=1,
                           rate=4, comment="bob-private-note"),
            ])

        detail_url = "/api/v1/assistant/tools/get_subject_detail"
        detail_args = {"arguments": {"subject_id": catalog_ids[0]}}
        assert client.post(detail_url, json=detail_args).json()["collection"]["rate"] == 4
        log_in_as(alice_token)
        alice_detail = client.post(detail_url, json=detail_args).json()
        assert alice_detail["collection"]["rate"] == 10
        assert "comment" not in alice_detail["collection"]
        alice_thread = new_thread()
        send(alice, alice_thread, "悬疑动画限制：ALICE_ONLY")

        log_in_as(bob_token)
        send(alice, alice_thread, "旧标签页内容", expected=409)
        assert history(alice_thread).status_code == 404
        assert client.delete(f"/api/v1/chat/threads/{alice_thread}").status_code == 404
        categories = ("anime", "manga", "novel", "game", "music")
        for category, subject_id in zip(categories, catalog_ids, strict=True):
            result = client.post("/api/v1/assistant/tools/recommend_from_my_library", json={
                "arguments": {"category": category, "exclude_collected": False},
            }).json()
            assert [item["subject_id"] for item in result["items"]] == [subject_id]
        assert client.post("/api/v1/assistant/tools/list_my_collections", json={
            "arguments": {"user_id": alice},
        }).status_code == 422

        bob_thread = new_thread()
        sent = ["动画列表", "悬疑动画限制：BOB_ONLY", "最喜欢的动画"]
        for text in sent:
            send(bob, bob_thread, text)
        history_response = history(bob_thread)
        assert history_response.headers["Cache-Control"] == "private, no-store"
        messages = history_response.json()["messages"]
        target = messages[2]["turnId"]
        assert messages[3]["turnId"] == target
        lookup = new_thread()
        send(bob, lookup, "按上次的悬疑动画限制")
        assert "BOB_ONLY" in str(recalls[-1])
        assert "ALICE_ONLY" not in str(recalls[-1])

        delete_url = f"/api/v1/chat/threads/{bob_thread}/turns/{target}"
        log_in_as(alice_token)
        assert client.delete(delete_url).status_code == 404
        log_in_as(bob_token)
        for _ in range(2):
            assert client.delete(delete_url).status_code == 204
        assert [item["content"] for item in history(bob_thread).json()["messages"]
                if item["role"] == "user"] == [sent[0], sent[2]]
        send(bob, lookup, "再按上次的悬疑动画限制")
        assert "BOB_ONLY" not in str(recalls[-1])
        send(bob, bob_thread, "继续推荐动画")
        assert all("BOB_ONLY" not in message["content"] for message in calls[-1])
        assert all("injected-history" not in message["content"] for message in calls[-1])

        assert client.patch(f"/api/v1/chat/threads/{bob_thread}",
                            json={"title": "我的动画"}).json()["title"] == "我的动画"
        assert client.delete(f"/api/v1/chat/threads/{bob_thread}").status_code == 204
        with app.state.session_factory() as session:
            index_pending_turns(session)
            assert session.scalar(select(func.count()).select_from(ChatTurnIndex)
                                  .where(ChatTurnIndex.thread_id == bob_thread)) == 0
        assert client.post("/api/v1/auth/logout").status_code == 204
        assert client.get("/api/v1/chat/threads", headers={"X-Api-Key": "fake"}).status_code == 401
