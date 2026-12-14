"""Read firmware version info from the StackChan's flash (both OTA slots + which is active)."""
import struct, subprocess, sys, tempfile, os
PORT = sys.argv[1] if len(sys.argv) > 1 else "/dev/cu.usbmodem101"
ESPTOOL = os.path.join(os.path.dirname(__file__), "..", ".venv", "bin", "esptool")
SLOTS = {"ota_0": 0x20000, "ota_1": 0x510000}

def read(addr, size):
    with tempfile.NamedTemporaryFile(delete=False) as f: path = f.name
    subprocess.run([ESPTOOL, "-p", PORT, "--after", "hard-reset", "read-flash", hex(addr), hex(size), path],
                   check=True, capture_output=True)
    data = open(path, "rb").read(); os.unlink(path); return data

def cstr(b): return b.split(b"\0")[0].decode(errors="replace")

ota = read(0xd000, 0x2000)
# otadata entry: seq (u32) ... state (u32 @ +0x18); state 3=INVALID, 4=ABORTED are skipped by the bootloader
entries = [struct.unpack_from("<I", ota, off)[0:1] + struct.unpack_from("<I", ota, off + 0x18) for off in (0, 0x1000)]
valid = [seq for seq, state in entries if seq not in (0, 0xFFFFFFFF) and state not in (3, 4)]
active = f"ota_{(max(valid) - 1) % 2}" if valid else "ota_0 (otadata empty)"
for name, addr in SLOTS.items():
    d = read(addr, 0x100)
    if d[0] != 0xE9: print(f"{name}: empty"); continue
    desc = d[0x20:]
    if struct.unpack_from("<I", desc, 0)[0] != 0xABCD5432: print(f"{name}: no app desc"); continue
    print(f"{name}{' (ACTIVE)' if name == active else ''}: project={cstr(desc[0x30:0x50])} version={cstr(desc[0x10:0x30])} "
          f"built={cstr(desc[0x60:0x70])} {cstr(desc[0x50:0x60])} idf={cstr(desc[0x70:0x90])}")
