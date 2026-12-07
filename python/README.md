# Python examples for Furhat 3.0

Start a Furhat 3.0 robot or Virtual Furhat and enable Realtime API access for
the computer running the examples. These examples use version 3.0 of
`furhat-realtime-api` and Python 3.9 or later.

If you have a copy of the 3.0 client wheel, install it with pip.

```sh
python -m pip install ./furhat_realtime_api-3.0-py3-none-any.whl
```

When version 3.0 is available on [PyPI](https://pypi.org/project/furhat-realtime-api/),
install it with `python -m pip install "furhat-realtime-api==3.0"`.

Run the introductory demo with Virtual Furhat on the same computer.

```sh
python python/hello_world.py
```

For a robot on the network, pass its IP address and an access key if one is
required by the robot's Realtime API settings.

```sh
python python/hello_world.py --host 192.168.0.52 --auth-key YOUR_FURHAT_ACCESS_KEY
```

## Examples

| Script | What it demonstrates |
| --- | --- |
| [hello_world.py](hello_world.py) | Query the robot's system, voices, faces and users, prepare speech, and control the LEDs with the synchronous client. |
| [openai_simple.py](openai_simple.py) | Run a turn-based chatbot using Furhat speech recognition and synthesis. |
| [openai_async.py](openai_async.py) | Handle listening and speech events, cancel stale chatbot requests, and let the user interrupt the robot. |
| [openai_realtime.py](openai_realtime.py) | Stream mono microphone audio to OpenAI Realtime and play its audio responses on Furhat. |
| [openai_realtime_vision.py](openai_realtime_vision.py) | Add a recent Furhat camera frame when the user starts speaking. Run this example with a physical robot for live camera frames. |

## Run the OpenAI examples

Install the extra dependencies.

```sh
python -m pip install openai python-dotenv "websockets>=14"
```

Set `OPENAI_API_KEY` in your environment or put it in a `.env` file next to the
Python scripts.

```dotenv
OPENAI_API_KEY=your_openai_api_key_here
```

For example, run the speech-to-speech bridge and use Ctrl+C to stop it.

```sh
python python/openai_realtime.py --host 192.168.0.52
```

The two Realtime scripts use the current OpenAI Realtime WebSocket interface.
The vision script sends a camera image to OpenAI at the start of each user turn.
See the [OpenAI Realtime WebSocket guide](https://developers.openai.com/api/docs/guides/realtime-websocket).
