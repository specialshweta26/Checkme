# Voice

## Voice input

The microphone button in the chat's message box (`apps/web/app/components/VoiceButton.tsx`) records up to two
minutes. Press it again to stop. The words appear in the message box, added to anything already typed, so the person
can read and fix them before sending. Nothing is sent on its own.

- API: `POST /api/voice/transcribe` (`apps/api/app/voice/routes.py`), multipart `audio` plus `seconds` and
  `language` (the browser's, as a hint). Formats: webm, ogg, mp4/m4a, mp3, wav, up to 8 MB.
- Model: `TRANSCRIBE_MODEL` (default `gpt-transcribe`; `gpt-4o-mini-transcribe` if the key doesn't have it) on the existing `OPENAI_API_KEY`. `VOICE_INPUT=false`
  hides the button.
- The audio isn't stored. Each recording counts toward usage as `transcribe:seconds` under chat. The daily cap
  (docs/ROLLOUT.md) and a limit of 20 recordings a minute apply.
- The desktop app shows it once its bundle declares microphone use (`__lumioDesktopCaps` includes `microphone`).

## Talking with an agent (28 Dec 2026)

With an empty message box the send button is a talk button. It opens one full screen (`apps/web/app/talk`), the same on a
phone, the web and the desktop app. What the person says goes into the open chat as a normal message with `spoken: true`,
so the agent, model, memory, tools and approvals are the chat's own; the answer follows `voice/spoken.py` (short, no
markdown) and is read aloud. A yes to a prepared action works as when typed.

**Turn by turn** (default; any model): the page notices when someone starts and stops talking, sends the recording to
`POST /api/voice/transcribe`, and plays the answer sentence by sentence. A clear voice or a tap interrupts it (only a tap
with the device's own voice, which isn't filtered out of the microphone).

**Live**: the browser talks to OpenAI's GPT-Live over WebRTC. It only holds the conversation: with client delegation it
hands every real request to the chat and speaks the agent's answer. `POST /api/voice/live` creates the session with the
user's own OpenAI key, which never reaches the browser. OpenAI lists $0.05 a minute active and $0.02 on standby (Dec
2026); the session goes on standby after 30 quiet seconds and closes on pause or exit.

| Service | Listens | Speaks | Whose key |
|---|---|---|---|
| This device | | the browser's voices, free | none |
| Lumio | `TRANSCRIBE_MODEL` | only with `VOICE_OUTPUT=true` | the server's; counts toward the user's daily limit |
| OpenAI | gpt-transcribe | its speech model until OpenAI ends them on 6 January 2027, then a realtime model that reads the text aloud (it may not match word for word) | the user's |
| Google Gemini | | Gemini TTS | the user's |
| xAI | Grok transcription | Grok voices | the user's |
| ElevenLabs | scribe_v2 | eleven_flash_v2_5, the account's voices | the user's |
| Deepgram | nova-3 | Aura 2 | the user's |
| Groq | whisper-large-v3-turbo | Orpheus (English) | the user's |

All of it can be set in **Models and keys → Images, video and voice** too. Keys are saved there like model keys: checked, encrypted, never shown again, and used only for their owner.
The choice is stored in `users.assistant_prefs["voice"]`. To add a service: a `Provider` with `voice=True`, a row in
`SERVICES`, and its request in `voice/speech.py`. Recordings and spoken audio aren't stored.
