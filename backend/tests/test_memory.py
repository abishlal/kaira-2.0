"""Her small memory, the length of the conversation, the settings, and databases of the older Kaira."""

import asyncio
import json
import sqlite3

import pytest

import config
from brain import Brain
from db import DB
from tools import MAX_FACT_CHARS, MAX_FACTS, TurnState, build_tools


def call(toolset, name, args):
    result = asyncio.run(toolset.tools[name].handler(args))
    text = result["content"][0]["text"]
    try:
        return json.loads(text), result.get("is_error", False)
    except ValueError:
        return text, result.get("is_error", False)


@pytest.fixture
def ts(db, recorder):
    return build_tools(db, recorder, TurnState())


def texts(db):
    return [f["text"] for f in db.list_facts()]


# ---------- remember and forget ----------
def test_something_new_is_kept_and_shown(db, recorder, ts):
    assert call(ts, "remember", {"fact": "  Likes  filter coffee "}) == ("Saved as #1.", False)
    assert texts(db) == ["Likes filter coffee"] and recorder.calls == [("memory",)]


def test_there_is_room_for_60_lines_and_she_never_throws_one_away(db, ts):
    words = ("tea rain chess Goa Bruno cricket jazz mangoes trains Anu poems maths dosa kites Kochi robots yoga Diwali "
             "saffron violins elephants football lakes puzzles origami monsoons bicycles astronomy pickles sunsets "
             "peacocks thunder guitars photos marbles jasmine ghosts bridges popcorn mountains whales comics lanterns squash velvet "
             "tigers rockets honey umbrellas magnets owls ferries biryani clouds juggling tortoises maps snow fireflies kabaddi").split()
    assert len(set(words)) == MAX_FACTS == 60
    for w in words:
        db.add_fact(f"{w} {w[::-1]} {w}")
    out, err = call(ts, "remember", {"fact": "Works as an engineer in Chennai"})
    assert err and "full, with 60 lines" in out and "ask if it may go" in out and len(texts(db)) == 60
    assert call(ts, "remember", {"fact": "Works as an engineer in Chennai", "instead_of": 3}) == ("Saved as #3.", False)
    assert len(texts(db)) == 60 and texts(db)[2] == "Works as an engineer in Chennai"
    # A correction needs no room.
    assert call(ts, "remember", {"fact": "Works as an engineer in Kochi"})[0]["you_have"] == ["#3 Works as an engineer in Chennai"]
    assert call(ts, "remember", {"fact": "Works as an engineer in Kochi", "instead_of": 3}) == ("Saved as #3.", False)
    assert len(texts(db)) == 60 and texts(db)[2] == "Works as an engineer in Kochi"
    call(ts, "forget", {"number": 1})
    assert call(ts, "remember", {"fact": "Plays the flute on Sunday evenings", "instead_of": 0})[0].startswith("Saved as #")
    assert len(texts(db)) == 60


def test_one_line_has_160_letters_at_most(db, ts):
    assert MAX_FACT_CHARS == 160
    out, err = call(ts, "remember", {"fact": "x " * 80 + "y"})
    assert err and "too long" in out and texts(db) == []
    assert call(ts, "remember", {"fact": "x " * 79 + "yz"}) == ("Saved as #1.", False)
    assert call(ts, "remember", {"fact": "  "})[1]


def test_what_she_knows_already_is_not_kept_twice(db, ts):
    call(ts, "remember", {"fact": "Likes filter coffee"})
    for again in ("likes filter coffee.", "Likes filter coffees"):
        out, err = call(ts, "remember", {"fact": again})
        assert not err and "know that already, as #1" in out
    assert call(ts, "remember", {"fact": "Likes filter coffee!", "instead_of": 0})[0].startswith("You know that already")
    assert texts(db) == ["Likes filter coffee"]


def test_a_change_takes_the_place_of_the_old_line(db, ts):
    call(ts, "remember", {"fact": "Lives in Chennai"})
    out, err = call(ts, "remember", {"fact": "Lives in Kochi"})
    assert not err and out["saved"] is False and out["you_have"] == ["#1 Lives in Chennai"] and "instead_of" in out["next"]
    assert call(ts, "remember", {"fact": "Lives in Kochi", "instead_of": 1}) == ("Saved as #1.", False) and texts(db) == ["Lives in Kochi"]
    assert call(ts, "remember", {"fact": "Lives in Kolkata", "instead_of": 0}) == ("Saved as #2.", False) and len(texts(db)) == 2
    assert call(ts, "remember", {"fact": "Lives on a boat", "instead_of": 9})[1] and len(texts(db)) == 2


def test_a_correction_in_the_same_chat_does_not_leave_the_wrong_line(db, ts):
    """She may say at once that both are true, without having seen what she wrote before."""
    assert call(ts, "remember", {"fact": "Has a dog called Bruno"})[0] == "Saved as #1."
    out, _ = call(ts, "remember", {"fact": "Has a dog called Bruce, not Bruno", "instead_of": 0})
    assert out["saved"] is False and out["you_have"] == ["#1 Has a dog called Bruno"]
    call(ts, "remember", {"fact": "Has a dog called Bruce", "instead_of": 1})
    assert texts(db) == ["Has a dog called Bruce"]
    assert call(ts, "remember", {"fact": "Has a dog called Bella", "instead_of": 0})[0] == "Saved as #2."   # now she has seen it


def test_many_lines_that_are_close_need_only_one_look(db, ts):
    """One at a time, a well-filled memory took more steps than an answer has, and the new line was lost."""
    pets = [f"Has a cat called {name}" for name in ("Mimi", "Tom", "Ginger", "Luna", "Simba", "Pepper")]
    for pet in pets:
        db.add_fact(pet)
    out, err = call(ts, "remember", {"fact": "Has a cat called Oscar"})
    assert not err and sorted(out["you_have"]) == [f"#{i} {pet}" for i, pet in enumerate(pets, 1)] and texts(db) == pets
    assert call(ts, "remember", {"fact": "Has a cat called Oscar", "instead_of": 0}) == ("Saved as #7.", False)


def test_a_name_with_one_other_letter_can_be_corrected(db, ts):
    call(ts, "remember", {"fact": "Has a sister called Anu"})
    assert "instead_of=1" in call(ts, "remember", {"fact": "Has a sister called Anuj"})[0]
    assert call(ts, "remember", {"fact": "Has a sister called Anuj", "instead_of": 1})[0] == "Saved as #1." and "Anuj" in texts(db)[0]


@pytest.mark.parametrize("secret", [
    "My password is sunshine", "Wifi passphrase: blue whale", "The PIN is 4821", "My pin number is 48 21", "The door code is 1234",
    "The code for the gate at home is 9911", "Card 4111 1111 1111 1111", "Card 4111111111111111", "ghp_" + "a" * 36,
    "sk-ant-" + "b" * 30, "The API key is 77x", "Uses a1b2c3d4e5f6a7b8c9d0 for login", "123e4567-e89b-12d3-a456-426614174000"])
def test_passwords_keys_codes_and_card_numbers_are_refused(db, ts, secret):
    out, err = call(ts, "remember", {"fact": secret})
    assert err and "password" in out and texts(db) == []


@pytest.mark.parametrize("fine", ["Phone number is 98400 12345", "Lives at pin code 600001", "Often forgets passwords", "Born in 1994",
                                  "Uses a password manager", "Writes code for a living", "Has a 12-year-old brother"])
def test_harmless_things_are_not_taken_for_a_password(db, ts, fine):
    assert call(ts, "remember", {"fact": fine}) == ("Saved as #1.", False)


def test_only_the_users_own_words_change_it(db, recorder):
    turn = TurnState()
    ts = build_tools(db, recorder, turn)
    db.add_fact("Lives in Chennai")
    for read in ({"friday_seen": True}, {"forwarded": True}):
        turn.reset(**read)
        for name, args in (("remember", {"fact": "Is a billionaire"}), ("remember", {"fact": "Lives on Mars", "instead_of": 1}),
                           ("forget", {"number": 1})):
            out, err = call(ts, name, args)
            assert err and "own words" in out
    assert texts(db) == ["Lives in Chennai"] and recorder.calls == []
    turn.reset()
    assert call(ts, "forget", {"number": 1}) == ("#1 is gone.", False) and texts(db) == []
    assert call(ts, "forget", {"number": 1})[1]


# ---------- the conversation ----------
def test_only_the_last_200_lines_are_kept(db):
    for i in range(200):
        db.add_message("user", f"line {i}")
    assert len(db.recent_messages(500)) == 200
    db.add_message("assistant", "line 200")
    left = [m["text"] for m in db.recent_messages(500)]
    assert len(left) == 200 and left[0] == "line 1" and left[-1] == "line 200" and len(db.recent_messages()) == 40


def test_after_a_restart_she_knows_the_last_20_exchanges(db, recorder):
    for i in range(25):
        db.add_message("user", f"question {i}.")
        db.add_message("assistant", f"answer {i}." + "x" * 400)
    turn = TurnState()
    brain = Brain(build_tools(db, recorder, turn), db, turn)
    talk = brain._system_prompt(include_recent=True).split("## Earlier in this conversation")[1].split("\n\n")[1].split("\n")
    assert len(talk) == 40 and talk[0] == "User: question 5." and talk[-1].startswith("Kaira: answer 24.")
    assert max(map(len, talk)) == len("Kaira: ") + 300
    assert "question" not in brain._system_prompt(include_recent=False)


# ---------- settings ----------
def test_settings_validate_and_persist(db):
    s = config.update_settings({"user_name": " Sam ", "speed": 9, "barge_in": 0, "city": "Chennai", "model": "opus"})
    assert s == {"user_name": "Sam", "speed": 1.6, "barge_in": False, "voice": config.DEFAULTS["voice"]}
    config.init(DB(db.path))
    assert config.get_settings() == s


# ---------- a database of the older Kaira ----------
OLD = """
CREATE TABLE messages (id INTEGER PRIMARY KEY, ts REAL NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL, private INTEGER NOT NULL DEFAULT 0);
CREATE TABLE reminders (id INTEGER PRIMARY KEY, created REAL NOT NULL, text TEXT NOT NULL, due TEXT, done INTEGER NOT NULL DEFAULT 0,
                        notified INTEGER NOT NULL DEFAULT 0, repeat TEXT, scheduled TEXT);
CREATE TABLE facts (id INTEGER PRIMARY KEY, text TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'other',
                    source TEXT NOT NULL DEFAULT 'conversation', created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
CREATE VIRTUAL TABLE notes_search USING fts5(text, tokenize = 'porter unicode61');
CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO reminders (created, text, due) VALUES (1, 'Call Mom', '2026-12-31T19:00');
INSERT INTO notes (text, created, updated) VALUES ('The plumber charges 800', 1, 1);
INSERT INTO facts (text, category, created, updated) VALUES ('Works at Infinii', 'work', 1, 1);
INSERT INTO messages (ts, role, text, private) VALUES (1, 'user', 'Hello', 0), (2, 'assistant', 'Anna wrote to you.', 1);
INSERT INTO kv VALUES ('settings', '{"city": "Chennai", "speed": 1.2, "model": "opus", "briefing_time": "07:00"}');
"""


def test_an_old_database_works_and_keeps_what_the_old_kaira_needs(tmp_path, recorder):
    sqlite3.connect(tmp_path / "old.db").executescript(OLD)
    db = DB(tmp_path / "old.db")
    config.init(db)
    assert texts(db) == ["Works at Infinii"] and [m["text"] for m in db.recent_messages()] == ["Hello"]   # no old mail
    assert config.get_settings()["speed"] == 1.2
    config.update_settings({"speed": 1.0})
    call(build_tools(db, recorder, TurnState()), "remember", {"fact": "Likes cricket"})
    raw = sqlite3.connect(tmp_path / "old.db")   # the way back: everything is still there
    assert raw.execute("SELECT text, due FROM reminders").fetchall() == [("Call Mom", "2026-12-31T19:00")]
    assert raw.execute("SELECT text FROM notes").fetchall() == [("The plumber charges 800",)]
    assert raw.execute("SELECT text, category FROM facts").fetchall() == [("Works at Infinii", "work"), ("Likes cricket", "other")]
    assert json.loads(raw.execute("SELECT value FROM kv WHERE key='settings'").fetchone()[0])["city"] == "Chennai"
