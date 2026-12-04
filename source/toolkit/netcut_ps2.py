"""Cut the network libraries of the PS2 KOF XI (JP) off the game, so the library block 0x20ED00-0x2FC490 (972,688 bytes)
becomes free space for the trials mode.  Analysis and cut list: docs/ps2-netplay-analysis.md section 2.4 / 4.2.

Post-patch on a finished ISO (Mad Gear or a trials test build):
* nop the 5 library calls of the boot init FUN_003431F0 (gssSetDgLevel, netIFSetParam, gssInit (allocates the 256 KB
  libeenet_pool), gssLobbyInit, gssMatchInit); the rest of the function stays (it fills the save blocks 0x9BEF90 / 0x9BECE0)
* nop the per-frame network poll 0x1A1918, the exit handler calls 0x1A3C78 (gssMatchClose) / 0x1A3C80 (gssCRSTerminate)
  and the KDDI memory card helper call 0x300B94
* the NETWORK main menu row (row 3, column 1 = table byte 0x404661, mode 0x0C) starts PRACTICE (mode 8) until the trials
  mode takes it over
* --trap: fill the whole block with `break` words (test build: any hidden jump into the block stops the game at once)

usage:  python -I netcut_ps2.py IN.iso OUT.iso [--trap]
"""
import os
import shutil
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import make_combo_dmg_ps2 as M  # noqa: E402

BLOCK = (0x20ED00, 0x2FC490)
CALLS = {                       # site: target of the jal that is cut
    0x3432C4: 0x225EF8,         # gssSetDgLevel(0)
    0x3432E0: 0x220150,         # netIFSetParam(...)
    0x3432E8: 0x224798,         # gssInit()  (libeenet_pool, 0x40000 bytes from the EE heap)
    0x3432F4: 0x20ED00,         # gssLobbyInit(0x11, 1)
    0x34330C: 0x2EB928,         # gssMatchInit(2, 2, 0x1DEFDC0, 0xA000)
    0x1A1918: 0x343980,         # network poll, every frame (main loop FUN_001A1600)
    0x1A3C78: 0x2ECCB0,         # gssMatchClose (exit / power-off handler)
    0x1A3C80: 0x21EDA0,         # gssCRSTerminate (exit / power-off handler)
    0x300B94: 0x271CC8,         # KDDIMMBB helper (KDDI file on the memory card)
}
MODE_TABLE_NET = 0x404661       # main menu row 3, column 1: 0x0C NETWORK
MODE_PRACTICE = 8
BREAK = 0x0000000D


def patch_netcut(b, off, trap=False):
    jal = lambda a: 0x0C000000 | (a >> 2)
    for site, target in CALLS.items():
        w = struct.unpack_from('<I', b, off(site))[0]
        assert w == jal(target), f"{site:#x}: {w:#010x} is not jal {target:#x}"
        struct.pack_into('<I', b, off(site), 0)
    assert b[off(MODE_TABLE_NET)] == 0x0C, b[off(MODE_TABLE_NET)]
    b[off(MODE_TABLE_NET)] = MODE_PRACTICE
    if trap:
        lo, hi = off(BLOCK[0]), off(BLOCK[1])
        b[lo:hi] = struct.pack('<I', BREAK) * ((hi - lo) // 4)


def main():
    args = sys.argv[1:]
    trap = '--trap' in args
    args = [a for a in args if a != '--trap']
    src, dst = args
    shutil.copyfile(src, dst)
    with open(dst, 'r+b') as f:
        lba, size = M.find_elf_in_iso(f)
        f.seek(lba * 2048)
        elf = bytearray(f.read(size))
        off = lambda v: v - M.ELF_BASE + M.ELF_OFF
        patch_netcut(elf, off, trap)
        f.seek(lba * 2048)
        f.write(elf)
    print(f"DONE {dst}{' (trap fill)' if trap else ''}")


if __name__ == '__main__':
    main()
