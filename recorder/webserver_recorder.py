#!/usr/bin/env python3
"""
Furhat realtime recorder with a Python web server and server-side FFmpeg.

Run:
    python3 webserver_recorder.py

Open:
    http://127.0.0.1:8080

Python packages used:
    aiohttp websockets pillow numpy

The backend owns the robot websocket, relays preview frames to the frontend,
stages timestamped camera frames, and encodes a timestamp-paced MP4 when
recording stops.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp
import aiohttp.web
import numpy as np
import websockets
from PIL import Image


DEFAULT_FRAME_DURATION_SECONDS = 1.0 / 30.0
AUDIO_RATE = 16000
MAX_AUDIO_TIMESTAMP_CORRECTION_SECONDS = 0.12
WAVEFORM_SAMPLE_RATE = 8000
WAVEFORM_BUCKET_SECONDS = 0.05
SCRIPT_DIR = Path(__file__).resolve().parent
RECORDINGS_DIR = SCRIPT_DIR / "recordings"


def normalize_robot_timestamp(value: Any) -> float | None:
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        return None
    if timestamp > 100_000_000_000:
        timestamp /= 1000.0
    return timestamp


def decode_audio_base64(value: str) -> np.ndarray:
    raw = base64.b64decode(value)
    return np.frombuffer(raw, dtype="<i2").copy()


def mix_audio(data: dict[str, Any], include_speaker: bool) -> np.ndarray | None:
    mic = decode_audio_base64(data["microphone"]) if data.get("microphone") else None
    speaker = (
        decode_audio_base64(data["speaker"])
        if include_speaker and data.get("speaker")
        else None
    )
    if include_speaker:
        if mic is None and speaker is None:
            return None
        length = max(len(mic) if mic is not None else 0, len(speaker) if speaker is not None else 0)
        stereo = np.zeros((length, 2), dtype="<i2")
        if mic is not None:
            stereo[: len(mic), 0] = mic
        if speaker is not None:
            stereo[: len(speaker), 1] = speaker
        return stereo
    if mic is None:
        return None
    return mic


def decode_video_frame(
    image_base64: str,
    target_size: tuple[int, int] | None = None,
) -> tuple[int, int, bytes]:
    raw = base64.b64decode(image_base64)
    with Image.open(io.BytesIO(raw)) as image:
        image = image.convert("RGB").transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if target_size is None or image.size == target_size:
            return image.width, image.height, image.tobytes()
        width, height = target_size
        image.thumbnail((width, height), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", target_size, (17, 24, 39))
        x = (width - image.width) // 2
        y = (height - image.height) // 2
        canvas.paste(image, (x, y))
        return width, height, canvas.tobytes()


@dataclass
class SyncClock:
    origin_ts: float | None = None
    origin_wall: float | None = None
    max_seen_ts: float | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def observe(self, timestamp: float) -> None:
        with self.lock:
            if self.origin_ts is None:
                self.origin_ts = timestamp
                self.origin_wall = time.monotonic()
            if self.max_seen_ts is None or timestamp > self.max_seen_ts:
                self.max_seen_ts = timestamp

    def snapshot(self) -> tuple[float | None, float | None, float | None]:
        with self.lock:
            return self.origin_ts, self.origin_wall, self.max_seen_ts


class FfmpegRecorder:
    def __init__(self, output_path: Path, include_speaker: bool):
        self.output_path = output_path
        self.include_speaker = include_speaker
        self.audio_channels = 2 if include_speaker else 1
        self.clock = SyncClock()
        self.video_lock = threading.Lock()
        self.audio_lock = threading.Lock()
        self.stop_lock = threading.Lock()
        self.video_records: list[tuple[float, Path]] = []
        self.video_frame_count = 0
        self.audio_chunk_count = 0
        self.audio_cursor = 0
        self.audio_initialized = False
        self.audio_file: Any = None
        self.temp_dir: tempfile.TemporaryDirectory[str] | None = None
        self.temp_path: Path | None = None
        self.frames_dir: Path | None = None
        self.audio_path: Path | None = None
        self.width: int | None = None
        self.height: int | None = None
        self.stopped = False

    def start(self) -> None:
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.temp_dir = tempfile.TemporaryDirectory(prefix="furhat-recorder-")
        self.temp_path = Path(self.temp_dir.name)
        self.frames_dir = self.temp_path / "frames"
        self.frames_dir.mkdir()
        self.audio_path = self.temp_path / "audio.s16le"
        self.audio_file = self.audio_path.open("wb")

    def submit_video(self, timestamp: float, image_base64: str) -> None:
        self.clock.observe(timestamp)
        with self.video_lock:
            if self.stopped or self.frames_dir is None:
                return
            if self.width is None or self.height is None:
                width, height, frame = decode_video_frame(image_base64)
                self.width = width
                self.height = height
            else:
                _, _, frame = decode_video_frame(image_base64, (self.width, self.height))
            frame_path = self.frames_dir / f"frame-{self.video_frame_count:08d}.jpg"
            Image.frombytes("RGB", (self.width, self.height), frame).save(
                frame_path,
                format="JPEG",
                quality=92,
                subsampling=0,
            )
            self.video_records.append((timestamp, frame_path))
            self.video_frame_count += 1

    def submit_audio(self, timestamp: float, data: dict[str, Any]) -> None:
        samples = mix_audio(data, self.include_speaker)
        if samples is None or len(samples) == 0:
            return
        self.clock.observe(timestamp)
        origin_ts, _, _ = self.clock.snapshot()
        if origin_ts is None:
            return
        with self.audio_lock:
            if self.stopped or self.audio_file is None:
                return
            timestamp_start = int(round((timestamp - origin_ts) * AUDIO_RATE))
            if self.audio_initialized:
                drift = timestamp_start - self.audio_cursor
                max_correction = int(MAX_AUDIO_TIMESTAMP_CORRECTION_SECONDS * AUDIO_RATE)
                start = timestamp_start if abs(drift) > max_correction else self.audio_cursor
            else:
                start = max(0, timestamp_start)
                self.audio_initialized = True

            if start > self.audio_cursor:
                self.audio_file.write(
                    np.zeros(
                        (start - self.audio_cursor, self.audio_channels)
                        if self.audio_channels > 1
                        else start - self.audio_cursor,
                        dtype="<i2",
                    ).tobytes()
                )
                self.audio_cursor = start
            elif start < self.audio_cursor:
                crop = self.audio_cursor - start
                if crop >= len(samples):
                    return
                samples = samples[crop:]

            self.audio_file.write(samples.astype("<i2", copy=False).tobytes())
            self.audio_cursor += len(samples)
            self.audio_chunk_count += 1

    def stop(self) -> None:
        with self.stop_lock:
            if self.stopped:
                return
            self.stopped = True
        with self.audio_lock:
            if self.audio_file:
                self.audio_file.close()
                self.audio_file = None
        try:
            with self.video_lock:
                self._encode_output()
        finally:
            if self.temp_dir:
                self.temp_dir.cleanup()
                self.temp_dir = None
                self.temp_path = None
                self.frames_dir = None
                self.audio_path = None

    def _encode_output(self) -> None:
        if not self.video_records:
            return
        assert self.temp_path is not None
        assert self.audio_path is not None

        concat_path = self.temp_path / "frames.ffconcat"
        video_path = self.temp_path / "video.mp4"
        self._write_concat_file(concat_path)
        video_command = [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_path),
            "-vcodec",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-fps_mode",
            "vfr",
            "-movflags",
            "+faststart",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            str(video_path),
        ]
        self._run_ffmpeg(video_command)

        if self.audio_path.exists() and self.audio_path.stat().st_size > 0:
            mux_command = [
                "ffmpeg",
                "-y",
                "-i",
                str(video_path),
                "-f",
                "s16le",
                "-ac",
                str(self.audio_channels),
                "-ar",
                str(AUDIO_RATE),
                "-i",
                str(self.audio_path),
                "-map",
                "0:v",
                "-map",
                "1:a",
                "-vcodec",
                "copy",
                "-acodec",
                "aac",
                "-movflags",
                "+faststart",
                str(self.output_path),
            ]
            self._run_ffmpeg(mux_command)
        else:
            shutil.copyfile(video_path, self.output_path)

    def _write_concat_file(self, concat_path: Path) -> None:
        records = sorted(self.video_records, key=lambda item: item[0])
        lines = ["ffconcat version 1.0"]
        for index, (timestamp, frame_path) in enumerate(records):
            lines.append(f"file '{self._concat_escape(frame_path)}'")
            if index + 1 < len(records):
                duration = records[index + 1][0] - timestamp
            else:
                duration = self._last_frame_duration(records)
            lines.append(f"duration {max(0.001, duration):.6f}")
        concat_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _last_frame_duration(self, records: list[tuple[float, Path]]) -> float:
        _, _, max_seen_ts = self.clock.snapshot()
        last_ts = records[-1][0]
        if max_seen_ts is not None and max_seen_ts > last_ts:
            return max_seen_ts - last_ts
        if len(records) >= 2:
            return max(0.001, records[-1][0] - records[-2][0])
        return DEFAULT_FRAME_DURATION_SECONDS

    @staticmethod
    def _concat_escape(path: Path) -> str:
        return str(path).replace("\\", "\\\\").replace("'", "\\'")

    @staticmethod
    def _run_ffmpeg(command: list[str]) -> None:
        completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        if completed.returncode != 0:
            message = completed.stderr.decode("utf-8", errors="replace") if completed.stderr else "ffmpeg failed"
            raise RuntimeError(message)


class RecorderJob:
    def __init__(self) -> None:
        self.sink: FfmpegRecorder | None = None
        self.state = "idle"
        self.output_path: Path | None = None
        self.started_at: float | None = None
        self.error = ""
        self.dialog_enabled = False
        self.attention_enabled = False
        self.users_enabled = False
        self.dialog_file: Any = None
        self.attention_file: Any = None
        self.users_file: Any = None

    @property
    def is_recording(self) -> bool:
        return self.state == "recording" and self.sink is not None

    def status(self) -> dict[str, Any]:
        duration = time.monotonic() - self.started_at if self.started_at else 0
        return {
            "state": self.state,
            "output_path": str(self.output_path) if self.output_path else "",
            "duration": duration if self.state == "recording" else 0,
            "video_frames": self.sink.video_frame_count if self.sink else 0,
            "audio_chunks": self.sink.audio_chunk_count if self.sink else 0,
            "video_width": self.sink.width if self.sink else None,
            "video_height": self.sink.height if self.sink else None,
            "error": self.error,
        }

    async def start(
        self,
        output_path: Path,
        speaker: bool,
        dialog: bool,
        attention: bool,
        users: bool,
    ) -> None:
        if self.is_recording:
            raise RuntimeError("Recorder is already running")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        self.sink = FfmpegRecorder(output_path, speaker)
        self.output_path = output_path
        self.dialog_enabled = dialog
        self.attention_enabled = attention
        self.users_enabled = users
        self.dialog_file = (
            (output_path.parent / "dialog.jsonl").open("w", encoding="utf-8")
            if dialog
            else None
        )
        self.attention_file = (
            (output_path.parent / "attention.jsonl").open("w", encoding="utf-8")
            if attention
            else None
        )
        self.users_file = (
            (output_path.parent / "users.jsonl").open("w", encoding="utf-8")
            if users
            else None
        )
        self.error = ""
        self.state = "recording"
        self.started_at = time.monotonic()
        await asyncio.to_thread(self.sink.start)

    async def stop(self, error: str = "") -> None:
        sink = self.sink
        if sink is None:
            return
        if error:
            self.error = error
            self.state = "error"
        try:
            await asyncio.to_thread(sink.stop)
        except Exception as exc:
            self.error = str(exc)
            self.state = "error"
        if self.output_path:
            self._write_recording_metadata()
        self._close_event_files()
        if self.state != "error":
            self.state = "idle"
        self.started_at = None

    async def handle_event(self, data: dict[str, Any]) -> None:
        if not self.is_recording:
            return
        assert self.sink is not None
        event_type = data.get("type")
        if event_type == "response.dialog.data" and self.dialog_file:
            self._write_jsonl(self.dialog_file, data)
            return
        if self.attention_file and self._is_attention_event(event_type):
            self._write_jsonl(self.attention_file, data)
            return
        if self.users_file and self._is_users_event(event_type):
            self._write_jsonl(self.users_file, data)
            return
        timestamp = normalize_robot_timestamp(data.get("timestamp"))
        if timestamp is None:
            return
        if event_type == "response.camera.data" and data.get("image"):
            await asyncio.to_thread(self.sink.submit_video, timestamp, data["image"])
        elif event_type == "response.audio.data":
            self.sink.submit_audio(timestamp, data)

    def _write_recording_metadata(self) -> None:
        assert self.sink is not None
        assert self.output_path is not None
        origin_ts, _, max_seen_ts = self.sink.clock.snapshot()
        metadata = {
            "version": 1,
            "timestamp_origin": origin_ts,
            "timestamp_end": max_seen_ts,
            "video_frames": self.sink.video_frame_count,
            "audio_chunks": self.sink.audio_chunk_count,
            "video_width": self.sink.width,
            "video_height": self.sink.height,
            "dialog": self.dialog_enabled,
            "attention": self.attention_enabled,
            "users": self.users_enabled,
        }
        path = self.output_path.parent / "recording.json"
        tmp = path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(metadata, handle, separators=(",", ":"))
        tmp.replace(path)

    @staticmethod
    def _write_jsonl(handle: Any, data: dict[str, Any]) -> None:
        handle.write(json.dumps(data, separators=(",", ":")) + "\n")
        handle.flush()

    @staticmethod
    def _is_attention_event(event_type: Any) -> bool:
        return isinstance(event_type, str) and (
            event_type == "response.attend.status"
            or event_type.startswith("response.attend.")
        )

    @staticmethod
    def _is_users_event(event_type: Any) -> bool:
        return isinstance(event_type, str) and (
            event_type == "response.users"
            or event_type.startswith("response.users.")
        )

    def _close_event_files(self) -> None:
        for attr in ("dialog_file", "attention_file", "users_file"):
            handle = getattr(self, attr)
            if handle:
                handle.close()
                setattr(self, attr, None)


class RobotSession:
    def __init__(self, recorder: RecorderJob) -> None:
        self.recorder = recorder
        self.websocket: Any = None
        self.receive_task: asyncio.Task[None] | None = None
        self.connect_lock = asyncio.Lock()
        self.send_lock = asyncio.Lock()
        self.preview_clients: set[aiohttp.web.WebSocketResponse] = set()
        self.robot_url = ""
        self.auth_key = ""
        self.auth_response: dict[str, Any] | None = None
        self.connected = False
        self.authenticated = False
        self.camera_started = False
        self.audio_started = False
        self.dialog_started = False
        self.attention_started = False
        self.users_started = False
        self.closing = False
        self.error = ""

    def status(self) -> dict[str, Any]:
        return {
            "robot_connected": self.connected,
            "robot_authenticated": self.authenticated,
            "robot_url": self.robot_url,
            "preview_clients": len(self.preview_clients),
            "robot_error": self.error,
        }

    def is_same_connection(self, robot_ip: str, auth_key: str) -> bool:
        return self.robot_url == websocket_url(robot_ip) and self.auth_key == auth_key

    async def connect(self, robot_ip: str, auth_key: str) -> dict[str, Any]:
        async with self.connect_lock:
            url = websocket_url(robot_ip)
            if self.connected:
                if self.robot_url != url:
                    raise RuntimeError("Already connected to a different robot")
                if self.auth_key != auth_key:
                    raise RuntimeError("Already connected with a different auth key")
                return self.auth_response or {"type": "response.auth", "access": True}

            self.closing = False
            self.error = ""
            self.robot_url = url
            self.auth_key = auth_key
            try:
                websocket = await websockets.connect(url, max_size=None)
                self.websocket = websocket
                auth_request = {"type": "request.auth"}
                if auth_key:
                    auth_request["key"] = auth_key
                await websocket.send(json.dumps(auth_request))
                auth_response = await wait_for_auth(websocket)
            except Exception:
                with contextlib.suppress(Exception):
                    if self.websocket:
                        await self.websocket.close()
                self._reset_connection_state()
                raise
            self.auth_response = auth_response
            self.connected = True
            self.authenticated = True
            await self._send_unlocked({"type": "request.camera.start"})
            self.camera_started = True
            self.receive_task = asyncio.create_task(self._receive_loop())
            return auth_response

    async def ensure_connected(self, robot_ip: str, auth_key: str) -> None:
        await self.connect(robot_ip, auth_key)

    async def add_preview_client(self, client: aiohttp.web.WebSocketResponse) -> None:
        self.preview_clients.add(client)

    async def remove_preview_client(self, client: aiohttp.web.WebSocketResponse) -> None:
        self.preview_clients.discard(client)
        if not self.preview_clients and not self.recorder.is_recording:
            await self.close()

    async def start_recording(self, dialog: bool, attention: bool, users: bool, speaker: bool) -> None:
        if not self.connected:
            raise RuntimeError("Robot is not connected")
        if not self.camera_started:
            await self.send({"type": "request.camera.start"})
            self.camera_started = True
        if not self.audio_started:
            await self.send({
                "type": "request.audio.start",
                "sample_rate": AUDIO_RATE,
                "microphone": True,
                "speaker": speaker,
            })
            self.audio_started = True
        if dialog and not self.dialog_started:
            await self.send({"type": "request.dialog.start"})
            self.dialog_started = True
        if attention and not self.attention_started:
            await self.send({"type": "request.attend.status", "continuous": True})
            self.attention_started = True
        if users and not self.users_started:
            await self.send({"type": "request.users.start"})
            self.users_started = True

    async def stop_recording(self) -> None:
        if not self.connected:
            return
        with contextlib.suppress(Exception):
            if self.dialog_started:
                await self.send({"type": "request.dialog.stop"})
                self.dialog_started = False
            if self.attention_started:
                await self.send({"type": "request.attend.status", "continuous": False})
                self.attention_started = False
            if self.users_started:
                await self.send({"type": "request.users.stop"})
                self.users_started = False
            if self.audio_started:
                await self.send({"type": "request.audio.stop"})
                self.audio_started = False
        if not self.preview_clients:
            await self.close()

    async def close(self) -> None:
        if not self.websocket:
            self._reset_connection_state()
            return
        receive_task = self.receive_task
        self.closing = True
        with contextlib.suppress(Exception):
            if self.audio_started:
                await self.send({"type": "request.audio.stop"})
            if self.camera_started:
                await self.send({"type": "request.camera.stop"})
        with contextlib.suppress(Exception):
            await self.websocket.close()
        if receive_task:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await receive_task
        self._reset_connection_state()

    async def send(self, payload: dict[str, Any]) -> None:
        async with self.send_lock:
            await self._send_unlocked(payload)

    async def _send_unlocked(self, payload: dict[str, Any]) -> None:
        if not self.websocket:
            raise RuntimeError("Robot is not connected")
        await self.websocket.send(json.dumps(payload))

    async def _receive_loop(self) -> None:
        close_error = ""
        try:
            assert self.websocket is not None
            async for message in self.websocket:
                data = json.loads(message)
                if data.get("type") == "response.camera.data" and data.get("image"):
                    await self._broadcast_preview(data)
                await self.recorder.handle_event(data)
        except Exception as exc:
            if not self.closing:
                close_error = str(exc)
        finally:
            unexpected = not self.closing
            if unexpected and not close_error:
                close_error = "Robot websocket closed"
            self._reset_connection_state(keep_error=close_error)
            if unexpected:
                if self.recorder.is_recording:
                    await self.recorder.stop(close_error)
                await self._broadcast_preview({
                    "type": "backend.status",
                    "state": "disconnected",
                    "error": close_error,
                })

    async def _broadcast_preview(self, data: dict[str, Any]) -> None:
        stale: list[aiohttp.web.WebSocketResponse] = []
        for client in list(self.preview_clients):
            try:
                await client.send_json(data)
            except Exception:
                stale.append(client)
        for client in stale:
            self.preview_clients.discard(client)

    def _reset_connection_state(self, keep_error: str = "") -> None:
        self.websocket = None
        self.receive_task = None
        self.connected = False
        self.authenticated = False
        self.camera_started = False
        self.audio_started = False
        self.dialog_started = False
        self.attention_started = False
        self.users_started = False
        self.auth_response = None
        self.error = keep_error
        if not keep_error:
            self.robot_url = ""
            self.auth_key = ""
        self.closing = False


def normalize_robot_host(robot_ip: str) -> str:
    value = robot_ip.strip()
    if not value:
        raise ValueError("robot_ip is required")
    parsed = urlsplit(value if "://" in value else f"//{value}")
    host = parsed.hostname or value.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def websocket_url(robot_ip: str) -> str:
    value = robot_ip.strip()
    if value.startswith("ws://") or value.startswith("wss://"):
        return value if "/v1/events" in value else value.rstrip("/") + "/v1/events"
    host = normalize_robot_host(value)
    return f"ws://{host}:9000/v1/events"


async def wait_for_auth(websocket: Any) -> dict[str, Any]:
    while True:
        data = json.loads(await websocket.recv())
        if data.get("type") == "response.auth":
            if data.get("access") is True:
                return data
            raise RuntimeError("Robot authentication denied")


def next_output_path() -> Path:
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    stem = datetime.now().strftime("%Y%m%d-%H%M%S")
    folder = RECORDINGS_DIR / stem
    counter = 2
    while folder.exists():
        folder = RECORDINGS_DIR / f"{stem}-{counter}"
        counter += 1
    folder.mkdir(parents=True, exist_ok=False)
    return folder / "camera.mp4"


JOB = RecorderJob()
SESSION: RobotSession


async def start_robot_session(_: aiohttp.web.Application) -> None:
    global SESSION
    SESSION = RobotSession(JOB)


async def index(_: aiohttp.web.Request) -> aiohttp.web.Response:
    html_path = SCRIPT_DIR / "server_index.html"
    return aiohttp.web.FileResponse(html_path)


async def start(request: aiohttp.web.Request) -> aiohttp.web.Response:
    data = await request.json()
    robot_ip = (data.get("robot_ip") or "").strip()
    if not robot_ip:
        return aiohttp.web.json_response({"error": "robot_ip is required"}, status=400)
    auth_key = data.get("auth_key") or ""
    try:
        await SESSION.ensure_connected(robot_ip, auth_key)
        output_path = next_output_path()
        await JOB.start(
            output_path=output_path,
            speaker=True,
            dialog=bool(data.get("dialog")),
            attention=bool(data.get("attention")),
            users=bool(data.get("users")),
        )
        await SESSION.start_recording(
            dialog=bool(data.get("dialog")),
            attention=bool(data.get("attention")),
            users=bool(data.get("users")),
            speaker=True,
        )
    except Exception as exc:
        await JOB.stop(str(exc))
        return aiohttp.web.json_response({"error": str(exc)}, status=400)
    return aiohttp.web.json_response({"ok": True, "output_path": str(output_path)})


async def stop(_: aiohttp.web.Request) -> aiohttp.web.Response:
    await SESSION.stop_recording()
    await JOB.stop()
    return aiohttp.web.json_response({"ok": True, **JOB.status()})


async def status(_: aiohttp.web.Request) -> aiohttp.web.Response:
    data = JOB.status()
    data.update(SESSION.status())
    return aiohttp.web.json_response(data)


async def preview(request: aiohttp.web.Request) -> aiohttp.web.WebSocketResponse:
    websocket = aiohttp.web.WebSocketResponse(max_msg_size=0)
    await websocket.prepare(request)
    await SESSION.add_preview_client(websocket)
    try:
        async for message in websocket:
            if message.type == aiohttp.WSMsgType.TEXT:
                try:
                    data = json.loads(message.data)
                except json.JSONDecodeError:
                    await websocket.send_json({"type": "backend.error", "error": "Invalid JSON"})
                    continue
                if data.get("type") == "connect":
                    try:
                        auth_response = await SESSION.connect(
                            robot_ip=str(data.get("robot_ip") or ""),
                            auth_key=str(data.get("auth_key") or ""),
                        )
                    except Exception as exc:
                        await websocket.send_json({"type": "backend.error", "error": str(exc)})
                        continue
                    await websocket.send_json(auth_response)
                elif data.get("type") == "disconnect":
                    break
            elif message.type == aiohttp.WSMsgType.ERROR:
                break
    finally:
        await SESSION.remove_preview_client(websocket)
    return websocket


def format_size(size: int) -> str:
    if size >= 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024 * 1024):.1f} GB"
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"


def format_recording_name(folder_name: str) -> str:
    try:
        timestamp = datetime.strptime(folder_name[:15], "%Y%m%d-%H%M%S")
    except ValueError:
        return folder_name
    suffix = folder_name[15:]
    return timestamp.strftime("%Y-%m-%d %H:%M:%S") + suffix


def list_recording_entries() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    if not RECORDINGS_DIR.exists():
        return entries
    for folder in sorted(RECORDINGS_DIR.iterdir(), reverse=True):
        if not folder.is_dir() or folder.name.startswith(".") or folder.name == "__pycache__":
            continue
        video = folder / "camera.mp4"
        if not video.exists() or not video.is_file():
            continue
        stat = video.stat()
        entries.append(
            {
                "id": folder.name,
                "name": format_recording_name(folder.name),
                "size": format_size(stat.st_size),
                "modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "video_url": f"/recordings/{folder.name}/camera.mp4",
            }
        )
    return entries


def recording_folder(recording_id: Any) -> Path:
    if not isinstance(recording_id, str):
        raise ValueError("Recording id must be a string")
    if not recording_id or "/" in recording_id or "\\" in recording_id or recording_id.startswith("."):
        raise ValueError(f"Invalid recording id: {recording_id!r}")
    folder = (RECORDINGS_DIR / recording_id).resolve()
    if folder.parent != RECORDINGS_DIR.resolve():
        raise ValueError(f"Invalid recording id: {recording_id!r}")
    return folder


def waveform_cache_payload(folder: Path) -> dict[str, Any]:
    video = folder / "camera.mp4"
    cache = folder / "waveform.json"
    stat = video.stat()

    if cache.exists() and cache.stat().st_mtime >= stat.st_mtime:
        try:
            with cache.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            if data.get("source_size") == stat.st_size and data.get("source_mtime") == stat.st_mtime:
                return data
        except (OSError, json.JSONDecodeError):
            pass

    command = [
        "ffmpeg",
        "-i",
        str(video),
        "-vn",
        "-f",
        "s16le",
        "-ac",
        "2",
        "-ar",
        str(WAVEFORM_SAMPLE_RATE),
        "pipe:",
    ]
    completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace") or "ffmpeg failed"
        raise RuntimeError(message)

    samples = np.frombuffer(completed.stdout, dtype="<i2")
    if len(samples) % 2:
        samples = samples[:-1]
    samples = samples.reshape((-1, 2)) if len(samples) else np.zeros((0, 2), dtype="<i2")

    bucket_size = max(1, int(WAVEFORM_SAMPLE_RATE * WAVEFORM_BUCKET_SECONDS))
    bucket_count = (len(samples) + bucket_size - 1) // bucket_size
    channels: list[dict[str, Any]] = []
    for index, name in enumerate(("Microphone", "Speaker")):
        points: list[list[float]] = []
        for bucket in range(bucket_count):
            chunk = samples[bucket * bucket_size : (bucket + 1) * bucket_size, index]
            if len(chunk) == 0:
                points.append([0.0, 0.0])
            else:
                points.append([
                    round(float(chunk.min()) / 32768.0, 4),
                    round(float(chunk.max()) / 32768.0, 4),
                ])
        channels.append({"name": name, "points": points})

    data = {
        "version": 1,
        "sample_rate": WAVEFORM_SAMPLE_RATE,
        "bucket_seconds": WAVEFORM_BUCKET_SECONDS,
        "duration": len(samples) / WAVEFORM_SAMPLE_RATE,
        "source_size": stat.st_size,
        "source_mtime": stat.st_mtime,
        "channels": channels,
    }

    tmp = cache.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, separators=(",", ":"))
    tmp.replace(cache)
    return data


def load_recording_metadata(folder: Path) -> dict[str, Any]:
    path = folder / "recording.json"
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def recording_origin_from_folder(folder: Path) -> float | None:
    try:
        timestamp = datetime.strptime(folder.name[:15], "%Y%m%d-%H%M%S")
    except ValueError:
        return None
    return timestamp.timestamp()


def dialog_payload(folder: Path) -> dict[str, Any]:
    path = folder / "dialog.jsonl"
    if not path.exists() or not path.is_file():
        return {"turns": [], "origin": None, "origin_source": "none"}

    raw_turns: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                raw_turns.append(item)

    metadata = load_recording_metadata(folder)
    origin = normalize_robot_timestamp(metadata.get("timestamp_origin"))
    origin_source = "recording"
    if origin is None:
        origin = recording_origin_from_folder(folder)
        origin_source = "folder" if origin is not None else "none"

    turns: list[dict[str, Any]] = []
    for index, turn in enumerate(raw_turns):
        start_ts = normalize_robot_timestamp(turn.get("start_time") or turn.get("timestamp"))
        end_ts = normalize_robot_timestamp(turn.get("end_time") or turn.get("timestamp"))
        if start_ts is None:
            continue
        if end_ts is None or end_ts < start_ts:
            end_ts = start_ts
        video_start = max(0.0, start_ts - origin) if origin is not None else 0.0
        video_end = max(video_start, end_ts - origin) if origin is not None else video_start
        turns.append(
            {
                "index": index,
                "role": str(turn.get("role") or turn.get("speaker") or ""),
                "speaker": str(turn.get("speaker") or ""),
                "text": str(turn.get("text") or ""),
                "start_time": start_ts,
                "end_time": end_ts,
                "video_start": video_start,
                "video_end": video_end,
                "timestamp": normalize_robot_timestamp(turn.get("timestamp")),
                "raw": turn,
            }
        )

    return {"turns": turns, "origin": origin, "origin_source": origin_source}


async def recordings(_: aiohttp.web.Request) -> aiohttp.web.Response:
    return aiohttp.web.json_response({"recordings": list_recording_entries()})


async def recording_waveform(request: aiohttp.web.Request) -> aiohttp.web.Response:
    recording_id = request.match_info["recording"]
    try:
        folder = recording_folder(recording_id)
    except ValueError:
        raise aiohttp.web.HTTPNotFound()
    video = folder / "camera.mp4"
    if not video.exists() or not video.is_file():
        raise aiohttp.web.HTTPNotFound()
    try:
        data = await asyncio.to_thread(waveform_cache_payload, folder)
    except RuntimeError as exc:
        return aiohttp.web.json_response({"error": str(exc)}, status=500)
    return aiohttp.web.json_response(data)


async def recording_dialog(request: aiohttp.web.Request) -> aiohttp.web.Response:
    recording_id = request.match_info["recording"]
    try:
        folder = recording_folder(recording_id)
    except ValueError:
        raise aiohttp.web.HTTPNotFound()
    return aiohttp.web.json_response(dialog_payload(folder))


async def delete_recordings(request: aiohttp.web.Request) -> aiohttp.web.Response:
    data = await request.json()
    ids = data.get("ids")
    if not isinstance(ids, list) or not ids:
        return aiohttp.web.json_response({"error": "ids must be a non-empty list"}, status=400)

    active_recording = JOB.output_path.parent.name if JOB.state == "recording" and JOB.output_path else ""
    if active_recording and active_recording in ids:
        return aiohttp.web.json_response({"error": "Cannot delete the active recording"}, status=409)

    deleted: list[str] = []
    missing: list[str] = []
    try:
        folders = [(recording_id, recording_folder(recording_id)) for recording_id in ids]
    except ValueError as exc:
        return aiohttp.web.json_response({"error": str(exc)}, status=400)

    for recording_id, folder in folders:
        video = folder / "camera.mp4"
        if not folder.is_dir() or not video.is_file():
            missing.append(recording_id)
            continue
        shutil.rmtree(folder)
        deleted.append(recording_id)

    return aiohttp.web.json_response({"deleted": deleted, "missing": missing})


async def recording_video(request: aiohttp.web.Request) -> aiohttp.web.StreamResponse:
    recording_id = request.match_info["recording"]
    try:
        folder = recording_folder(recording_id)
    except ValueError:
        raise aiohttp.web.HTTPNotFound()
    path = folder / "camera.mp4"
    if not path.exists() or not path.is_file():
        raise aiohttp.web.HTTPNotFound()
    return aiohttp.web.FileResponse(path)


def create_app() -> aiohttp.web.Application:
    app = aiohttp.web.Application()
    app.on_startup.append(start_robot_session)
    app.router.add_get("/", index)
    app.router.add_post("/api/start", start)
    app.router.add_post("/api/stop", stop)
    app.router.add_get("/api/status", status)
    app.router.add_get("/api/preview", preview)
    app.router.add_get("/api/recordings", recordings)
    app.router.add_get("/api/recordings/{recording}/waveform", recording_waveform)
    app.router.add_get("/api/recordings/{recording}/dialog", recording_dialog)
    app.router.add_post("/api/recordings/delete", delete_recordings)
    app.router.add_get("/recordings/{recording}/camera.mp4", recording_video)
    return app


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    return parser.parse_args()


def main() -> None:
    if shutil.which("ffmpeg") is None:
        raise SystemExit("ffmpeg binary not found on PATH")
    args = parse_args()
    aiohttp.web.run_app(create_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
