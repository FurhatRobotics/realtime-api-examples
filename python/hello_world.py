import argparse
import colorsys
import random
import time

from furhat_realtime_api import FurhatClient


def main():
    parser = argparse.ArgumentParser(description="Try the Furhat 3.0 Realtime API.")
    parser.add_argument("--host", default="127.0.0.1", help="Furhat robot IP address")
    parser.add_argument("--auth-key", "--auth_key", help="Realtime API access key")
    args = parser.parse_args()

    furhat = FurhatClient(args.host, auth_key=args.auth_key)
    furhat.connect()
    try:
        system = furhat.request_system_status()
        print("Connected to Virtual Furhat" if system.get("virtual") else "Connected to a Furhat robot")

        voice_status = furhat.request_voice_status()
        voices = voice_status.get("voice_list") or []
        faces = furhat.request_face_status().get("face_list") or []
        print("Current voice:", voice_status.get("voice_id"))

        greeting = f"Hello, I am Furhat. I have {len(voices)} voices and {len(faces)} faces available."
        furhat.request_speak_prepare(greeting)
        furhat.request_speak_text(greeting)

        users = furhat.request_users_once()["users"]
        furhat.request_speak_text(f"I can currently see {len(users)} users.")
        furhat.request_speak_text("Let me show off my LED lights.")

        for _ in range(10):
            red, green, blue = colorsys.hsv_to_rgb(random.random(), 1.0, 1.0)
            color = "#{:02x}{:02x}{:02x}".format(int(red * 255), int(green * 255), int(blue * 255))
            furhat.request_led_set(color, time=500)
            time.sleep(0.5)

        furhat.request_led_off()
        furhat.request_speak_text("That's it for now.")
    finally:
        furhat.disconnect()


if __name__ == "__main__":
    main()
