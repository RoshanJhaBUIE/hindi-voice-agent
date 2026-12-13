# Hindi voice receptionist (generic demo)

Stack: Pipecat + Sarvam STT (saaras:v3) + Sarvam TTS (bulbul:v4-flash) + gpt-4.1-mini.
One engine. Each shop = folder in `shops/` (`shop.toml` + `catalog.csv`).

## Run
1. Copy `.env.example` to `.env`. Add `SARVAM_API_KEY` and `OPENAI_API_KEY`.
2. Windows: `set PYTHONUTF8=1` (the runner banner crashes on cp1252).
3. `uv run python bot.py`, open http://localhost:7860/client/, allow the microphone, talk.
4. Other shop: `SHOP=sample_hardware`.

## New shop
Copy a folder in `shops/`, edit `shop.toml` and `catalog.csv` (tags in Hindi and English).

## Output
- WhatsApp: dry run (log only) until `WHATSAPP_TOKEN` + `WHATSAPP_PHONE_NUMBER_ID` are set.
- Visits and messages: `data/requests.jsonl`.

## Test
`uv run pytest` (offline: catalogue search, tools, phone check).

## Not done yet
Phone line (Exotel/Twilio transport), owner transfer, calendar, dashboard, WhatsApp template approval.
Voice quality and latency are untested until keys are added.
