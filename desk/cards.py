"""What the user reads on Telegram. The lines about the change itself come from the desk, not from an agent."""

import datetime as dt
import re
import time
from html import escape, unescape

from actions import size
from core import REPORT
from plans import PLAN

ENDINGS = {
    "refused": "👌 You said no. Nothing was changed.",
    "expired": "⌛ This ran out. Nothing was changed.",
    "changed": "↪️ Something changed, so this question is closed.",
    "replaced": "↪️ This question is closed.",
    "interrupted": "⚠️ I was interrupted, and this was not done.",
    "stopped": "🛑 Stopped. Nothing was changed.",
    "over": "✅ This isn't needed any more, so the question is closed. Nothing was changed.",
}

ENDS = {"finished": "✅ {at} That's done.", "failed": "❌ {at} It didn't work out.", "stopped": "🛑 {at} Stopped.",
        "unanswered": "⌛ {at} It ran out without your answer.", "refused": "👌 {at} So I leave it as it is.", "answered": "✅ {at} I have the answer."}

WARNS = "⚠️"
Buttons = list[list[tuple[str, str]]]
CARD, MESSAGE = 4050, 3500   # letters. Telegram takes 4096 in one message
RESULT = 600                 # of what an app answered; the agent or Kaira gets all of it


def _line(text: str | None) -> str:
    """On one line, so nobody's text can imitate the lines of a card."""
    return " ".join((text or "").split())


def _text(text: str | None, limit: int) -> str:
    """For Telegram's HTML. It's cut before it's escaped, so nothing breaks."""
    text = text or ""
    return escape(text if size(text) <= limit else
                  text.encode("utf-16-le", "replace")[:2 * (limit - 1)].decode("utf-16-le", "ignore") + "…")


def _share(ask: dict, agent: str, questions: list[dict]) -> tuple[int, dict, list[dict]]:
    """The room for the result, and which texts are on the card: always whole ones. The others get their own messages, see
    `above`. It comes out the same in every state of the question, so a text that was on the card stays there."""
    left = CARD - 330 - 4 * size(agent) - sum(size(ask[k]) for k in ("title", "effect", "fallback", "details", "because"))
    room, on_card, answered = left - RESULT, {}, []

    def fits(*texts: str) -> bool:
        nonlocal room
        need = sum(size(_line(x)) for x in texts) + 30
        if need > room:
            return False
        room -= need
        return True

    news = [q for q in questions if q["answer"]][::-1]   # the newest first
    if news and fits(news[0]["text"], news[0]["answer"]):
        answered.append(news[0])
    for key in ("note", "why"):
        if ask[key] and fits(ask[key]):
            on_card[key] = _line(ask[key])
    answered += [q for q in news[1:] if fits(q["text"], q["answer"])]
    return max(100, min(RESULT, left)), on_card, answered[::-1]


def above(ask: dict, agent: str, questions: list[dict]) -> list[tuple[str, int, str, list[str]]]:
    """What doesn't fit on the card and wasn't sent yet: the table, row and column to mark, and the messages."""
    _, on_card, answered = _share(ask, agent, questions)
    title, missing = f"“{escape(ask['title'])}”", []
    for key, head in (("note", f"ℹ️ About {title}:"), ("why", f"💬 <b>{escape(agent)}</b> says why, about {title}:")):
        if ask[key] and key not in on_card and not ask[f"{key}_sent"]:
            missing.append(("asks", ask["id"], f"{key}_sent", in_messages(head, ask[key])))
    for q in questions:
        if q["answer"] and q not in answered and not q["sent"]:
            head = f"💬 <b>{escape(agent)}</b>, about your question “{_text(q['text'], 400)}”:"
            missing.append(("questions", q["id"], "sent", in_messages(head, q["answer"])))
    return missing


def _steps(ask: dict, steps: list[dict], most: int) -> list[str]:
    """A plan, step by step. As soon as it has begun, with how each one went."""
    if not steps:
        return [escape(line) for line in ask["details"].splitlines()]
    marks = {"done": "✅", "failed": "❌", "unknown": "⚠️", "skipped": "⏭", "stopped": "▫️", "doing": "⏳", "asking": "🔎", "todo": "▫️"}
    words = {"skipped": "left out", "stopped": "not begun", "doing": "happens now", "asking": "I look whether it's needed"}
    lines = []
    for s in steps:
        said = ": ".join(t for t in (words.get(s["state"]), s["result"] if s["state"] not in ("doing", "todo") else "") if t)
        lines.append(f"{marks[s['state']]} {s['n']}. {escape(s['title'][:1].upper() + s['title'][1:])}"
                     + (f"\n    <i>{_text(_line(said), max(60, most // len(steps)))}</i>" if said else ""))
    return lines


def ask_card(ask: dict, agent: str, questions: list[dict], steps: list[dict] = ()) -> tuple[str, Buttons]:
    """The text (Telegram's HTML) and the buttons of a question, as things stand now. Nothing on it is
    cut, except the result."""
    room, on_card, answered = _share(ask, agent, questions)
    plan = ask["action"] == PLAN
    lines = [f"<b>{escape(agent)}'s plan</b>" if plan else f"<b>{escape(ask['head'] or agent + ' wants to ' + ask['title'])}</b>"]
    if "note" in on_card:
        lines.append(f"<i>{escape(on_card['note'].replace(f'{WARNS} {agent}: ', f'{WARNS} ', 1))}</i>")
    if plan:
        lines += ["", *_steps(ask, steps, room), "", *([f"<b>When:</b> {escape(ask['effect'])}"] if ask["effect"] else []),
                  *([f"<b>If a step goes wrong:</b> {escape(ask['fallback'])}"] if not steps else [])]
    elif ask["head"]:
        lines += ["", escape(ask["effect"])]
    else:
        lines += ["", f"<b>Effect:</b> {escape(ask['effect'])}", f"<b>If it goes wrong:</b> {escape(ask['fallback'])}"]
    if ask["details"] and not plan:
        lines.append(f"<blockquote>{escape(ask['details'])}</blockquote>")
    if ask["why"]:
        lines.append(f"<b>{escape(agent)} says why:</b> " +
                     (escape(on_card["why"]) if "why" in on_card else "<i>see the message above.</i>"))
    if ask["because"]:
        lines.append(f"📝 <i>{escape(agent)} remembers: {escape(_line(ask['because']))}</i>")
    if ask["always"] == 2:
        lines.append("📝 <i>You allowed this once and for all, so I don't ask.</i>")
    for q in answered:
        lines += ["", f"<b>You asked:</b> {escape(_line(q['text']))}", f"<b>{escape(agent)}:</b> {escape(_line(q['answer']))}"]
    if any(q["answer"] and q not in answered for q in questions):
        lines += ["", "<i>The answer to your question is in a message above.</i>"]
    if any(not q["answer"] for q in questions):
        lines += ["", f"<b>{escape(agent)}:</b> I am looking into it…"]
    result = _text(_line(ask["result"]), room)
    lines.append("")
    state, buttons = ask["state"], []

    def button(label: str, verb: str, token: str) -> tuple[str, str]:
        return label, f"{verb}:{token}:{ask['fingerprint'][:8]}"

    if state == "waiting":
        until = dt.datetime.fromtimestamp(ask["expires"])
        lines.append(f"Open until {until:%H:%M}" + ("" if until.date() == dt.date.today() else f" on {until:%d %B}") + ".")
        if ask["sure"]:
            lines.append("<b>⚠️ This one is risky. Really do it?</b>")
            buttons = [[button("Yes, really do it", "sure", ask["sure"]), button(ask["no"], "no", ask["token"])]]
        else:
            buttons = [[button(ask["yes"], "yes", ask["token"]), button(ask["no"], "no", ask["token"])],
                       *([[button("Always allow", "always", ask["token"])]] if ask["always"] else []),
                       [button("Change it or ask", "more", ask["token"])]]
    elif state == "approved" and (ask["begins"] or 0) > time.time():
        lines.append(f"👍 You said yes. {escape(ask['effect'][:1].upper() + ask['effect'][1:])}.")
        buttons = [[button("No, leave it", "no", ask["token"])]]
    elif state in ("approved", "doing"):
        lines.append("⏳ Doing it now…" if ask["always"] >= 2 else f"👍 {ask['yes']}. Doing it now…" if ask["head"] else "👍 You said yes. Doing it now…")
    elif plan and state in ("done", "failed", "unknown"):
        lines.append({"done": "✅ The plan is done.", "failed": "❌ The plan stopped here.", "unknown": "⚠️ Please have a look."}[state])
    elif state == "done":
        lines.append(f"✅ {result}")
    elif state == "failed":
        lines.append(f"❌ It didn't work. {result}")
    elif state == "unknown":
        lines.append(f"⚠️ {result}")
    elif ask["head"] and state in ("refused", "expired"):
        lines.append(f"👌 {ask['no']}." if state == "refused" else f"⌛ There was no answer, so: {ask['no'][:1].lower() + ask['no'][1:]}.")
    else:
        lines.append(ENDINGS[state])
        if state == "expired":
            buttons = [[button("Ask me again", "again", ask["token"])]]
    if ask["always"] == 2:
        buttons = [[button("Ask me next time", "next", ask["token"])]]
    elif ask["always"] == 3:
        lines.append("📝 <i>I'll ask you again next time.</i>")
    return "\n".join(lines), buttons


def moved_card(ask: dict, agent: str) -> str:
    return f"{escape(agent)} wants to {escape(ask['title'])}\n⬇️ Answered below."


def in_messages(head: str, text: str) -> list[str]:
    """A text of any length, as one or more messages. It's parted between two lines or words if that's possible."""
    parts, text = [], (text or "").strip()
    while size(text) > MESSAGE:
        most = text.encode("utf-16-le", "replace")[:2 * MESSAGE].decode("utf-16-le", "ignore")
        end = next((i for i in (most.rfind("\n"), most.rfind(" ")) if i > len(most) // 2), len(most))
        parts.append(most[:end].rstrip())
        text = text[end:].lstrip()
    parts.append(text)
    return [(f"{head}\n" if i == 0 else "") + escape(p) for i, p in enumerate(parts)]


def memory_card(line: dict, agent: str, before: list[str]) -> tuple[str, Buttons]:
    """One line that an agent keeps in mind or has forgotten, and the button that takes that back."""
    text, who = escape(line["text"]), escape(agent)
    if line["state"] == "undone":
        return f"📝 <s>{text}</s>\nI've forgotten that.", []
    if line["state"] == "replaced":
        return f"📝 <s>{text}</s>\nThere's a newer line instead of this.", []
    if line["state"] == "forgotten":
        return f"📝 {who} has forgotten: {text}", [[("Undo", f"undo:{line['token']}:")]]
    was = f"\n<i>Instead of: {escape(' '.join(before))}</i>" if before else ""
    return f"📝 {who} {'has learned' if line['kind'] == 'lesson' else 'keeps in mind'}: {text}{was}", [[("Undo", f"undo:{line['token']}:")]]


def live(job: dict, agent: str, course) -> str:
    """Kaira's own message about a job that she gave to an agent. It's kept up to date, so it shows how the job is going."""
    who = agent[0].lower() + agent[1:] if agent.startswith("The ") else agent
    if job["chain"]:
        head = f"I'm going on with this by myself, so I gave {who} one more job. I'll keep you posted right here."
    else:
        head = ("" if job["chat"] else f"Hey {job['greet']}".rstrip() + "! ") + f"I gave this to {who}. I'll keep you posted right here."
    top = [escape(head), f"<blockquote expandable>{escape(_line(job['text']))}</blockquote>"]
    steps = [f"{mark} {_hour(at)} {escape(_line(text))}" for at, mark, text in course.steps]
    changed = any(mark == "✅" for _, mark, _ in course.steps)
    how = "answered" if course.end == "finished" and not changed else course.end
    end = [ENDS[how].format(at=_hour(course.changed))] if course.end else ["", f"⏳ {escape(_line(course.now))}"]
    while steps and size(unescape(re.sub("<[^>]*>", "", "\n".join([*top, *steps, *end])))) > CARD:   # it has to stay one message
        steps.pop(0)
    return "\n".join([*top, *steps, *end])


def _hour(at: float) -> str:
    return f"{dt.datetime.fromtimestamp(at):%H:%M}"


def closing(job: dict) -> str:
    """If Kaira can't say it in her own words."""
    how = "That's done" if job["state"] == "finished" else "It didn't work out"
    return f"{how}: “{_line(job['text'])}” The details are above."


def job_end(job: dict) -> list[str]:
    if job["trouble"] and job["facts"]:   # one message: what is wrong, and then why
        return in_messages(f"{escape(job['facts'])}\n", job["answer"])
    if job["trouble"]:   # the user read the warning already, and Friday's words say what it's about
        return in_messages(f"🔎 <b>{escape(job['agent'])}</b> had a look:", job["answer"])
    mark = {"finished": "✅", "failed": "❌"}.get(job["state"], "ℹ️")
    if job["text"] == REPORT and job["state"] == "finished":
        return in_messages(f"📋 <b>{escape(job['agent'])}</b>'s weekly report:", job["answer"])
    return in_messages(f"{mark} <b>{escape(job['agent'])}</b>, about “{_text(job['text'], 400)}”:", job["answer"])


def job_list(overview: dict) -> str:
    words = {"queued": "in line", "running": "being worked on", "waiting": "waiting for your answer",
             "finished": "finished", "failed": "failed", "stopped": "stopped", "unanswered": "not answered in time"}
    lines = ["🛑 Friday is stopped. Send /go to let it work again.", ""] if overview["hold"] else []
    for job in overview["jobs"][:8]:
        lines.append(f"• <b>{escape(job['agent'])}</b>: {_text(job['text'], 300)}\n   {words[job['state']]}")
    return "\n".join(lines) or "There are no jobs yet."
