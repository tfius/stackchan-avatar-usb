"""USB transport: talks to the AVATAR.USB app over the robot's USB-Serial-JTAG port.

Frame (both directions): [A5 5A 53 43] [type:1] [len:4 BE] [payload] [crc32:4 LE over type..payload].
The robot's log can share the port, so we resync on the magic and drop frames with a bad
CRC. Bytes outside frames are treated as log text.

The robot only streams while it hears from us, so we ping every 2 s.
"""

from __future__ import annotations

import asyncio
import glob
import logging
import struct
import threading
import time
import zlib

import serial

from robot import DataType, Robot

log = logging.getLogger("usb")
MAGIC = b"\xa5\x5aSC"
MAX_PAYLOAD = 128 * 1024


def encode(body: bytes) -> bytes:
    """body = [type][len:4][payload] as produced by robot.frame()."""
    return MAGIC + body + struct.pack("<I", zlib.crc32(body))


def find_port() -> str | None:
    ports = sorted(glob.glob("/dev/cu.usbmodem*"))
    return ports[0] if ports else None


class UsbLink:
    def __init__(self, robot: Robot, port: str = "auto"):
        self.robot = robot
        self.port_spec = port
        self.port: str | None = None
        self._ser: serial.Serial | None = None
        self._write_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_rx = 0.0
        self._attached = False
        self._paused = False
        self._log_line = bytearray()

    # ------------------------------------------------------------------ public
    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        threading.Thread(target=self._reader, name="usb-reader", daemon=True).start()
        while True:
            await asyncio.sleep(2)
            if self._ser is not None:
                await self.sender(struct.pack(">BI", DataType.HeartbeatPing, 0))
            alive = time.monotonic() - self._last_rx < 6
            if alive and not self._attached:
                self._attached = True
                await self.robot.attach("usb", self.port or "?", self.sender)
            elif not alive and self._attached:
                self._attached = False
                self.robot.detach(self.sender)

    def pause(self, paused: bool) -> None:
        """Release the port (e.g. for esptool flashing) or take it back."""
        self._paused = paused
        if paused:
            self._close()

    async def sender(self, body: bytes) -> bool:
        ser = self._ser
        if ser is None:
            return False
        data = encode(body)

        def write() -> bool:
            with self._write_lock:
                try:
                    ser.write(data)
                    return True
                except serial.SerialTimeoutException:
                    log.warning("USB write timed out (robot not reading)")
                    return False
                except (serial.SerialException, OSError):
                    return False

        return await asyncio.get_running_loop().run_in_executor(None, write)

    # ---------------------------------------------------------------- internal
    def _close(self) -> None:
        ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

    def _reader(self) -> None:
        buf = bytearray()
        while True:
            if self._paused:
                time.sleep(0.5)
                continue
            if self._ser is None:
                port = find_port() if self.port_spec == "auto" else self.port_spec
                try:
                    if not port:
                        raise serial.SerialException("no /dev/cu.usbmodem* port")
                    # write_timeout: when the robot is not in AVATAR.USB nobody reads, and a blocking write
                    # would hang every later command.
                    self._ser = serial.Serial(port, 115200, timeout=0.05, write_timeout=2.0)
                    self.port = port
                    buf.clear()
                    log.info("opened %s", port)
                except (serial.SerialException, OSError) as e:
                    log.debug("cannot open USB port: %s", e)
                    time.sleep(2)
                    continue
            try:
                chunk = self._ser.read(65536)
            except (serial.SerialException, OSError, TypeError, AttributeError) as e:
                log.info("USB port lost: %s", e)
                self._close()
                time.sleep(1)
                continue
            if chunk:
                buf += chunk
                self._parse(buf)

    def _parse(self, buf: bytearray) -> None:
        while True:
            i = buf.find(MAGIC)
            if i < 0:
                # Keep a possible partial magic at the end; the rest is log text.
                keep = 3
                self._log_text(bytes(buf[:-keep]) if len(buf) > keep else b"")
                del buf[:max(0, len(buf) - keep)]
                return
            if i > 0:
                self._log_text(bytes(buf[:i]))
                del buf[:i]
            if len(buf) < 4 + 5 + 4:
                return
            length = struct.unpack(">I", buf[5:9])[0]
            if length > MAX_PAYLOAD:
                del buf[:1]
                continue
            total = 4 + 5 + length + 4
            if len(buf) < total:
                return
            body = bytes(buf[4:9 + length])
            (crc,) = struct.unpack("<I", buf[9 + length:total])
            if zlib.crc32(body) == crc:
                del buf[:total]
                self._last_rx = time.monotonic()
                self._loop.call_soon_threadsafe(self.robot.on_binary, body)
            else:
                del buf[:1]

    def _log_text(self, data: bytes) -> None:
        for byte in data:
            if byte == 0x0A:
                line = self._log_line.decode(errors="replace").strip()
                self._log_line.clear()
                if line:
                    log.info("robot: %s", line)
            elif byte != 0x0D and len(self._log_line) < 2000:
                self._log_line.append(byte)
