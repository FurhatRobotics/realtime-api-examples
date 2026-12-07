import argparse

from dotenv import load_dotenv
from openai import OpenAI

from furhat_realtime_api import FurhatClient


def main():
    parser = argparse.ArgumentParser(description="Chat with Furhat and OpenAI.")
    parser.add_argument("--host", default="127.0.0.1", help="Furhat robot IP address")
    parser.add_argument("--auth-key", "--auth_key", help="Realtime API access key")
    args = parser.parse_args()

    load_dotenv()
    messages = [{"role": "developer", "content": "You are a friendly robot looking for a nice little chat."}]
    robot_utterance = "Hello, I am Furhat. How are you today?"
    furhat = FurhatClient(args.host, auth_key=args.auth_key)

    with OpenAI() as openai:
        furhat.connect()
        try:
            furhat.request_attend_user(user_id="closest")
            while True:
                print("Robot:", robot_utterance)
                messages.append({"role": "assistant", "content": robot_utterance})
                furhat.request_speak_text(robot_utterance)

                user_utterance = furhat.request_listen_start()
                while not user_utterance:
                    user_utterance = furhat.request_listen_start()
                print("User:", user_utterance)
                messages.append({"role": "user", "content": user_utterance})

                response = openai.chat.completions.create(model="gpt-6-luna", messages=messages)
                robot_utterance = response.choices[0].message.content or "Could you say that again?"
        finally:
            furhat.disconnect()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
