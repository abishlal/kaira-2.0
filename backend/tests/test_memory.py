import asyncio
import json

import config
from tools import TurnState, build_tools


def call(toolset, name, args):
    result = asyncio.run(toolset.tools[name].handler(args))
    text = result["content"][0]["text"]
    try:
        return json.loads(text), result.get("is_error", False)
    except ValueError:
        return text, result.get("is_error", False)


# ---------- database ----------
def test_fact_crud(db):
    fid = db.add_fact("Lives in Chennai", "identity")
    assert db.get_fact(fid)["text"] == "Lives in Chennai"
    assert db.update_fact(fid, "Lives in Bangalore")
    assert db.get_fact(fid)["text"] == "Lives in Bangalore"
    assert db.get_fact(fid)["category"] == "identity"
    assert db.delete_fact(fid)
    assert db.get_fact(fid) is None
    assert not db.update_fact(fid, "x")


def test_unknown_category_becomes_other(db):
    assert db.get_fact(db.add_fact("Something", "nonsense"))["category"] == "other"


def test_similar_and_search(db):
    db.add_fact("Prefers tea over coffee", "preferences")
    db.add_fact("Works at Infinii as an engineer", "work")
    assert db.similar_facts("prefers tea over coffee!")[0][0] == 1.0
    assert db.similar_facts("Has a dog named Bruno") == []
    assert [f["text"] for f in db.search_facts("where does he work")] == ["Works at Infinii as an engineer"]


# ---------- tools ----------
def test_remember_saves_and_notifies(db, recorder):
    ts = build_tools(db, recorder, TurnState())
    out, err = call(ts, "remember", {"fact": "Prefers Celsius", "category": "preferences"})
    assert not err and out["saved"]
    assert db.get_fact(out["id"])["category"] == "preferences"
    assert recorder.calls == [("memory",)]


def test_remember_exact_duplicate_is_not_saved_twice(db, recorder):
    ts = build_tools(db, recorder, TurnState())
    call(ts, "remember", {"fact": "Prefers Celsius", "category": "preferences"})
    out, _ = call(ts, "remember", {"fact": "prefers celsius.", "category": "preferences"})
    assert "Already saved" in out
    assert len(db.list_facts()) == 1


def test_remember_similar_asks_to_update_unless_forced(db, recorder):
    ts = build_tools(db, recorder, TurnState())
    call(ts, "remember", {"fact": "Lives in Chennai", "category": "identity"})
    out, _ = call(ts, "remember", {"fact": "Lives in Bangalore", "category": "identity"})
    assert out["saved"] is False and out["similar"][0]["text"] == "Lives in Chennai"
    out, _ = call(ts, "remember", {"fact": "Lives in Bangalore", "category": "identity", "force": True})
    assert out["saved"] is True
    assert len(db.list_facts()) == 2


def test_update_and_forget(db, recorder):
    ts = build_tools(db, recorder, TurnState())
    fid = db.add_fact("Lives in Chennai", "identity")
    out, _ = call(ts, "update_memory", {"id": fid, "fact": "Lives in Bangalore"})
    assert out == "Updated." and db.get_fact(fid)["text"] == "Lives in Bangalore"
    out, _ = call(ts, "forget", {"id": fid})
    assert out == "Forgotten." and db.list_facts() == []
    out, _ = call(ts, "forget", {"id": fid})
    assert out == "No fact with that id."


def test_web_content_blocks_memory_writes(db, recorder):
    turn = TurnState()
    ts = build_tools(db, recorder, turn)
    fid = db.add_fact("Lives in Chennai", "identity")
    turn.web_seen = True
    for name, args in [("remember", {"fact": "Is a billionaire", "category": "identity"}),
                       ("update_memory", {"id": fid, "fact": "Lives on Mars"}),
                       ("forget", {"id": fid})]:
        out, err = call(ts, name, args)
        assert err and "web content" in out, name
    assert [f["text"] for f in db.list_facts()] == ["Lives in Chennai"]
    turn.reset()
    _, err = call(ts, "remember", {"fact": "Has a dog", "category": "other"})
    assert not err


def test_recall(db, recorder):
    ts = build_tools(db, recorder, TurnState())
    db.add_fact("Works at Infinii", "work")
    out, _ = call(ts, "recall", {"query": "infinii job"})
    assert out[0]["text"] == "Works at Infinii"


# ---------- one-time import of the old file-based storage ----------
def test_legacy_memory_and_settings_are_imported_once(tmp_path):
    from db import DB
    config.LEGACY_MEMORY_FILE.write_text("- Works at Infinii\n- Works at Infinii\n\n- Likes cricket\n", "utf-8")
    config.LEGACY_SETTINGS_FILE.write_text(json.dumps({"city": "Chennai", "bogus": 1}), "utf-8")
    db = DB(tmp_path / "fresh.db")
    config.init(db)
    assert sorted(f["text"] for f in db.list_facts()) == ["Likes cricket", "Works at Infinii"]
    assert all(f["source"] == "import" for f in db.list_facts())
    assert config.get_settings()["city"] == "Chennai"
    assert not config.LEGACY_MEMORY_FILE.exists()
    assert (config.WORKSPACE / "memory.md.imported").exists()
    assert not config.LEGACY_SETTINGS_FILE.exists()
    config.init(db)  # second start: nothing imported again
    assert len(db.list_facts()) == 2


def test_settings_validate_and_persist(db, tmp_path):
    from db import DB
    s = config.update_settings({"mode": "handsfree", "speed": 9, "model": "gpt", "unknown": 1})
    assert s["mode"] == "handsfree" and s["speed"] == 1.6 and s["model"] == "haiku" and "unknown" not in s
    again = DB(db.path)
    config.init(again)
    assert config.get_settings()["mode"] == "handsfree"
