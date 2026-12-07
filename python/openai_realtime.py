import argparse
import asyncio
import json
import os

from dotenv import load_dotenv
import websockets

from furhat_realtime_api import AsyncFurhatClient, Events


SAMPLE_RATE = 24000


class OpenAIRealtimeFurhatBridge:
    def __init__(self, host: str, auth_key=None, *, vision=False):
        self.furhat = AsyncFurhatClient(host, auth_key=auth_key)
        self.vision = vision
        self.camera_image = None
        self.ws = None
        self.listening = False
        self.streaming = False
        self.playing = False

        self.furhat.add_handler(Events.response_speak_end, self.furhat_speak_end)
        self.furhat.add_handler(Events.response_audio_data, self.furhat_microphone_data)
        if vision:
            self.furhat.add_handler(Events.response_camera_data, self.furhat_camera_data)

    async def send_openai(self, event_type, **fields):
        await self.ws.send(json.dumps({"type": event_type, **fields}))

    async def start_listening(self):
        if self.ws is None or self.listening:
            return

        self.listening = True
        await self.furhat.request_audio_start(sample_rate=SAMPLE_RATE, mic_channels=1)

    async def furhat_speak_end(self, event):
        # OpenAI finishes generating before the robot has played its buffered audio.
        if self.playing:
            self.playing = False
            await self.start_listening()

    async def furhat_microphone_data(self, event):
        microphone = event.get("microphone")
        if self.ws is not None and self.listening and microphone:
            await self.send_openai("input_audio_buffer.append", audio=microphone)

    async def furhat_camera_data(self, event):
        self.camera_image = event.get("image")

    async def send_camera_image(self):
        if self.camera_image:
            await self.send_openai("conversation.item.create", item={
                "type": "message",
                "role": "user",
                "content": [{"type": "input_image", "image_url": f"data:image/jpeg;base64,{self.camera_image}"}],
            })

    async def handle_openai_event(self, event):
        event_type = event["type"]
        if event_type == "session.created":
            pcm = {"type": "audio/pcm", "rate": SAMPLE_RATE}
            await self.send_openai("session.update", session={
                "type": "realtime",
                "instructions": "You are a friendly robot speaking English. Keep replies brief and conversational.",
                "output_modalities": ["audio"],
                "audio": {
                    "input": {"format": pcm, "turn_detection": {"type": "server_vad"}},
                    "output": {"format": pcm},
                },
            })
        elif event_type == "session.updated":
            await self.furhat.request_attend_user(user_id="closest")
            await self.send_openai("response.create", response={
                "instructions": "Greet the user briefly and ask how they are.",
            })
        elif event_type == "response.created":
            if self.listening:
                self.listening = False
                await self.furhat.request_audio_stop()
        elif event_type == "response.output_audio.delta":
            if not self.streaming:
                await self.furhat.request_speak_audio_start(sample_rate=SAMPLE_RATE, lipsync=True)
                self.streaming = True
                self.playing = True
            await self.furhat.request_speak_audio_data(event["delta"])
        elif event_type == "response.output_audio.done":
            if self.streaming:
                self.streaming = False
                await self.furhat.request_speak_audio_end()
        elif event_type == "response.done":
            response = event["response"]
            if response["status"] == "failed":
                error = (response.get("status_details") or {}).get("error") or {}
                raise RuntimeError(error.get("message", "OpenAI Realtime response failed"))
            if not self.playing:
                await self.start_listening()
        elif event_type == "input_audio_buffer.speech_started":
            await self.send_camera_image()
        elif event_type == "error":
            raise RuntimeError(event["error"]["message"])

    async def run(self, api_key):
        url = "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1"
        await self.furhat.connect()
        try:
            if self.vision:
                await self.furhat.request_camera_start(max_fps=2)
            async with websockets.connect(url, additional_headers={"Authorization": f"Bearer {api_key}"}) as ws:
                self.ws = ws
                async for message in ws:
                    await self.handle_openai_event(json.loads(message))
        finally:
            self.ws = None
            try:
                if self.furhat.is_connected:
                    if self.vision:
                        await self.furhat.request_camera_stop()
                    await self.furhat.request_audio_stop()
                    await self.furhat.request_speak_stop()
            finally:
                await self.furhat.disconnect()


def main(*, vision=False):
    parser = argparse.ArgumentParser(description="Bridge OpenAI Realtime voice and Furhat.")
    parser.add_argument("--host", default="127.0.0.1", help="Furhat robot IP address")
    parser.add_argument("--auth-key", "--auth_key", help="Realtime API access key")
    args = parser.parse_args()

    load_dotenv()
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        parser.error("Set OPENAI_API_KEY in the environment or in .env")

    print("Press Ctrl+C to stop.")
    bridge = OpenAIRealtimeFurhatBridge(args.host, args.auth_key, vision=vision)
    try:
        asyncio.run(bridge.run(api_key))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
