"""Trials mode char select graphics (spec section 30): gold frame for chars with all trials cleared.

DATA/PACK/PS.GRC = GRC stream of a container; entry 1 is a PVR whose data is the char select texture (texture 0 of director 0):
1024 x 1024 ARGB1555 (PS2 channel order R bits 0-4, bit 15 = opaque, transparent pixels 0x03E0), stored as sixteen 256 x 256
blocks one after another (block = v // 256 * 4 + u // 256, each block linear 256 wide).

Two edits:
- GOLD_UV: a new 40 x 40 white disc (mask of the black roster disc, frame 5 at 856,0; all white: the darker rim made the 1 bit alpha steps look worse).
  TM_GOLD points the roster disc sprite of an all-cleared char at it and tints it gold (vertex color, multiplicative).
- the black outline baked into the 40 x 40 roster portraits (v 536 / 576) is made transparent (clean circle cut at R_CUT). The black disc under every portrait
  shows through there, so the vanilla look stays the same; under a gold disc the ring turns gold.
"""
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ps2-research'))
import kofxi_gfx as G  # noqa: E402

PS_PATH = 'DATA/PACK/PS.GRC'
DISC_UV = (856, 0)                 # frame 5: black roster disc with cyan rim, 40 x 40
GOLD_UV = (928, 160)               # free + transparent in the atlas, no frame / cursor UV uses it (checked in patch_ps)
CELL = 40
CUR_GOLD_UV = (780, 200)           # 54 x 54 white disc for the cursor (drawn 1:1; the 40 px disc scaled up looked pixelated)
CUR_GOLD_CELL = 54
CUR_GOLD_R = 26.6                  # covers the black inside of the pink cursor ring (radius 26 + its soft edge)
PORTRAIT_ROWS = (536, 576)         # roster portrait frames 73-105 (and the hidden chars) sit in these two rows
DARK = 4                           # 5 bit channel max of an outline pixel
R_CUT = 15.8                       # portrait pixels this far from the cell center (the outline) become transparent
CUR_CELL = 56                      # cursor (highlight) portraits: UV per char at cursor_uv (0x35C730) / its type -1 twin (+0xC0)
CUR_R_CUT = 23.25                  # their outline: dark share 0.06-0.11 up to r 23, 0.89 at r 23.5, 1.0 from r 24
CUR_MIN_V = 600                    # cursor portrait rows start at v 616 (entries with v 0 are not portraits)


def pix_index(u, v):
    return ((v // 256) * 4 + u // 256) * 256 * 256 + (v % 256) * 256 + (u % 256)


class Atlas:
    def __init__(self, cont):
        cnt, offs = G.container_entries(cont)
        e1 = cont[offs[1]:offs[2]]
        self.base = offs[1] + e1.index(b'PVRT') + 16
        self.d = cont

    def get(self, u, v):
        return struct.unpack_from('<H', self.d, self.base + 2 * pix_index(u, v))[0]

    def put(self, u, v, val):
        struct.pack_into('<H', self.d, self.base + 2 * pix_index(u, v), val)


def dark(p):
    return (p & 0x8000) and max(p & 31, (p >> 5) & 31, (p >> 10) & 31) <= DARK


def portrait_cells():
    return [(u0, v0) for v0 in PORTRAIT_ROWS for u0 in range(0, 1024 - CELL + 1, CELL)]


def outline_stencil(a, cells, cell=CELL, r_cut=R_CUT):
    """the outline ring as one clean geometric mask for every portrait: every pixel at R_CUT or more from the cell center.
    Radial profile of the 47 icons: dark share 0.05-0.07 up to r 15.5, 0.40 at r 16, 0.99+ from r 16.5 (the outline).  A per-cell
    flood fill ate dark clothes (ATG, 2026-12-03); a "dark in 90 % of the cells" mask left the 40 % ring at r 16 as jagged dark
    specks inside the gold (ATG, ISO 55)."""
    c = (cell - 1) / 2.0
    return {(x, y) for y in range(cell) for x in range(cell) if ((x - c) ** 2 + (y - c) ** 2) ** 0.5 >= r_cut}


def cursor_cells(elf, off, cursor_uv):
    cells = set()
    for tab in (cursor_uv, cursor_uv + 0xC0):
        for c in range(0x30):
            u, v = struct.unpack_from('<HH', elf, off(tab + 4 * c))
            if v >= CUR_MIN_V and u + CUR_CELL <= 1024 and v + CUR_CELL <= 1024:
                cells.add((u, v))
    return sorted(cells)


def strip_outline(a, u0, v0, stencil):
    """stencil pixels of one portrait cell -> transparent (0x03E0)"""
    n = 0
    for x, y in stencil:
        if a.get(u0 + x, v0 + y) & 0x8000:
            a.put(u0 + x, v0 + y, 0x03E0)
            n += 1
    return n


def gold_disc(a):
    du, dv = DISC_UV
    gu, gv = GOLD_UV
    mask = [[bool(a.get(du + x, dv + y) & 0x8000) for x in range(CELL)] for y in range(CELL)]
    for y in range(CELL):
        for x in range(CELL):
            if not mask[y][x]:
                a.put(gu + x, gv + y, 0x03E0)
                continue
            a.put(gu + x, gv + y, 0xFFFF)          # plain white, no darker rim (variant C, ATG 2026-12-03)


def cur_gold_disc(a):
    """geometric disc (pixel center within CUR_GOLD_R of the cell center), plain white"""
    gu, gv = CUR_GOLD_UV
    n = CUR_GOLD_CELL
    c = (n - 1) / 2.0
    for y in range(n):
        for x in range(n):
            r = ((x - c) ** 2 + (y - c) ** 2) ** 0.5
            if r > CUR_GOLD_R:
                a.put(gu + x, gv + y, 0x03E0)
            else:
                a.put(gu + x, gv + y, 0xFFFF)          # plain white (variant C)


def free_ok(a, elf, off, frame_tab, cursor_uv):
    """GOLD_UV / CUR_GOLD_UV must be transparent and outside every texture-0 frame and cursor portrait UV"""
    for (gu, gv), n in ((GOLD_UV, CELL), (CUR_GOLD_UV, CUR_GOLD_CELL)):
        assert gu // 256 == (gu + n - 1) // 256 and gv // 256 == (gv + n - 1) // 256, "disc crosses a 256 block"
        assert not any(a.get(gu + x, gv + y) & 0x8000 for y in range(n) for x in range(n)), ("disc area not empty", gu, gv)
        free_rects(elf, off, frame_tab, cursor_uv, gu, gv, n)


def free_rects(elf, off, frame_tab, cursor_uv, gu, gv, n):
    rects = []
    for i in range(200):
        _, _, t, u, v, w, h = struct.unpack_from('<7h', elf, off(frame_tab + 14 * i))
        if t == 0:
            rects.append((u, v, w, h))
    for c in range(0x34):
        u, v = struct.unpack_from('<HH', elf, off(cursor_uv + 4 * c))
        rects.append((u, v, 56, 56))
    for u, v, w, h in rects:
        assert u + w <= gu or u >= gu + n or v + h <= gv or v >= gv + n, ("gold disc area used", u, v, w, h)


def patch_ps(iso_path, elf, off, frame_tab, cursor_uv):
    iso = G.Iso(iso_path, write=True)
    lba, size = iso.find(PS_PATH)
    sectors = (size + 2047) // 2048
    raw = iso.read(lba, sectors * 2048)
    cont, used = G.grc_decompress(raw)
    stream = raw[:used]
    a = Atlas(bytearray(cont))
    free_ok(a, elf, off, frame_tab, cursor_uv)
    gold_disc(a)
    cur_gold_disc(a)
    cells = portrait_cells()
    stencil = outline_stencil(a, cells)
    n = sum(strip_outline(a, u0, v0, stencil) for u0, v0 in cells)
    # cursor portraits too (ATG, ISO 55: the highlighted portrait of a gold char still had its black ring); vanilla look stays,
    # the black inside of the pink cursor ring lies under them
    ccells = cursor_cells(elf, off, cursor_uv)
    cst = outline_stencil(a, ccells, CUR_CELL, CUR_R_CUT)
    n += sum(strip_outline(a, u0, v0, cst) for u0, v0 in ccells)
    new = bytes(a.d)
    lo = min(i for i in range(len(new)) if new[i] != cont[i])
    hi = max(i for i in range(len(new)) if new[i] != cont[i]) + 1
    new_stream = G.grc_splice(stream, new, lo, hi)
    chk, _ = G.grc_decompress(new_stream)
    assert chk == new, 'PS.GRC splice verification failed'
    assert len(new_stream) <= sectors * 2048, f'PS.GRC {len(new_stream)} bytes > {sectors} sectors'
    iso.f.seek(lba * 2048)
    iso.f.write(new_stream + b'\0' * (sectors * 2048 - len(new_stream)))
    iso.f.close()
    print(f'  PS.GRC: gold disc at {GOLD_UV}, {n} outline pixels cleared ({len(ccells)} cursor portraits), stream {len(stream)} -> {len(new_stream)} '
          f'(limit {sectors * 2048})')
    return new


def preview(cont, png):
    """debug: the edited region (portrait rows + gold disc) as PNG"""
    import numpy as np
    from PIL import Image
    a = Atlas(bytearray(cont))
    img = np.zeros((120, 1024, 4), np.uint8)
    for y in range(80):
        for x in range(1024):
            p = a.get(x, 536 + y)
            img[y, x] = ((p & 31) * 8, ((p >> 5) & 31) * 8, ((p >> 10) & 31) * 8, 255 if p & 0x8000 else 0)
    for y in range(40):
        for x in range(40):
            p = a.get(GOLD_UV[0] + x, GOLD_UV[1] + y)
            img[80 + y, x] = ((p & 31) * 8, ((p >> 5) & 31) * 8, ((p >> 10) & 31) * 8, 255 if p & 0x8000 else 0)
    Image.fromarray(img, 'RGBA').save(png)


# ---- CLEAR hint button icons (spec 30.4): Triangle / Circle of the KEY SETTING screen copied into SPR03 page 1 ----
# KEY SETTING draws the PS2 button icons from DATA/MENU/SPR02.GRC page 1 (32 x 32, v 448: Square u 0, Cross 32, Triangle 64,
# Circle 96, then L1 R1 R2 L2).  The trials fight has SPR03 resident (TE_GFX).  Page 0 is no place for them: the CLEAR!! banner
# draws its whole left half (u 0-128, v 0-512) and the challenge mode's FAILED!! the right half (ISO 69: icon tops showed in the
# banner).  Page 1 (INPUT display icons, REPLAY glyphs) has v 144-240 empty over the full width and 191 free CLUT entries.
# The icons are pre-scaled to ICON_PX (Lanczos, alpha premultiplied) and drawn 1:1: the 32 px source scaled by the GS looked pixelated.
SPR02_PATH, SPR03_PATH = 'DATA/MENU/SPR02.GRC', 'DATA/MENU/SPR03.GRC'
PAGE_BYTES = 0x20400               # per page: CLUT 0x400 (CSM1 swizzled) + 256 x 512 8 bit pixels
ICON_SRC = {'triangle': (64, 448), 'circle': (96, 448)}
ICON = 32                          # source size
ICON_PX = 22                       # size in SPR03 and on screen
ICON_PAGE = 1
ICON_UV = {'triangle': (8, 152), 'circle': (40, 152)}
ICON_FREE = (144, 240)             # rows of page 1 that must be empty


def _swz(i):
    k = i & 31
    return i + 8 if 8 <= k < 16 else (i - 8 if 16 <= k < 24 else i)


def _clut_rgba(d, o):
    import numpy as np
    c = np.frombuffer(bytes(d[o:o + 0x400]), np.uint8).reshape(256, 4)[[_swz(i) for i in range(256)]].astype(int)
    c[:, 3] = np.minimum(255, c[:, 3] * 2)          # GS alpha 0x80 = opaque
    return c


def icon_images(s2):
    """-> {name: PIL RGBA image ICON_PX x ICON_PX}"""
    import numpy as np
    from PIL import Image
    o = 1 * PAGE_BYTES
    c = _clut_rgba(s2, o)
    px = np.frombuffer(bytes(s2[o + 0x400:o + PAGE_BYTES]), np.uint8).reshape(512, 256)
    out = {}
    for name, (u, v) in ICON_SRC.items():
        rgba = c[px[v:v + ICON, u:u + ICON]].astype(np.uint8)
        out[name] = Image.fromarray(rgba, 'RGBA').resize((ICON_PX, ICON_PX), Image.LANCZOS)
    return out


def patch_icons(iso_path):
    import numpy as np
    from PIL import Image
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ps2-research'))
    import gfx_menu as GM
    iso = G.Iso(iso_path, write=True)
    try:
        _, _, _, s2 = GM._load(iso, SPR02_PATH)
        lba, sectors, stream, s3 = GM._load(iso, SPR03_PATH)
        imgs = icon_images(s2)
        new = bytearray(s3)
        co = ICON_PAGE * PAGE_BYTES
        po = co + 0x400
        px3 = np.frombuffer(bytes(new[po:po + 0x20000]), np.uint8).reshape(512, 256).copy()
        c3 = _clut_rgba(new, co)
        assert c3[0, 3] == 0, 'index 0 is not transparent'
        assert not (c3[px3[ICON_FREE[0]:ICON_FREE[1]]][..., 3] > 0).any(), 'SPR03 page 1 rows 144-240 are not empty'
        free = [i for i in range(1, 256) if i not in set(np.unique(px3).tolist())]
        # one shared palette for both icons: quantize them side by side (transparent pixels -> index 0)
        strip = Image.new('RGBA', (ICON_PX * 2, ICON_PX))
        for k, name in enumerate(ICON_SRC):
            strip.paste(imgs[name], (k * ICON_PX, 0))
        a = np.array(strip)
        q = strip.quantize(colors=min(len(free), 160), method=Image.Quantize.FASTOCTREE)
        qi = np.array(q)
        pal = np.array(q.getpalette('RGBA')[:4 * 256], np.uint8).reshape(-1, 4)
        idx = {}
        for k in np.unique(qi[a[..., 3] >= 8]).tolist():
            j = free.pop(0)
            r, g, b, al = (int(x) for x in pal[k])
            new[co + 4 * _swz(j):co + 4 * _swz(j) + 4] = bytes([r, g, b, (al + 1) // 2])
            idx[k] = j
        for k, name in enumerate(ICON_SRC):
            u, v = ICON_UV[name]
            assert ICON_FREE[0] <= v and v + ICON_PX <= ICON_FREE[1]
            sl = qi[:, k * ICON_PX:(k + 1) * ICON_PX]
            al = a[:, k * ICON_PX:(k + 1) * ICON_PX, 3]
            px3[v:v + ICON_PX, u:u + ICON_PX] = np.where(al >= 8, np.vectorize(lambda t: idx.get(t, 0))(sl), 0)
        new[po:po + 0x20000] = px3.tobytes()
        n, cap = GM._write_grc(iso, lba, sectors, stream, s3, bytes(new), SPR03_PATH, print)
        print(f'  SPR03: Triangle / Circle icons {ICON_PX} px on page {ICON_PAGE} at {ICON_UV}, {len(idx)} CLUT entries, {n} of {cap} bytes')
    finally:
        iso.f.close()
