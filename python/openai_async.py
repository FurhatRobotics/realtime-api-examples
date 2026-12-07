import asyncio
from openai import AsyncOpenAI
import os
import argparse
import signal
from dotenv import load_dotenv
from furhat_realtime_api import AsyncFurhatClient, Events

class Chatbot:
    def __init__(self, system_prompt: str):
        self.system_prompt = system_prompt
        self.dialog_history = []
        self.current_user_utt = None
        self.openai_task = None
        self.shutting_down = False

    def commit_user(self):
        if self.current_user_utt is None:
            return
        self.dialog_history.append({"role": "user", "content": self.current_user_utt})
        self.current_user_utt = None

    def commit_robot(self, message: str):
        self.dialog_history.append({"role": "assistant", "content": message})

    def initiate_request(self, text, callback):
        if self.shutting_down:
            return
        self.cancel_request()
        self.current_user_utt = text
        self.openai_task = asyncio.create_task(self.make_request(text, callback))

    def cancel_request(self):
        self.current_user_utt = None
        if self.openai_task and not self.openai_task.done():
            print("[OpenAI] Cancelling request...")
            self.openai_task.cancel()

    async def make_request(self, text, callback):
        try:
            messages = [
                {"role": "developer", "content": self.system_prompt},
                *self.dialog_history,
                {"role": "user", "content": text},
            ]
            print("[OpenAI] request:", messages)
            response = await self.client.chat.completions.create(model="gpt-6-luna", messages=messages)
            robot_text = response.choices[0].message.content
            print("[OpenAI] response:", robot_text)
            if not self.shutting_down and robot_text:
                await callback(robot_text)
        except asyncio.CancelledError:
            print("[OpenAI] request was aborted.")
            return None

    def set_client(self, client):
        self.client = client

    def set_shutting_down(self, value):
        self.shutting_down = value


class OpenAIAsyncFurhatBridge:
    def __init__(self, host: str = "127.0.0.1", auth_key=None):
        load_dotenv()
        
        self.client = AsyncOpenAI(
            api_key=os.environ.get("OPENAI_API_KEY"),
        )
        
        self.system_prompt = "You are a friendly robot looking for a nice little chat."
        self.conversation_starter = "Hello, I am Furhat. How are you today?"
        self.stop_event = None
        self.shutting_down = False
        self.host = host
        
        # Connect to the Furhat Realtime API
        self.furhat = AsyncFurhatClient(host, auth_key=auth_key)
        self.chatbot = Chatbot(self.system_prompt)
        self.chatbot.set_client(self.client)

    def setup_signal_handlers(self):
        """Setup signal handlers for graceful shutdown"""
        loop = asyncio.get_running_loop()

        def request_shutdown(signum):
            print(f"\nReceived signal {signum}, shutting down gracefully...")
            asyncio.create_task(self.shutdown())

        def signal_handler(signum, _frame):
            loop.call_soon_threadsafe(request_shutdown, signum)

        # Handle Ctrl+C (SIGINT) and SIGTERM
        signal.signal(signal.SIGINT, signal_handler)
        if hasattr(signal, 'SIGTERM'):
            signal.signal(signal.SIGTERM, signal_handler)

    async def shutdown(self):
        """Graceful shutdown"""
        if self.shutting_down or self.stop_event is None:
            return
        
        self.shutting_down = True
        self.chatbot.set_shutting_down(True)
        print("Initiating shutdown...")
        
        try:
            # Cancel any ongoing OpenAI request
            self.chatbot.cancel_request()
            # Stop listening and speaking
            await self.furhat.request_listen_stop()
            await self.furhat.request_speak_stop()
        except Exception as e:
            print(f"Error during shutdown: {e}")
        
        self.stop_event.set()

    # The user has started speaking, so we should cancel any ongoing LLM request
    async def on_hear_start(self, event):
        if not self.shutting_down:
            self.chatbot.cancel_request()

    # The user has stopped speaking, initiate the LLM request
    async def on_hear_end(self, event):
        if not self.shutting_down and event["text"]:
            self.chatbot.initiate_request(event["text"], self.on_chatbot_response_ready)

    # The chatbot has a response, prepare to speak it out
    async def on_chatbot_response_ready(self, text: str):
        if not self.shutting_down:
            await self.furhat.request_speak_text(text, interruptable=True)

    # The robot starts speaking, so we can commit the user's text to history
    async def on_speak_start(self, event):
        if not self.shutting_down:
            self.chatbot.commit_user()

    # The robot stopped speaking, so we can commit the robot's text to history
    async def on_speak_end(self, event):
        if not self.shutting_down and event["text"]:
            self.chatbot.commit_robot(event["text"])

    async def on_furhat_error(self, event):
        print("[Furhat]", event.get("message", "Realtime API request failed"))

    # Main dialog loop
    async def run(self):
        self.stop_event = asyncio.Event()
        self.setup_signal_handlers()
        print("Starting dialog...")
        print("Press Ctrl+C to stop gracefully")
        
        self.furhat.add_handler(Events.response_hear_start, self.on_hear_start)
        self.furhat.add_handler(Events.response_hear_end, self.on_hear_end)
        self.furhat.add_handler(Events.response_speak_start, self.on_speak_start)
        self.furhat.add_handler(Events.response_speak_end, self.on_speak_end)
        self.furhat.add_handler(Events.error, self.on_furhat_error)

        try:
            await self.furhat.connect()
            await self.furhat.request_attend_user(user_id="closest")
            await self.furhat.request_speak_text(self.conversation_starter, wait=True)
            await self.furhat.request_listen_start(
                concat=True,
                stop_no_speech=False,
                stop_user_end=False,
                stop_robot_start=True,
                resume_robot_end=True,
                end_speech_timeout=0.5,
            )
            await self.stop_event.wait()
        finally:
            self.chatbot.set_shutting_down(True)
            self.chatbot.cancel_request()
            await self.furhat.disconnect()
            await self.client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Furhat robot IP address")
    parser.add_argument("--auth-key", "--auth_key", help="Realtime API access key")
    args = parser.parse_args()

    asyncio.run(OpenAIAsyncFurhatBridge(args.host, auth_key=args.auth_key).run())
