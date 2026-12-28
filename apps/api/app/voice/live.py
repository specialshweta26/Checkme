"""Live voice (docs/VOICE.md): the browser talks to OpenAI's GPT-Live over WebRTC, on the user's own OpenAI key.

GPT-Live only holds the conversation. Anything that needs knowing or doing is handed to the user's agent ("client
delegation"): the browser sends the words to the chat as a normal message, and the agent's answer is spoken. So the agent,
its model, memory, tools and approvals are the same as in the chat. The key stays here; the browser gets one session.
"""

from __future__ import annotations

from typing import Any

from app.config import get_settings
from app.voice.speech import _send

URL = "https://api.openai.com/v1/live/sessions"
# (id, name, language and accent) from OpenAI's voice table; the first is their default.
VOICES = (
    ("marin", "Marin", "English"), ("gleam", "Gleam", "English, North American"), ("meridian", "Meridian", "English, North American"),
    ("aabha", "Aabha", "English, Indian"), ("halo", "Halo", "English, British"), ("vesper", "Vesper", "English, British"),
    ("pearl", "Pearl", "English, Australian"), ("ripple", "Ripple", "English, Australian"), ("willow", "Willow", "English, Irish"),
    ("nira", "Nira", "Hindi"), ("luciernaga", "Luciérnaga", "Spanish, Mexican"), ("destello", "Destello", "Spanish, Mexican"),
    ("senda", "Senda", "Spanish, Spain"), ("bossa", "Bossa", "Portuguese, Brazilian"), ("tempo", "Tempo", "Portuguese, Brazilian"),
    ("brise", "Brise", "French"), ("nuri", "Nuri", "German"), ("yomna", "Yomna", "Arabic, Egyptian"), ("nader", "Nader", "Arabic, Egyptian"),
    ("harema", "Harema", "Japanese"), ("noeul", "Noeul", "Korean"), ("bailin", "Bailin", "Mandarin Chinese"), ("yaz", "Yaz", "Turkish"),
)  # fmt: skip
VOICE_IDS = {v[0] for v in VOICES}
HISTORY = 8
IDLE_S = 30  # quiet this long: standby, at the lower rate


def instructions(agent_name: str, who: str) -> str:
    return (
        f"You are the voice of {agent_name}, {who} in Lumio. Speak naturally and briefly, in the language the user speaks.\n"
        "Greetings and small talk you answer yourself. Delegate everything else: any question about facts, people, work, mail, "
        "calendar, files or data, and any request to do something, including follow-ups such as 'yes, send it'. Pass on what the "
        "user said; don't ask them to repeat details the backend can find.\n"
        "Never state a fact, a number or that something is done unless it came back from the backend. While it works, say so in a "
        "few words once and then wait quietly. When the backend asks for the user's go-ahead, ask the user and delegate their answer."
    )


def history(messages: list[tuple[str, str]]) -> list[dict[str, Any]]:
    out = []
    for role, text in messages[-HISTORY:]:
        if text.strip():
            kind = "output_text" if role == "assistant" else "input_text"
            out.append({"type": "message", "role": role, "content": [{"type": kind, "text": text.strip()[:1200]}]})
    return out


def session(agent_name: str, who: str, voice: str, messages: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "model": get_settings().voice_live_model,
        "instructions": instructions(agent_name, who),
        "input": history(messages),
        "audio": {"output": {"voice": voice if voice in VOICE_IDS else VOICES[0][0]}},
        "delegation": {"type": "client"},
        "wake_policy": {"type": "speech"},
        "idle_timeout_s": IDLE_S,
    }


async def start(key: str, sdp: str, config: dict[str, Any]) -> str:
    """The answer to the browser's offer. Raises SpeechError."""
    from app.voice.speech import SpeechError

    resp = await _send("OpenAI", "POST", URL, headers={"Authorization": f"Bearer {key}"},
                       json={"session": config, "transport": {"type": "webrtc", "sdp": sdp}})  # fmt: skip
    answer = ((resp.json().get("transport") or {}).get("sdp")) or ""
    if not answer:
        raise SpeechError("OpenAI didn't start the live conversation. Try again.")
    return answer
