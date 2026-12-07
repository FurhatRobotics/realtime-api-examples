# Furhat Recorder

The recorder saves video and audio from a Furhat 3.0 robot. It serves a local web interface for previewing the camera, starting and stopping recordings, and playing back saved sessions.

Install FFmpeg and make sure `ffmpeg` is on your `PATH`. From the examples repository root, install the Python dependencies and start the recorder.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install aiohttp websockets pillow numpy
python recorder/webserver_recorder.py
```

1. Open [Furhat Recorder](http://127.0.0.1:8080/) and enter the robot address and Realtime API key if required. Click **Connect Preview**.
2. Select **Dialog**, **Attention**, or **Users** to include those streams, then click **Start Record**.
3. Click **Stop** and wait for FFmpeg to finish. Select the session on the **Recordings** tab for video playback and audio waveforms.

Each session is stored in a timestamped folder under `recorder/recordings/`. The `camera.mp4` file carries robot microphone audio on the left channel and robot speaker audio on the right. The optional switches save dialog, attention, and user events as separate JSON Lines files.
