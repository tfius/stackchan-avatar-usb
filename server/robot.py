"""Connection to one StackChan robot and a small pub/sub hub for its media.

The robot is a WebSocket *client*: its firmware connects to
``{server_url}/stackChan/ws`` (see firmware/main/hal/hal_ws_avatar.cpp).
Every binary message is framed as ``[type:1][length:4 big-endian][payload]``.
The same messages can also arrive over USB (see usb_link.py, AVATAR.USB app).
"""

from __future__ import annotations

import asyncio
import json
import logging
import struct
import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Awaitable, Callable

from aiohttp import web

log = logging.getLogger("robot")

# Servo limits from firmware/main/hal/hal_servo.cpp, in tenths of a degree.
YAW_MIN, YAW_MAX = -1280, 1280
PITCH_MIN, PITCH_MAX = 30, 870
SPEED_MAX = 1000

# Mic stream format sent by our firmware patch (DataType.Pcm).
PCM_SAMPLE_RATE = 24000


class DataType(IntEnum):
    Opus = 0x01
    Jpeg = 0x02
    ControlAvatar = 0x03
    ControlMotion = 0x04
    StartCameraStream = 0x05
    StopCameraStream = 0x06
    TextMessage = 0x07
    SetDeviceName = 0x0D
    GetDeviceName = 0x0E
    HeartbeatPing = 0x10
    HeartbeatPong = 0x11
    VideoModeOn = 0x12
    VideoModeOff = 0x13
    DanceSequence = 0x14
    StartAudioStream = 0x18
    StopAudioStream = 0x19
    Pcm = 0x1C  # added by our firmware patch: raw int16 LE mono mic audio
    PcmPlay = 0x1D  # added by our firmware patch: raw int16 LE mono audio for the speaker
    StreamConfig = 0x1E  # added by our firmware patch: [interval ms: u16 BE][jpeg quality: u8]
    FaceTrack = 0x1F  # added by our firmware patch: face tracker JSON, robot -> server
    FaceTrackCtl = 0x20  # added by our firmware patch: {"enabled"?, "tune"?} server -> robot


def frame(kind: DataType, payload: bytes = b"") -> bytes:
    return struct.pack(">BI", int(kind), len(payload)) + payload


def clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(value)))


class Topic:
    """Fan-out of the latest items to any number of async subscribers.

    Slow subscribers drop old items instead of blocking the robot link.
    """

    def __init__(self, maxsize: int = 4):
        self._subs: set[asyncio.Queue] = set()
        self._maxsize = maxsize
        self.latest = None

    def publish(self, item) -> None:
        self.latest = item
        for q in self._subs:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(item)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(self._maxsize)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)


Sender = Callable[[bytes], Awaitable[bool]]


@dataclass
class RobotState:
    connected: bool = False
    link: str | None = None  # active link: "wifi" or "usb"
    links: list = field(default_factory=list)  # all links with a live robot
    prefer: str = "auto"  # "auto" (USB first), "usb" or "wifi"
    # Camera settings per link; the active link's values are sent to the robot.
    # half: the robot streams 160x120 instead of 320x240 (4x cheaper to encode; leaves CPU for face tracking).
    stream: dict = field(default_factory=lambda: {"usb": {"fps": 15, "quality": 30, "half": True},
                                                  "wifi": {"fps": 4, "quality": 20, "half": True}})
    address: str | None = None
    connected_at: float | None = None
    camera: bool = False
    audio: bool = False
    yaw: int = 0
    pitch: int = 450
    frames: int = 0
    fps: float = 0.0
    audio_packets: int = 0
    last_text: str | None = None
    device_name: str | None = None
    face: dict | None = None  # latest face-tracker sample (box, vectors, name once recognition exists)
    track: dict | None = None  # face-tracker stats and tuning, about once a second

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["links"] = list(self.links)
        return d


@dataclass
class Robot:
    state: RobotState = field(default_factory=RobotState)
    frames: Topic = field(default_factory=lambda: Topic(2))
    audio: Topic = field(default_factory=lambda: Topic(32))
    events: Topic = field(default_factory=lambda: Topic(64))
    _links: dict = field(default_factory=dict)  # link name -> (address, sender)
    _send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _frame_times: list = field(default_factory=list)
    _play_task: asyncio.Task | None = None
    _last_rx: float = 0.0

    # ------------------------------------------------------------- robot link
    async def attach(self, link: str, address: str, sender: Sender) -> None:
        """A transport (WiFi WebSocket or USB serial) has a live robot behind it."""
        self._links[link] = (address, sender)
        log.info("robot reachable over %s (%s)", link, address)
        self._emit("link_up", link=link, address=address)
        await self._choose_link()

    def detach(self, sender: Sender) -> None:
        for name, (_, s) in list(self._links.items()):
            if s is sender:
                del self._links[name]
                log.info("robot no longer reachable over %s", name)
                self._emit("link_down", link=name)
        asyncio.get_event_loop().create_task(self._choose_link())

    def _pick(self) -> str | None:
        order = {"usb": ["usb", "wifi"], "wifi": ["wifi", "usb"]}.get(self.state.prefer, ["usb", "wifi"])
        return next((n for n in order if n in self._links), None)

    @property
    def _sender(self) -> Sender | None:
        link = self.state.link
        return self._links[link][1] if link in self._links else None

    async def _choose_link(self) -> None:
        self.state.links = sorted(self._links)
        new = self._pick()
        if new == self.state.link and new is not None:
            return
        self.state.link = new
        self.state.connected = new is not None
        if new is None:
            self.state.address = None
            self._emit("disconnected")
            return
        self.state.address = self._links[new][0]
        self.state.connected_at = time.time()
        log.info("active link: %s", new)
        self._emit("connected", link=new, address=self.state.address)
        # The robot sends media over the link that last asked for it, so re-ask here.
        await self.send_stream_config()
        if self.state.camera:
            await self.send(DataType.StartCameraStream)
        if self.state.audio:
            await self.send(DataType.StartAudioStream)
        await self.send(DataType.GetDeviceName)

    async def prefer(self, link: str) -> None:
        if link not in ("auto", "usb", "wifi"):
            raise ValueError("link must be auto, usb or wifi")
        self.state.prefer = link
        await self._choose_link()

    async def set_stream(self, fps: float | None = None, quality: int | None = None,
                         half: bool | None = None) -> dict:
        cfg = self.state.stream[self.state.link or "usb"]
        if half is not None:
            cfg["half"] = bool(half)
        if fps is not None:
            cfg["fps"] = max(0.5, min(30.0, float(fps)))
        if quality is not None:
            cfg["quality"] = clamp(quality, 5, 90)
        await self.send_stream_config()
        return cfg

    async def send_stream_config(self) -> bool:
        cfg = self.state.stream[self.state.link or "usb"]
        interval = clamp(round(1000 / cfg["fps"]), 30, 2000)
        return await self.send(DataType.StreamConfig,
                               struct.pack(">HBB", interval, cfg["quality"], 2 if cfg.get("half", True) else 1))

    async def handle(self, request: web.Request) -> web.WebSocketResponse:
        """WiFi transport: the robot's WebSocket client connects here."""
        ws = web.WebSocketResponse(heartbeat=None, max_msg_size=1024 * 1024)
        await ws.prepare(request)

        async def sender(data: bytes) -> bool:
            if ws.closed:
                return False
            try:
                await ws.send_bytes(data)
                return True
            except (ConnectionResetError, RuntimeError):
                return False

        log.info("robot WebSocket from %s (auth=%r)", request.remote, request.headers.get("Authorization"))
        pinger = asyncio.create_task(self._ping_loop(ws))
        try:
            await self.attach("wifi", request.remote or "?", sender)
            async for msg in ws:
                if msg.type == web.WSMsgType.BINARY:
                    self._on_binary(msg.data)
                elif msg.type == web.WSMsgType.TEXT:
                    self.state.last_text = msg.data
                    log.info("robot text: %s", msg.data)
                    self._emit("text", text=msg.data)
        finally:
            pinger.cancel()
            self.detach(sender)
            log.info("robot WebSocket closed (close code %s, exception %r)", ws.close_code, ws.exception())
        return ws

    async def _ping_loop(self, ws: web.WebSocketResponse) -> None:
        while not ws.closed:
            await asyncio.sleep(5)
            await self.send(DataType.HeartbeatPing)

    def on_binary(self, data: bytes) -> None:
        self._on_binary(data)

    def _on_binary(self, data: bytes) -> None:
        if len(data) < 1:
            return
        # The USB port stays open while the robot reboots or sits in the launcher, so a link "reconnect" is
        # invisible. When packets resume after a long silence, re-send what we asked for (camera, mic, config).
        now = time.monotonic()
        if self._last_rx and now - self._last_rx > 12:
            log.info("robot back after %.0f s of silence; re-sending stream requests", now - self._last_rx)
            asyncio.get_event_loop().create_task(self._resync())
        self._last_rx = now
        kind = data[0]
        payload = data[5:] if len(data) >= 5 else b""
        if kind == DataType.Jpeg:
            now = time.time()
            self._frame_times = [t for t in self._frame_times if now - t < 3] + [now]
            self.state.frames += 1
            self.state.fps = round(len(self._frame_times) / 3, 1)
            self.frames.publish(payload)
        elif kind == DataType.Pcm:
            self.state.audio_packets += 1
            self.audio.publish(payload)
        elif kind == DataType.FaceTrack:
            self._on_face_track(payload)
        elif kind == DataType.GetDeviceName:
            self.state.device_name = payload.decode(errors="replace")
        elif kind == DataType.HeartbeatPong:
            pass
        else:
            log.debug("robot binary type=0x%02x len=%d", kind, len(payload))

    def _on_face_track(self, payload: bytes) -> None:
        try:
            d = json.loads(payload)
        except ValueError:
            log.debug("bad FaceTrack payload: %r", payload[:80])
            return
        if d.get("t") == "a":  # what the robot hears while tracking is off
            self.events.publish({"event": "hear", "time": time.time(), "au": d.get("au"), "ph": d.get("ph")})
            return
        if d.get("t") == "s":
            prev = self.state.track or {}
            if d.get("on") != prev.get("on"):
                log.info("face tracking %s", "on" if d.get("on") else "off")
            if d.get("lost", 0) > prev.get("lost", 0) and prev:
                log.info("face lost (x%d)", d["lost"])
            self.state.track = d
            self._emit("track")
            return
        if self.state.face and bool(d.get("face")) != bool(self.state.face.get("face")):
            log.info("face %s", "found" if d.get("face") else "gone")
        self.state.face = d
        # The tracker moves the head, so keep our pose in step with it.
        self.state.yaw = round(d.get("yaw", self.state.yaw / 10) * 10)
        self.state.pitch = round(d.get("pitch", self.state.pitch / 10) * 10)
        # High-rate and small: published without the full state.
        self.events.publish({"event": "face", "time": time.time(), "face": d})

    async def _resync(self) -> None:
        await self.send_stream_config()
        if self.state.camera:
            await self.send(DataType.StartCameraStream)
        if self.state.audio:
            await self.send(DataType.StartAudioStream)
        await self.send(DataType.GetDeviceName)

    def _emit(self, event: str, **data) -> None:
        self.events.publish({"event": event, "time": time.time(), **data, "state": self.state.to_dict()})

    async def send(self, kind: DataType, payload: bytes = b"") -> bool:
        sender = self._sender
        if sender is None:
            return False
        async with self._send_lock:
            return await sender(frame(kind, payload))

    async def send_json(self, kind: DataType, obj: dict) -> bool:
        return await self.send(kind, json.dumps(obj, separators=(",", ":")).encode())

    # -------------------------------------------------------------- commands
    async def move(self, yaw: int | None = None, pitch: int | None = None, speed: int = 600) -> dict:
        """Absolute head pose in tenths of a degree. Omitted axes stay put."""
        speed = clamp(speed, 0, SPEED_MAX)
        cmd: dict = {}
        if yaw is not None:
            self.state.yaw = clamp(yaw, YAW_MIN, YAW_MAX)
            cmd["yawServo"] = {"angle": self.state.yaw, "speed": speed}
        if pitch is not None:
            self.state.pitch = clamp(pitch, PITCH_MIN, PITCH_MAX)
            cmd["pitchServo"] = {"angle": self.state.pitch, "speed": speed}
        if cmd:
            await self.send_json(DataType.ControlMotion, cmd)
            self._emit("move", yaw=self.state.yaw, pitch=self.state.pitch)
        return {"yaw": self.state.yaw, "pitch": self.state.pitch}

    async def nudge(self, dyaw: int = 0, dpitch: int = 0, speed: int = 600) -> dict:
        return await self.move(self.state.yaw + dyaw, self.state.pitch + dpitch, speed)

    async def home(self, speed: int = 400) -> dict:
        return await self.move(0, 450, speed)

    async def track(self, enabled: bool | None = None, tune: dict | None = None, dance: str | None = None) -> bool:
        """Turn on-device face tracking on/off and/or change its live tuning (see firmware FaceTracker::Tuning)."""
        obj: dict = {}
        if enabled is not None:
            obj["enabled"] = bool(enabled)
        if tune:
            obj["tune"] = tune
        if dance in ("on", "off", "auto"):
            obj["dance"] = dance  # dance now / stop until the music ends / automatic
        return await self.send_json(DataType.FaceTrackCtl, obj)

    async def avatar(self, obj: dict) -> bool:
        """Raw face control: {"leftEye": {...}, "rightEye": {...}, "mouth": {...}}."""
        return await self.send_json(DataType.ControlAvatar, obj)

    async def say(self, content: str, name: str = "Mac") -> bool:
        """Shows a text message bubble on the robot (AVATAR app)."""
        return await self.send_json(DataType.TextMessage, {"name": name, "content": content})

    async def camera(self, on: bool) -> bool:
        self.state.camera = on
        self._emit("camera", on=on)
        return await self.send(DataType.StartCameraStream if on else DataType.StopCameraStream)

    async def mic(self, on: bool) -> bool:
        self.state.audio = on
        self._emit("audio", on=on)
        return await self.send(DataType.StartAudioStream if on else DataType.StopAudioStream)

    async def play_pcm(self, pcm: bytes) -> float:
        """Plays int16 LE mono PCM at PCM_SAMPLE_RATE on the robot speaker. Returns seconds.

        A new clip replaces one that is still playing."""
        if self._play_task and not self._play_task.done():
            self._play_task.cancel()
        self._play_task = asyncio.create_task(self._stream_pcm(pcm))
        return len(pcm) / 2 / PCM_SAMPLE_RATE

    async def _stream_pcm(self, pcm: bytes) -> None:
        chunk = PCM_SAMPLE_RATE // 25 * 2  # 40 ms
        lead = 0.3  # keep ~300 ms queued on the robot (it holds up to 2 s)
        start = time.monotonic()
        self._emit("speaking", seconds=len(pcm) / 2 / PCM_SAMPLE_RATE)
        for i, off in enumerate(range(0, len(pcm), chunk)):
            due = start + i * 0.04 - lead
            delay = due - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            if not await self.send(DataType.PcmPlay, pcm[off:off + chunk]):
                if self._sender is None:
                    break
                log.warning("speech chunk %d not delivered; continuing", i)  # one slow write must not end the clip
        self._emit("spoke")
