"""Main menu label of the trials mode: NETWORK MATCH -> COMBO TRIALS (DATA/MENU/SPR00.GRC, page 1).

The label is 1-bit text (palette index 6, 17 rows) inside a pill outline.  The new text is put together from the letters of the
other labels of the same page, so it has the game's own font; only B does not exist there and is made from the bowl of R.
"""
import numpy as np

import gfx_menu as M
import kofxi_gfx as G

PATH = 'DATA/MENU/SPR00.GRC'
PAGE, H, INK = 512, 17, 6
ROW = 330                       # text row of NETWORK MATCH in the page
LEFT, RIGHT = 14, 223           # its text columns (right column labels are right aligned at RIGHT)
GAP, SPACE = 2, 7
# letter: (text row of the source label, x, width)
SRC = {'C': (266, 37, 14), 'O': (394, 133, 16), 'M': (394, 93, 18), 'T': (394, 165, 15), 'I': (394, 181, 5),
       'R': (330, 101, 15), 'A': (42, 35, 17), 'L': (106, 96, 12), 'S': (234, 115, 13)}


def _glyphs(page):
    g = {k: page[y:y + H, x:x + w] == INK for k, (y, x, w) in SRC.items()}
    r = g['R']
    bar = next(y for y in range(5, H) if r[y, 5:9].all() and not r[y + 1, 5:9].all())      # last row of R's middle bar
    top = r[:H // 2 + 1, :14]                                                              # rows 0..8: upper bowl
    if bar < H // 2:
        raise SystemExit('trials label: unexpected shape of R')
    g['B'] = np.vstack([top, top[::-1][1:]])                                               # mirrored: lower bowl
    return g


def render(page, text='COMBO TRIALS'):
    """-> new copy of the 512 row page with the label replaced."""
    g = _glyphs(page)
    parts, x = [], 0
    for word in text.split():
        for ch in word:
            parts.append((x, g[ch]))
            x += g[ch].shape[1] + GAP
        x += SPACE - GAP
    width = x - SPACE
    x0 = RIGHT - width
    old = page[ROW:ROW + H, LEFT:RIGHT]
    assert set(np.unique(old)) == {0, INK}, 'trials label: SPR00 page 1 is not the expected atlas'
    out = page.copy()
    out[ROW:ROW + H, LEFT:RIGHT] = 0
    for dx, m in parts:
        out[ROW:ROW + H, x0 + dx:x0 + dx + m.shape[1]][m] = INK
    return out


def patch_label(iso_path, log=print):
    iso = G.Iso(iso_path, write=True)
    try:
        lba, sectors, stream, old = M._load(iso, PATH)
        a, b = 0x400 + PAGE * 256, 0x400 + 2 * PAGE * 256
        page = np.frombuffer(old[a:b], np.uint8).reshape(PAGE, 256)
        new = old[:a] + render(page).tobytes() + old[b:]
        n, cap = M._write_grc(iso, lba, sectors, stream, old, new, PATH, log)
        log(f'  main menu label COMBO TRIALS: {PATH} {n} of {cap} bytes')
    finally:
        iso.f.close()
