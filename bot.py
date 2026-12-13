"""Hindi voice receptionist. Run: uv run python bot.py  (browser demo at http://localhost:7860)

Pick a shop with env SHOP=sample_lehenga | sample_hardware (a folder in shops/).
"""

import asyncio
import os

from dotenv import load_dotenv
from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import LLMRunFrame, TTSSpeakFrame
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.pipeline.pipeline import Pipeline
from pipecat.workers.runner import WorkerRunner
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.sarvam.stt import SarvamSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.transports.base_transport import BaseTransport, TransportParams
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams

from receptionist.prompt import (
    FILLER,
    GOODBYE_IDLE,
    GOODBYE_LIMIT,
    IDLE_PROMPT,
    greeting,
    system_prompt,
)
from receptionist import overrides
from receptionist.shop import Shop, load_shop
from pipecat.turns.user_stop import TurnAnalyzerUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies

from receptionist import telegram, whatsapp_inbound
from receptionist.handoff import consume_transfer, request_transfer
from receptionist.tools import SILENT_TOOLS, build_tools
from receptionist.whatsapp import normalize_indian_number

load_dotenv(override=True)

LLM_MODEL = "gpt-4.1-mini"
STT_MODEL = "saaras:v3"
TTS_MODEL = "bulbul:v4-flash"
TTS_VOICE = os.getenv("TTS_VOICE", "aparna_hi_customer")
LANGUAGE = "hi-IN"
TTS_SAMPLE_RATE = 24000
IDLE_TIMEOUT_SECS = 12  # silence before we ask "are you there?"; a second silence ends the call
TURN_MAX_WAIT_SECS = 1.0  # Smart Turn default waits up to 3s when unsure; phone Hindi needs a shorter cap
MAX_CALL_SECS = 300  # hard cap per call, protects cost from spam/stuck calls

# WebRTC = browser demo. Exotel = real phone calls (run with `-t exotel`);
# create_transport sets the Exotel serializer automatically.
transport_params = {
    "webrtc": lambda: TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    "exotel": lambda: FastAPIWebsocketParams(audio_in_enabled=True, audio_out_enabled=True),
}


async def run_bot(
    transport: BaseTransport, shop: Shop, caller_number: str = "", call_id: str = ""
) -> None:
    stt = SarvamSTTService(
        api_key=os.environ["SARVAM_API_KEY"],
        settings=SarvamSTTService.Settings(model=STT_MODEL, language=LANGUAGE),
    )
    tts = SarvamTTSService(
        api_key=os.environ["SARVAM_API_KEY"],
        settings=SarvamTTSService.Settings(model=TTS_MODEL, voice=TTS_VOICE, language=LANGUAGE),
        sample_rate=TTS_SAMPLE_RATE,
    )
    llm = OpenAILLMService(
        api_key=os.environ["OPENAI_API_KEY"],
        settings=OpenAILLMService.Settings(model=LLM_MODEL, system_instruction=system_prompt(shop, caller_number)),
    )

    async def hang_up() -> None:
        await worker.stop_when_done()

    async def hand_to_owner() -> None:
        request_transfer(call_id, caller_number)
        await worker.stop_when_done()

    # Transfer needs the phone line (the Exotel flow does the actual connect); not in the browser demo.
    context = LLMContext(
        tools=build_tools(shop, caller_number, hang_up, hand_to_owner if call_id else None)
    )
    user_agg, assistant_agg = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(),
            user_turn_strategies=UserTurnStrategies(
                stop=[
                    TurnAnalyzerUserTurnStopStrategy(
                        turn_analyzer=LocalSmartTurnAnalyzerV3(
                            params=SmartTurnParams(stop_secs=TURN_MAX_WAIT_SECS)
                        )
                    )
                ]
            ),
        ),
    )

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            user_agg,
            llm,
            tts,
            transport.output(),
            assistant_agg,
        ]
    )
    # Idle = nobody speaking for IDLE_TIMEOUT_SECS. We handle it ourselves (prompt once, then hang up).
    worker = PipelineWorker(
        pipeline, idle_timeout_secs=IDLE_TIMEOUT_SECS, cancel_on_idle_timeout=False
    )
    idle_count = 0
    call_cap_task: asyncio.Task | None = None

    async def end_call_politely(line: str) -> None:
        """Speak a closing line, then end the call after the audio finishes."""
        await worker.queue_frames([TTSSpeakFrame(line)])
        await worker.stop_when_done()

    async def hang_up_after_cap() -> None:
        await asyncio.sleep(MAX_CALL_SECS)
        logger.warning(f"Call cap {MAX_CALL_SECS}s reached")
        await end_call_politely(GOODBYE_LIMIT)

    @worker.event_handler("on_idle_timeout")
    async def on_idle(worker):
        nonlocal idle_count
        idle_count += 1
        if idle_count == 1:
            await worker.queue_frames([TTSSpeakFrame(IDLE_PROMPT)])
        else:
            await end_call_politely(GOODBYE_IDLE)

    @llm.event_handler("on_function_calls_started")
    async def on_tool_start(service, function_calls):
        if all(fc.function_name in SILENT_TOOLS for fc in function_calls):
            return
        await tts.queue_frame(TTSSpeakFrame(FILLER))

    @transport.event_handler("on_client_connected")
    async def on_connected(transport, client):
        nonlocal call_cap_task
        logger.info(f"Caller connected, shop={shop.key}")
        call_cap_task = asyncio.create_task(hang_up_after_cap())
        # Fixed greeting: no LLM round trip, so the caller hears it immediately.
        await worker.queue_frames([TTSSpeakFrame(greeting(shop))])

    @transport.event_handler("on_client_disconnected")
    async def on_disconnected(transport, client):
        logger.info("Caller disconnected")
        if call_cap_task:
            call_cap_task.cancel()
        await runner.cancel()

    runner = WorkerRunner(handle_sigint=False)
    await runner.run(worker)


async def bot(runner_args: RunnerArguments) -> None:
    """Entry point used by the Pipecat runner."""
    transport = await create_transport(runner_args, transport_params)
    call_data = getattr(runner_args, "call_data", None)  # set for phone calls, absent in the browser demo
    caller = normalize_indian_number(call_data.get("from", "") or "") if call_data else None
    call_id = call_data.get("call_id", "") if call_data else ""
    logger.info(f"Caller ID known: {bool(caller)}")
    await run_bot(transport, overrides.apply(load_shop(os.getenv("SHOP", "sample_lehenga"))), caller or "", call_id)


if __name__ == "__main__":
    from fastapi import Response
    from pipecat.runner.run import app, main

    app.include_router(whatsapp_inbound.router)

    @app.get("/after-bot")
    async def after_bot(CallSid: str = "", From: str = ""):
        """Exotel Passthru applet (sync) after the Voicebot applet: 200 = connect owner, 302 = hang up."""
        transfer = consume_transfer(CallSid, normalize_indian_number(From) or "")
        logger.info(f"after-bot call={CallSid[-6:]} transfer={transfer}")
        return Response(status_code=200 if transfer else 302)

    @app.on_event("startup")
    async def start_telegram_registration():
        if telegram.is_configured():
            asyncio.create_task(telegram.poll_registrations())

    @app.get("/owner-number")
    async def owner_number(CallSid: str = ""):
        """Exotel Connect applet (dynamic URL, JSON format): who to dial for the hand-off."""
        logger.info(f"owner-number requested call={CallSid[-6:]}")
        return {
            "fetch_after_attempt": False,
            "destination": {"numbers": [os.environ["OWNER_PHONE"]]},
            "max_ringing_duration": 45,
            "record": False,
        }

    main()
