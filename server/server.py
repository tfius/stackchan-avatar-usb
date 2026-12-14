"""StackChan control server.

    python server.py [--host 0.0.0.0] [--port 12800]

- The robot connects to   ws://<this-mac>:<port>/stackChan/ws   (AVATAR app, WiFi)
  or over the USB cable    (AVATAR.USB app; --usb auto|/dev/cu.usbmodemXXX|off)
- Browser UI:             http://localhost:<port>/
- REST API for CLI/models: /api/...   (see README.md)

The UI and API are open to this Mac only. Other devices need the token
(--token or STACKCHAN_TOKEN): open http://<mac>:<port>/?token=... once, or send
"Authorization: Bearer ..." from scripts. The robot endpoint stays open on the LAN.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import ipaddress
import json
import logging
import os
import secrets
import subprocess
import tempfile
import wave
from pathlib import Path

from aiohttp import web

from robot import PCM_SAMPLE_RATE, DataType, Robot
from usb_link import UsbLink

log = logging.getLogger("server")
STATIC = Path(__file__).parent / "static"
ROBOT_KEY = web.AppKey("robot", Robot)
TOKEN_KEY = web.AppKey("token", str)
USB_KEY = web.AppKey("usb", UsbLink)
COOKIE = "stackchan_token"


def robot_of(request: web.Request) -> Robot:
    return request.app[ROBOT_KEY]


async def body(request: web.Request) -> dict:
    if request.can_read_body:
        try:
            return await request.json()
        except json.JSONDecodeError:
            raise web.HTTPBadRequest(text="body must be JSON")
    return dict(request.query)


def as_int(d: dict, key: str, default=None):
    v = d.get(key, default)
    return None if v is None else int(v)


def as_bool(v) -> bool:
    return str(v).lower() in ("1", "true", "on", "yes")


# ------------------------------------------------------------------ REST API
async def api_status(request):
    return web.json_response(robot_of(request).state.to_dict())


async def api_move(request):
    d = await body(request)
    r = await robot_of(request).move(as_int(d, "yaw"), as_int(d, "pitch"), as_int(d, "speed", 600))
    return web.json_response(r)


async def api_nudge(request):
    d = await body(request)
    r = await robot_of(request).nudge(as_int(d, "yaw", 0), as_int(d, "pitch", 0), as_int(d, "speed", 600))
    return web.json_response(r)


async def api_home(request):
    return web.json_response(await robot_of(request).home())


async def api_camera(request):
    d = await body(request)
    ok = await robot_of(request).camera(as_bool(d.get("on", True)))
    return web.json_response({"sent": ok})


async def api_mic(request):
    d = await body(request)
    ok = await robot_of(request).mic(as_bool(d.get("on", True)))
    return web.json_response({"sent": ok})


async def api_say(request):
    d = await body(request)
    ok = await robot_of(request).say(str(d.get("text", "")), str(d.get("name", "Mac")))
    return web.json_response({"sent": ok})


def to_pcm(audio: bytes, suffix: str = ".wav") -> bytes:
    """Any audio macOS can read -> int16 LE mono PCM at the robot's sample rate (via afconvert)."""
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp) / f"in{suffix}", Path(tmp) / "out.wav"
        src.write_bytes(audio)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{PCM_SAMPLE_RATE}", "-c", "1", str(src), str(dst)],
                       check=True, capture_output=True)
        with wave.open(str(dst)) as w:
            return w.readframes(w.getnframes())


def tts(text: str, voice: str | None = None) -> bytes:
    """Text -> PCM using macOS `say`. Swap in a local model (e.g. Kokoro via mlx-audio) here later."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "speech.aiff"
        subprocess.run(["say", *(["-v", voice] if voice else []), "-o", str(out), text], check=True, capture_output=True)
        return to_pcm(out.read_bytes(), ".aiff")


async def api_play(request):
    """Play an audio file (WAV/MP3/AIFF/M4A body) on the robot speaker."""
    data = await request.read()
    if not data:
        raise web.HTTPBadRequest(text="send the audio file as the request body")
    suffix = "." + request.query.get("format", "wav").lstrip(".")
    try:
        pcm = await asyncio.to_thread(to_pcm, data, suffix)
    except subprocess.CalledProcessError as e:
        raise web.HTTPBadRequest(text=f"cannot decode audio: {e.stderr.decode(errors='replace')}")
    seconds = await robot_of(request).play_pcm(pcm)
    return web.json_response({"seconds": round(seconds, 2), "sent": robot_of(request).state.connected})


async def api_speak(request):
    """Speak text on the robot: {"text": "...", "voice": "Samantha"?}."""
    d = await body(request)
    text = str(d.get("text", "")).strip()
    if not text:
        raise web.HTTPBadRequest(text="text is required")
    pcm = await asyncio.to_thread(tts, text, d.get("voice"))
    seconds = await robot_of(request).play_pcm(pcm)
    return web.json_response({"seconds": round(seconds, 2), "sent": robot_of(request).state.connected})


async def api_link(request):
    """{"prefer": "auto"|"usb"|"wifi"} picks which link carries commands and media."""
    d = await body(request)
    try:
        await robot_of(request).prefer(str(d.get("prefer", "auto")))
    except ValueError as e:
        raise web.HTTPBadRequest(text=str(e))
    s = robot_of(request).state
    return web.json_response({"prefer": s.prefer, "link": s.link, "links": s.links})


async def api_stream(request):
    """{"fps": 15, "quality": 30, "half": true} for the active link."""
    d = await body(request)
    half = as_bool(d["half"]) if "half" in d else None
    cfg = await robot_of(request).set_stream(d.get("fps"), as_int(d, "quality"), half)
    return web.json_response(cfg)


async def api_usb(request):
    """{"release": true} frees the USB port (e.g. for flashing); {"release": false} takes it back."""
    usb = request.app.get(USB_KEY)
    if usb is None:
        raise web.HTTPNotFound(text="USB link disabled (--usb off)")
    d = await body(request)
    usb.pause(as_bool(d.get("release", True)))
    return web.json_response({"released": usb._paused, "port": usb.port})


async def api_track(request):
    """{"enabled"?, "tune"?: {...}, "dance"?: "on"|"off"|"auto"} - on-device face tracking."""
    d = await body(request)
    enabled = as_bool(d["enabled"]) if "enabled" in d else None
    ok = await robot_of(request).track(enabled, d.get("tune"), d.get("dance"))
    s = robot_of(request).state
    return web.json_response({"sent": ok, "track": s.track, "face": s.face})


async def api_avatar(request):
    ok = await robot_of(request).avatar(await body(request))
    return web.json_response({"sent": ok})


async def api_frame(request):
    """Latest camera frame as JPEG (start the camera first)."""
    jpeg = robot_of(request).frames.latest
    if not jpeg:
        raise web.HTTPNotFound(text="no frame yet - is the camera on?")
    return web.Response(body=jpeg, content_type="image/jpeg", headers={"Cache-Control": "no-store"})


async def api_mjpeg(request):
    """Live MJPEG stream - works in <img>, VLC, ffmpeg, OpenCV."""
    robot = robot_of(request)
    resp = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace; boundary=frame",
                                       "Cache-Control": "no-store"})
    await resp.prepare(request)
    q = robot.frames.subscribe()
    try:
        while True:
            jpeg = await q.get()
            await resp.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpeg))
            await resp.write(jpeg + b"\r\n")
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        robot.frames.unsubscribe(q)
    return resp


async def api_record(request):
    """Record N seconds of mic audio and return a WAV (start the mic first)."""
    robot = robot_of(request)
    seconds = min(float(request.query.get("seconds", 5)), 120)
    q = robot.audio.subscribe()
    pcm = bytearray()
    target = int(seconds * PCM_SAMPLE_RATE * 2)
    try:
        async with asyncio.timeout(seconds + 5):
            while len(pcm) < target:
                pcm += await q.get()
    except TimeoutError:
        pass
    finally:
        robot.audio.unsubscribe(q)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(PCM_SAMPLE_RATE)
        w.writeframes(bytes(pcm[:target]))
    return web.Response(body=buf.getvalue(), content_type="audio/wav")


async def api_events(request):
    """Server-sent events with robot state changes (for scripts and agents)."""
    robot = robot_of(request)
    resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store"})
    await resp.prepare(request)
    q = robot.events.subscribe()
    try:
        await resp.write(f"data: {json.dumps({'event': 'state', 'state': robot.state.to_dict()})}\n\n".encode())
        while True:
            ev = await q.get()
            await resp.write(f"data: {json.dumps(ev)}\n\n".encode())
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        robot.events.unsubscribe(q)
    return resp


# ---------------------------------------------------------------- browser UI
async def ui_ws(request):
    """Browser link. Server -> UI: binary [type:1][payload] (0x02 JPEG, 0x1C PCM) and JSON state.
    UI -> server: JSON {"cmd": "move"|"nudge"|"home"|"camera"|"mic"|"say"|"avatar"|"track", ...}."""
    robot = robot_of(request)
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    frames, audio, events = robot.frames.subscribe(), robot.audio.subscribe(), robot.events.subscribe()

    async def pump(q, prefix: bytes | None):
        try:
            while not ws.closed:
                item = await q.get()
                if prefix is None:
                    await ws.send_json(item)
                else:
                    await ws.send_bytes(prefix + item)
        except ConnectionResetError:
            pass

    async def state_loop():
        try:
            while not ws.closed:
                await ws.send_json({"event": "state", "state": robot.state.to_dict()})
                await asyncio.sleep(1)
        except ConnectionResetError:
            pass

    tasks = [asyncio.create_task(c) for c in (pump(frames, bytes([DataType.Jpeg])),
                                              pump(audio, bytes([DataType.Pcm])),
                                              pump(events, None), state_loop())]
    try:
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            try:
                d = json.loads(msg.data)
                cmd = d.get("cmd")
                if cmd == "move":
                    await robot.move(d.get("yaw"), d.get("pitch"), d.get("speed", 600))
                elif cmd == "nudge":
                    await robot.nudge(d.get("yaw", 0), d.get("pitch", 0), d.get("speed", 600))
                elif cmd == "home":
                    await robot.home()
                elif cmd == "camera":
                    await robot.camera(bool(d.get("on")))
                elif cmd == "mic":
                    await robot.mic(bool(d.get("on")))
                elif cmd == "say":
                    await robot.say(str(d.get("text", "")))
                elif cmd == "link":
                    await robot.prefer(str(d.get("prefer", "auto")))
                elif cmd == "track":
                    await robot.track(d.get("enabled"), d.get("tune"), d.get("dance"))
                elif cmd == "stream":
                    await robot.set_stream(d.get("fps"), d.get("quality"), d.get("half"))
                elif cmd == "speak":
                    text = str(d.get("text", "")).strip()
                    if text:
                        await robot.play_pcm(await asyncio.to_thread(tts, text, d.get("voice")))
                elif cmd == "avatar":
                    await robot.avatar(d.get("data", {}))
            except (ValueError, TypeError) as e:
                log.warning("bad UI command %r: %s", msg.data, e)
    finally:
        for t in tasks:
            t.cancel()
        robot.frames.unsubscribe(frames)
        robot.audio.unsubscribe(audio)
        robot.events.unsubscribe(events)
    return ws


def is_local(request: web.Request) -> bool:
    try:
        return ipaddress.ip_address(request.remote or "").is_loopback
    except ValueError:
        return False


@web.middleware
async def auth(request: web.Request, handler):
    # The robot endpoint must stay reachable from the LAN; everything else is for us.
    if request.path.startswith("/stackChan/") or is_local(request):
        return await handler(request)
    token = request.app[TOKEN_KEY]
    given = (request.query.get("token") or request.cookies.get(COOKIE)
             or request.headers.get("Authorization", "").removeprefix("Bearer ").strip())
    if not token or not secrets.compare_digest(given, token):
        raise web.HTTPUnauthorized(text="StackChan control: open from this Mac, or add ?token=... (see server log)")
    resp = await handler(request)
    if request.query.get("token") and isinstance(resp, web.StreamResponse) and not resp.prepared:
        resp.set_cookie(COOKIE, token, httponly=True, samesite="Strict", max_age=30 * 86400)
    return resp


async def index(request):
    return web.FileResponse(STATIC / "index.html")


async def stackchan_fallback(request):
    # Other cloud endpoints the firmware may call against the same base URL.
    log.info("unhandled robot HTTP %s %s", request.method, request.path)
    return web.json_response({"code": 404, "msg": "not implemented by local server", "data": None}, status=404)


def make_app(token: str = "", usb: str = "auto") -> web.Application:
    app = web.Application(middlewares=[auth])
    robot = Robot()
    app[ROBOT_KEY] = robot
    app[TOKEN_KEY] = token
    if usb != "off":
        link = UsbLink(robot, usb)
        app[USB_KEY] = link

        async def usb_task(app):
            task = asyncio.create_task(link.run())
            yield
            task.cancel()

        app.cleanup_ctx.append(usb_task)
    app.add_routes([
        web.get("/stackChan/ws", robot.handle),
        web.get("/", index),
        web.get("/ws", ui_ws),
        web.get("/api/status", api_status),
        web.post("/api/move", api_move),
        web.post("/api/nudge", api_nudge),
        web.post("/api/home", api_home),
        web.post("/api/camera", api_camera),
        web.post("/api/mic", api_mic),
        web.post("/api/say", api_say),
        web.post("/api/avatar", api_avatar),
        web.post("/api/track", api_track),
        web.post("/api/play", api_play),
        web.post("/api/speak", api_speak),
        web.post("/api/usb", api_usb),
        web.post("/api/link", api_link),
        web.post("/api/stream", api_stream),
        web.get("/api/frame.jpg", api_frame),
        web.get("/api/stream.mjpg", api_mjpeg),
        web.get("/api/record.wav", api_record),
        web.get("/api/events", api_events),
        web.static("/static", STATIC),
        web.route("*", "/stackChan/{tail:.*}", stackchan_fallback),
    ])
    return app


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=12800)
    ap.add_argument("--token", default=os.environ.get("STACKCHAN_TOKEN", ""),
                    help="token for UI/API access from other devices (default: this Mac only)")
    ap.add_argument("--usb", default=os.environ.get("STACKCHAN_USB", "auto"),
                    help="USB port for the AVATAR.USB app: auto, a /dev/cu.* path, or off")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    if a.token:
        log.info("remote UI: http://<this-mac>:%d/?token=%s", a.port, a.token)
    else:
        log.info("UI/API restricted to this Mac (set --token to allow other devices)")
    web.run_app(make_app(a.token, a.usb), host=a.host, port=a.port, print=lambda s: log.info(s))


if __name__ == "__main__":
    main()
