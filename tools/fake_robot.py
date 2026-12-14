"""Simulates a StackChan connecting to the control server (protocol test without hardware)."""
import asyncio, struct, sys, aiohttp, math

URL = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:12800"

def jpeg():  # tiny valid 1x1 JPEG
    return bytes.fromhex("ffd8ffe000104a46494600010100000100010000ffdb004300080606070605080707070909080a0c140d0c0b0b0c1912130f141d1a1f1e1d1a1c1c20242e2720222c231c1c2837292c30313434341f27393d38323c2e333432ffc0000b080001000101011100ffc4001f0000010501010101010100000000000000000102030405060708090a0bffc400b5100002010303020403050504040000017d01020300041105122131410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a25262728292a3435363738393a434445464748494a535455565758595a636465666768696a737475767778797a838485868788898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faffda0008010100003f00fbd3ffd9")

async def main():
    async with aiohttp.ClientSession() as s:
        async with s.ws_connect(URL + "/stackChan/ws?deviceType=StackChan", headers={"Authorization": "hi-stack-chan"}) as ws:
            await ws.send_str('{"type":"hello"}')
            cam = mic = False
            async def media():
                t = 0
                while True:
                    if cam: await ws.send_bytes(struct.pack(">BI", 2, len(jpeg())) + jpeg())
                    if mic:
                        pcm = b"".join(struct.pack("<h", int(8000*math.sin(2*math.pi*440*(t+i)/24000))) for i in range(2400)); t += 2400
                        await ws.send_bytes(struct.pack(">BI", 0x1C, len(pcm)) + pcm)
                    await asyncio.sleep(0.1)
            task = asyncio.create_task(media())
            async for m in ws:
                kind = m.data[0]; payload = m.data[5:]
                print("robot got type 0x%02x %s" % (kind, payload[:80]), flush=True)
                if kind == 0x05: cam = True
                if kind == 0x06: cam = False
                if kind == 0x18: mic = True
                if kind == 0x19: mic = False
                if kind == 0x0E: await ws.send_bytes(struct.pack(">BI", 0x0E, 8) + b"FakeChan")

asyncio.run(main())
