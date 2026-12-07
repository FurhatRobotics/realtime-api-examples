# Furhat Telepresence Demo

A telepresence interface for Furhat, where you can:

* See the camera feed, and click on people to let Furhat attend to them
* Listen in to the robot's microphone
* Transfer your head movements and facial expressions to the robot
* Transfer your voice through the robot's speakers with automatic lipsync added

Start your Furhat 3.0 robot and enable Realtime API access for this computer. From the repository root, serve the demo on localhost.

```
python3 -m http.server 8000 --bind 127.0.0.1 --directory telepresence
```

Open [the Telepresence demo](http://127.0.0.1:8000/) in your browser. Click **Connect**, enter your robot's address and any required Realtime API key, then click **Connect** in the dialog.

Click a tracked face in the robot's video to direct its attention. Use **Track my face** or **Send my audio** to control the robot with your camera or microphone, respectively.
