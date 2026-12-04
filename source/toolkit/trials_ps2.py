"""Trials mode building blocks for the PS2 KOF XI (JP).  Design: docs/ps2-trials-mode.md.

Part of Mad Gear since 2026-11-27 (make_combo_dmg_ps2.py, practice group):
* patch_orderreset: QUICK RESET restores the team order of the practice start (TR_GA / TR_QT / TR_QR, code 0x3A4000,
  RAM 0x3A4400). The trials mode will reuse it with the trial's start order instead of the captured one.
* patch_cmdshift: practice COMMAND recording / playback with tags and quick shifts (trial play demos).

This file: the trials CHECK ENGINE as a post-patch on a finished Mad Gear ISO (1.7b or later), running in normal practice.
Step 2 (spec section 19): the engine is fed with the recorded trials (trials/rec/<Char>/NN.json, trials_capture.py).

* TE_FRAME replaces the HUD wrapper's `jal TR_QT` (per frame, a0 = side). On side 0 it runs the check and draws the trial text,
  then `j TR_QT` (a0 / ra kept).
* TE_QR replaces both `jal TR_QR` (QUICK RESET): after a CLEAR or with UP held it selects the next trial (wraps), writes the trial's
  start x into row 0 of the QUICK RESET table QR_TAB, clears the engine state, then `j TR_QR`. While the PINE recorder owns the
  message line (MSG_FLAG) it only clears the state.
* QR guard (TE_FRAME, first): up to 30 frames after a QUICK RESET it runs QRC again while a point char is still hidden
  (see qr_guard_code; workaround for an order reset that left the start char on the bench in ATG's emulator).
* TE_GA replaces the practice-start `j TR_GA` at 0x33A8D0 (start, RESTART, character change, COMMAND menu exit): clears the state.
* TE_CMD sits in front of 5 calls of FUN_00171810 (input consumed after a matched command) and counts them per side (CMD_LOG),
  for the capture script.

Check per frame (attacker = side 0), in this order:
  HIT    counter rose by n. Attacker = the point; if the point changed in this frame (quick shift input buffered, hit and point
         change in the same frame) the previous point with its last move action (TS+0x12 / +0x14); a hit while the point is in
         the shift-out action 85 / 86 also counts as its last move action.
         can_adv = step d is HIT and (char id, action) is in its list, can_abs = the same for step d-1.
         advance (hit count = n) if can_adv and (not can_abs or hit count >= recorded hits of d-1); else absorb (count += n) if
         can_abs; else fail (d = 0, the hit may start step 0).
  SHIFT  point member changed while the combo counter is or was > 0: step d is SHIFT to that char id -> advance, else fail.
  STUN   step d is STUN and the dummy point is dizzy (+0x4F0 & 0x40, level: the bit can rise on the hit frame) -> advance.
  MISS   step d is MISS, the point action changed to the step's start action (same char) -> advance.
  DROP   counter fell to 0: no fail if the dummy is dizzy, step d-1 is STUN or step d carries the RESTART flag, else DROP_PEND:
         d = 0 once the dummy point action is < DUMMY_FREE (recovered); a hit before that clears DROP_PEND and is matched as usual.
  THROW  step d carries the THROW flag, the dummy point enters a throw victim action (>= THROWN_MIN) and the point action is in
         the step's list -> advance (a throw does not raise the combo counter; Duck j.4D).
  d == step count -> CLEAR (stays until QUICK RESET).

Table TT (ELF): +0 u8 trial count, +2 u16 offset of trial i (from TT).  Trial: u8 nsteps, u8 0, u16 x1P, u16 x2P, u16 text offset
(from TT), u16 flags, u16 0, then steps of 16 bytes: u8 kind (1 HIT, 2 SHIFT, 3 MISS, 4 STUN; flags KF_RESTART 0x80 = the combo counter may fall to 0 right
before this step (recorded RESTART), KF_THROW 0x40 = HIT step completed by a throw instead of a counter hit), u8 char id, u8 recorded hits,
u8 visible steps done after this one (STUN steps are not counted in the STEP d/m display); the recorded-hits byte +14
holds min(hits, 31) and in its top 3 bits the number of required actions (the first ones of the list: every recorded hit
action must hit once before the step counts as done, Oswald 236E spin 214 + perfect follow-up 215),
6 x u16 action ids (0 = end; only the ones recorded for this trial).  Text: "TRIAL i/n NAME" NL notation lines NL END (NL = 0xFE, END = 0xFF), as pairs (see below).
State TS (RAM): +0 d (steps done), +1 hit count of step d-1, +2 last counter, +3 result (1 CLEAR), +4 u16 last hit action,
          +6 u8 last hit char, +7 u8 fails, +8 u16 hits counted, +0x0A prev point member, +0x0B dummy dizzy (this frame);
          +0x14 u8 previous point char id, +0x15 point changed this frame;
          TE_QR / TE_GA clear only +0..+0x0B.  +0x0C QR count, +0x0D trial index, +0x10 u16 prev point action,
          +0x12 u16 last point action that is not the quick shift out (85 / 86): a hit while the point is already in 85 / 86
          (shift input buffered during the move) counts as a hit of that move,
          +0x16 u8 mask of the required actions of step d-1 that hit, +0x18 u32 current trial pointer, +0x1C QR guard frames left, +0x1D QR guard re-runs (debug), +0x1E u16 point
          prev action cs+0xEE (a MISS / BLOCK step also starts when it changes: same move restarted, 2B,2B), +0x20 MSG_FLAG, +0x60 CMD_LOG, +0x100 MSG.
Text = (glyph, engine step) byte pairs (NEUTRAL 0xFF = never coloured), NL / END pairs too.
Display (spec section 23): the trial text at the top, each glyph coloured by its step (done blue, failed try red, else white),
a "CLEAR" line after a CLEAR; built in BUF2 and drawn with the text printer FUN_001788C0 (name-entry glyphs, colour in t0).
+0x24 LASTDD, +0x25 FAILR (cleared by TE_QR / TE_GA).

usage:  python -I trials_ps2.py IN.iso OUT.iso [--char Oswald]
"""
import json
import glob
import os
import re
import shutil
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)      # source folder: trials/ next to toolkit/
sys.path.insert(0, HERE)
sys.path.append(os.path.join(HERE, '..', 'ps2-research'))
import make_combo_dmg_ps2 as M  # noqa: E402
import netcut_ps2 as NC  # noqa: E402
import frameadv_ps2 as FA  # noqa: E402
import trials_label  # noqa: E402
import trials_gfx  # noqa: E402
import ukemi_ps2 as UK  # noqa: E402
UK = M.UK

TE_CMD = 0x3A4D00           # recorder hook in front of FUN_00171810 (input consumed after a matched command)
TE_CMD_END = 0x3A4E00
CMD_CONSUME = 0x171810
CMD_SITES = (0x165E24, 0x165E30, 0x168A9C, 0x169D50, 0x169E10)   # jal FUN_00171810 after a match (specials, normals, others)
TS = 0x3A4E00               # engine state (RAM), 0x200 bytes
CMD_LOG = 0x3A4E60          # RAM, per side 4 bytes: +2 u8 counter (+1 per consumed command), +3 last mode
BUF2 = 0x3A5000             # RAM: display glyph string (zero run, free since the network libraries are cut)
BUF2_END = 0x3A5800
# Engine code and trial tables live in the freed network library block 0x20ED00-0x2FC490 (netcut_ps2.py, 2026-11-27):
TE_FRAME = 0x251600          # (was 0x20ED00 up to 0x20F800; outgrew it with the RESTART / THROW flags 2026-12-02)
TE_FRAME_END = 0x252400
TE_GA = 0x20F900
TE_END = 0x20FA00
# Trials mode (spec section 21): main menu NETWORK row -> character select with one pick -> practice with the file's team.
TM_MODE = 0x20FA00          # in front of the main menu mode dispatcher FUN_00331460: TFLAG = NETWORK row chosen, TTP = 0
TM_CSI = 0x20FA80           # character select init (FUN_00131170 state 0 end): one pick for side 0, dummy team fixed
TM_SKIP = 0x20FC00          # replaces FUN_001347f0 in FUN_00134850: trials -> no order / leader select, team from TDIR
TM_POST = 0x20FE00          # wraps FUN_00134970 (automatic order): sets the leaders afterwards
TM_CUR0 = 0x20FE80          # side 0 cursor start (char select, FUN_00131480): trials -> the first char with trials
TM_MOVE = 0x20FEC0          # wraps the 4 direction calls of the cursor move FUN_00132290: trials -> only chars with trials
TM_END = 0x210000
CUR0_SITE = 0x131788                   # lhu a0,4(s0) ; sb a0,0xd(s0)   (s0 = side 0 cursor task data, +4 cursor char id)
MOVE_FN = 0x132290                     # (side, char id, dir 0 up / 1 down / 2 left / 3 right / 4 random / 5 next free)
MOVE_SITES = (0x132BC4, 0x132BE4, 0x132C04, 0x132C24)   # jal FUN_00132290 with dir 0..3 (cursor task FUN_001325D0)
FIRST_OFF = 0x204           # TT + FIRST_OFF: u8 first char id with trials (cursor start)
# Disabled portraits: the roster portraits + rings are director sprites (director 0, actor slots 0x1DC9410, two layers per char),
# drawn by FUN_00327F10 only while bit 0 of the slot's visible byte is set.  Sprite data (task +0x10): s16 center x / y at +0xC / +0xE
# = roster x / y (0x35C552 / 0x35C554 + 10 * char) + 20.  TM_HIDE sits in that visible test and hides the sprites of chars without
# trials while the trials mode is in the char select (scene 0x301): only the background stays.
TM_HIDE = 0x250000          # after TT_END, still in the freed network block
TM_HIDE_END = 0x250100
# In-game menu of the trials mode (spec section 22): the practice menu is replaced by an own pause menu in the VS style, the
# practice settings are set by the trials mode (backed up first, restored on every way out so normal practice and the memory card
# never see them).
TE_LOCK = 0x250100          # CLEAR input lock: tail of the pad poll FUN_001A21D0 (replaces its last `jal 0x1A2F50`), spec 24.2
TE_LOCK_END = 0x250200
TE_BAN = 0x250F00           # CLEAR!! banner draw (spec 24.7), after TM_FORCE_END in the freed network block
TE_BAN_END = 0x251000
TE_GFX = 0x251000           # trials fight start: SPR03 (graphics set 9) into slot 0 for the CLEAR!! banner, spec 24.7
TE_GFX_END = 0x251040
TE_DEMO = 0x251100          # COMMAND key wrapper (spec 25): trials -> QUICK RESET on the current trial + its play demo
TE_DEMO_END = 0x251280
CMDK_SITE = M.CE_LOGIC_SITE[0]   # `jal CE_CODE` in FUN_001A28B0 (Mad Gear: the pad press-edge word passes through CE_CODE)
PLAYBACK = 0x9E8AF0         # COMMAND playback entry, side 0: u8 type (3 = playing), u16 position, +4 record pointer
PAD_BITS = 0x3663F0         # u16 pad bit mask per button slot 0-7 (key assignment bytes M.IN_CFG + side * 9 + slot)
KEY_COMMAND = 12            # key assignment value of COMMAND
TE_RL = 0x251280           # REPLAY label wrapper (spec 25): SPR03 is resident as set 9 in the trials (TE_GFX), not as set 7
TE_RL_END = 0x2512C0
TE_LDM = 0x251040          # LDM leader check (FUN_001655B0 0x165678): trials accept GAUGE 4 (MAX+SKILL) like 3 (LEADER MAX)
TE_LDM_END = 0x251100
LDM_SITE = (0x165678, 0x3C03009D)   # lui $v1,0x9d (delay slot 0x16567C addiu $a0,$zero,3 stays harmless)
TE_DKEEP = 0x252400         # keeps the trial demo playing through the deferred QUICK RESET of an order swap (code_dkeep)
TE_DKEEP_END = 0x252480
DKEEP_SITE = 0x3B2E34       # side 0 `sb zero, ..($t2)` inside UK_QRX; its delay slot (side 1 `sb zero`) stays
TE_WIN = 0x24F800           # trial text window (code_win), after the trial tables, before CL_DATA
TE_WIN_END = 0x24FF00
WIN_LINES = 2               # notation lines shown at once
# the title is an intro banner (ATG 2026-12-04): centred at TITLE_Y for TITLE_T frames after a trial is entered (new index or
# new match), fading over the last 32, gone with the first done step; so it costs no glyphs during the combo
WSTATE = 0x3A57F0           # RAM (end of BUF2): +0 u8 shown trial index + 1 (0 = none), +1 u8 frames left
TITLE_Y, TITLE_T = 200, 150
ARROW_GAP, ARROW_DY = 4, -15  # "more lines" arrows: right of the end of the first / last shown notation line, y offset
QRC_SITE = (0x3AF540, 0x3C08003B, 0x8D09B07C)   # QRC entry: lui $t0,0x3b ; lw $t1,-0x4f84($t0) (displaced into TE_QRX), QRC + 8 = its beqz
UK_SUP_FRAMES = 6
TE_STK = 0x2512C0          # power stock cap in the trials: FUN_0018D010 clamps to 0x150 + 112 per dead member (3-5 stocks), trials -> 5 stocks (0x230)
TE_STK_END = 0x251300
STK_SITE = (0x18D1E4, 0x24A50150)   # addiu $a1,$a1,0x150 (cap = 0x150 + 112 * dead members), spec 27.x
RL_BODY = M.RL_CODE + 0x14      # `addiu sp, sp, -0x30` after lui / lbu / addiu / bne / nop
GTICK = 0x9BDA70           # u32 global frame counter; practice FJUMP 1-3 jump when (GTICK & 0x7F) == 0
QR_PHASE = 0x80 - 30        # trials QUICK RESET moves GTICK forward to this value mod 128: the first FJUMP comes 30 frames later and
                            # the dummy's jump cycle has the same phase on every reset (spec 25.2)
DEMO_LEAD = 20              # play demos: idle words kept in front of the first input (standing / crouching dummy only)
DEMO_BLIP = 8               # a first input run this short followed by a long idle gap counts as a stray tap (gap cut to DEMO_LEAD)
DEMO_BLIP_GAP = 60          # only gaps longer than this (Gato 14 27 / Vanessa 47 words were accepted as they are)
LOCK_SITE = (0x1A252C, 0x0C068BD4)      # jal 0x1a2f50 (a0 = 0x9BE960 set in the delay slot, kept)
TM_FORCE = 0x250D00         # (moved from 0x250100 when it outgrew 0x100 bytes; 0x250100-0x250200 = TE_LOCK since spec 24.2) leaf: back up the practice settings once, write the trials values + the current trial's stance
TM_REST = 0x250200          # leaf: restore the backed-up practice settings
TM_OPEN = 0x250260          # practice pause-open sites: trials -> VS overlay task (grey dim), then TM_TASK
TM_TASK = 0x250B00          # wraps `jal FUN_003059E0` (set pause task): trials -> own pause menu instead of the practice menu
TM_START = 0x250300         # replaces `jal FUN_003054D0` at the fight start (FUN_001917C0): trials -> no practice menu
TM_MODE8 = 0x250360         # SKILL LIST task FUN_00307170 mode test: trials -> not 8, so Cross goes back to the pause menu
TM_DIM = 0x2503A0           # own pause overlay task: VS grey dim (FUN_00302DB0, texture slot 1) while paused, then ends itself
MODE8_SITE = (0x3071E0, 0x3C02009F, 0x3071E8, 0x90429780)   # lui v0,0x9f / (addiu v1,zero,8) / lbu v0,-0x6880(v0)
FONT_TRACK = (0x1CB0C73, 0x1CB0C79)   # 'loaded' bytes of graphics sets 3/4/7 and 5/9 (FUN_00301AE0), both load to 0x1CCF500
TE_QR = 0x251300            # QUICK RESET hook (0x20F800 -> 0x250400 -> here 2026-12-01, it grew); up to TE_QR_END
TE_QR_END = 0x251600
TM_PAUSE = 0x250600         # the pause menu task
TM_CLRT = 0x250400          # leaf: TRIAL row template with / without the cleared `*` (free since TE_QR moved, 2026-12-03)
TM_CLRT_END = 0x250480
TM_PDATA = 0x250C00         # its row string pointers + strings
TE_QRS = 0x250C80           # SELECT button QUICK RESET entry: QSEL, then TE_QR (LEFT previous / RIGHT next trial, else restart)
QR_SELECT_SITE = 0x3AF510   # of M.QR_SITES: the SELECT handler's `jal QRC` (the other one is the KEY SETTING binding)
TM2_END = 0x250D00
TM_FORCE_END = 0x250F00
SET = 0x9CB240              # practice settings: +0 CONTROL, +1 ACTION, +2 ATTACK, +3 COUNTER, +4 GUARD, +5 LIFE, +6 GAUGE,
SET_N = 13                  # +7 DISPLAY, +8 ?, +9 STAGE, +0xA SELECT BUTTON, +0xB INPUT, +0xC UKEMI
# forced in the trials mode: CPU dummy, no attack / counter, LIFE RECOVERY, GAUGE LEADER MAX, DISPLAY OFF, SELECT = QUICK RESET,
# UKEMI BACK; ACTION (stand / crouch) and GUARD (off / on) per trial; INPUT and STAGE stay the player's
# GAUGE 3 = MAX+SKILL (since 2026-12-03 the builder orders NORMAL, SKILL, MAX, MAX+SKILL, LEADER MAX): the gauges are only filled at QUICK RESET,
# and the leader check of the LDM is skipped for GAUGE >= 3, so every member may LDM (K' LDM in Oswald trial 19, ATG 2026-11-28)
FORCED = ((0, 0), (2, 0), (3, 0), (5, 0), (6, 3), (7, 3), (0xA, 3), (0xC, 1))
PAUSE_FLAG = 0x9E9738
PAUSE_SIDE = 0x9E9730
SET_TASK = 0x3059E0         # FUN_003059E0(fn): pause task = fn
PM_TASK = 0x337E70          # practice menu task
VS_RET = 0x306C90           # back from SKILL LIST / KEY SETTING in VS modes: loads the pause font (set 9), then by mode
VS_PAUSE4 = 0x305DF0        # 4-row VS pause (other modes); in mode 8 reached only through VS_RET
OPEN_SITES = (0x3055E0, 0x3056F0)      # jal FUN_003059E0 with 0x337E70 (practice pause open)
TASK_SITES = (0x306D34, 0x3338F4)      # jal FUN_003059E0 with 0x305DF0 (FUN_00306C90) / 0x306C90 (KEY SETTING back, VS path)
KEYRET_SITE = (0x33388C, 0x3C02009F, 0x333894, 0x90429780)   # KEY SETTING back: mode test lui / (sb) / lbu -> TM_MODE8, nop
START_SITE = 0x191898       # jal FUN_003054D0 in FUN_001917C0 (fight start: practice opens its menu)
PM_ROWS = 7
PM_X, PM_Y, PM_DY = 256, 164 + 64, 18     # 64 px lower than the VS pause: the trial text (top) stays visible in the frozen pause image
PM_TITLE_DY = PM_Y - 164                   # the title (VS table 0x403540) moves with the rows
HIDE_SITE = 0x328138        # lbu v1,0(v1) ; andi v1,v1,1   (FUN_00327F10, s3 = sprite data) -> jal TM_HIDE ; lbu v1,0(v1)
SCENE = 0x9BDAB0
ROSTER = 0x35C550           # 10 bytes per char: s8 type (-1 = no slot), s16 x, s16 y, u8 neighbors up / down / left / right
ROSTER_VIS = 0x21           # chars 0x00-0x20 have a visible roster slot (the hidden / unlockable ones sit at x = 700)
SPRITE_OFF = 20             # sprite center = roster position + 20
MENU_SITES = (0x3308F4, 0x330950)      # jal FUN_00331460 (main menu: confirm row / column)
DISPATCH = 0x331460
CSI_SITE = 0x1312E4                    # lui v0,0x41 ; sb zero,0x5bf8(v0)  (char select done mask = 0)
SKIP_SITE, SKIP_FN = 0x134890, 0x1347F0
POST_SITE, POST_FN = 0x1348A0, 0x134970
COLOR_BTN, COLOR_RESOLVE = 0x13B150, 0x13B010   # color index of a button; color for (char id, color) as the game picks it
TT = 0x210000               # TDIR + trial tables (ELF)
TT_END = 0x250000
# TDIR (at TT): 64 entries of 8 bytes indexed by char id: u32 offset of the char's trial table (from TT, 0 = no trials),
# u8 member char ids x3 (file order = start order), u8 leader index.  TT + DUMMY_OFF: dummy team u8 x3 + leader.
TDIR_N = 64
DUMMY_OFF = 0x200
TDIR_SIZE = 0x210
DUMMY_TEAM = ('Kyo', 'Iori', 'Shingo')          # dummy team, decided by ATG 2026-11-28, leader = Kyo
NAME2CID = {
    'Ash': 0x00, 'Oswald': 0x01, 'Shen': 0x02, 'Elisabeth': 0x03, 'Duo Lon': 0x04, 'Benimaru': 0x05, 'Terry': 0x06,
    'Kim': 0x07, 'Duck': 0x08, 'Ryo': 0x09, 'Yuri': 0x0A, 'King': 0x0B, 'Jenet': 0x0C, 'B. Jenet': 0x0C, 'Gato': 0x0D,
    'Griffon': 0x0E, 'Ralf': 0x0F, 'Clark': 0x10, 'Whip': 0x11, 'Athena': 0x12, 'Kensou': 0x13, 'Momoko': 0x14,
    'Vanessa': 0x15, 'Mary': 0x16, 'Blue Mary': 0x16, 'Ramon': 0x17, 'Malin': 0x18, 'Kasumi': 0x19, 'Eiji': 0x1A,
    "K'": 0x1B, 'K': 0x1B, 'Kula': 0x1C, 'Maxima': 0x1D, 'Kyo': 0x1E, 'Iori': 0x1F, 'Shingo': 0x20, 'Gai': 0x21,
    'Hayate': 0x22, 'Adelheid': 0x23, 'Silber': 0x24, 'Jazu': 0x25, 'Shion': 0x26, 'Magaki': 0x27, 'Mai': 0x29,
    'Robert': 0x2A, 'Big': 0x2B, 'Mr. Big': 0x2B, 'Geese': 0x2C, 'Hotaru': 0x2D, 'Tung': 0x2E, 'Tung Fu Rue': 0x2E,
    'EX Kyo': 0x2F,
}

PAD0 = 0x9B5A34             # side 0 pad word of this frame (COMMAND format: low nibble 1 up, 2 down, 4 left, 8 right)
QR_TAB = M.QR_TAB           # Mad Gear QUICK RESET positions, row 0 = no direction: u16 x1P, x2P, facing
STEP_SIZE = 16
NACT = 6
HDR = 12
KIND = {'HIT': 1, 'SHIFT': 2, 'MISS': 3, 'STUN': 4}
KF_RESTART, KF_THROW, KIND_MASK = 0x80, 0x40, 0x3F   # flags in the kind byte (the engine masks the kind with KIND_MASK)
THROWN_MIN = 400              # dummy actions from here on are throw / grab victim actions (trials_capture.py THROWN_MIN)
DUMMY_ACT = TS + 0x7C         # u16: dummy point action of this frame (0 = no object)
DUMMY_PREV = TS + 0x7A        # u16: dummy point action of the previous engine frame
PREV2 = TS + 0x80             # u16: point action of the previous frame (read before it is overwritten at +0x10; a hit in the tick of a cancel belongs to it)
FAGE = TS + 0x84             # u8: draw frames since the fail view was set (saturating); an old view does not block a new step-0 fail
SAVE2 = TS + 0x82             # u16: scratch for the retry match
F0FAIL = TS + 0x7F            # u8: a hit that does not match step 0 started the try (nothing reached, so no count fall): draw step 0 red
DROP_PEND = TS + 0x7E         # u8: the counter fell to 0 (would be a fail): reset only once the dummy is back in a free action
                              # (< DUMMY_FREE: stand, walk, crouch, jump, guard); a hit before that goes on with the trial (Duck 5:
                              # the OTG 2C on the last knockdown frames starts a new counter = descale, ATG 2026-12-02)
DUMMY_FREE = 88               # dummy actions below this are movement / idle / guard (hit reactions and knockdowns are >= 290)
# trial header +8 flags (spec 26): bits 0-3 practice ACTION, bit 4 COUNTER on, bits 5-7 ATTACK, bits 8-11 GUARD (values = menu order,
# strings at 0x2D2A04..: ACTION STAND CROUCH JUMP FJUMP1-3 BJUMP RUN BSTEP FORWARD BACK MOVE; ATTACK OFF L-PUNCH S-PUNCH L-KICK S-KICK
# THROW N-SHIFT COMMAND; GUARD OFF GUARD 1HIT-GUARD CRASH DOWN F-GC B-GC S-SHIFT RECOVERY).  Old (before 2026-12-01): bits 0-2 ACTION,
# bit 3 GUARD on, bit 4 COUNTER on (values read from the practice menu, 2026-11-28)
ACTION = {'standing': 0, 'crouching': 1, 'jumping': 2, 'fjump1': 3, 'fjump2': 4, 'fjump3': 5, 'bjump': 6, 'run': 7, 'bstep': 8,
          'forward': 9, 'back': 10, 'move': 11}
SHIFT_OUT = (85, 86)          # quick shift out: the engine counts hits in them as the last move's action

ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890!?\"#$%&'()[]:;,.<>+-*/=_ {}"   # name-entry glyph order (string at 0x3638F0)
G = {c: i for i, c in enumerate(ALPHABET)}
NL, END = 0xFE, 0xFF
POSX, POSY, HINTS, SHOWN = 0xFD, 0xFC, 0xFB, 0xFA   # text control pairs: (POSX, x / 4), (POSY, y / 2); HINTS = the rest only after LK_GRACE; SHOWN = the rest only once CL_SHOWN
TITLE = 0xFE                  # glyph step byte of the title line ("i/n: NAME"): white, COL_TITLE once the trial is cleared
COL_TITLE = 0xFFFFC830        # 0xAARRGGBB printer vertex colour: gold = cleared (ATG 2026-12-03)
CLR_BIT = 0x80                # trial header +9 (flags bits 8-15; bit 15 unused by flags_code): cleared, a cache of the saved bits
                              # (CLR_SYNC fills it at the char pick, CLR_SET sets it on a real CLEAR, not a demo)
ID_SHIFT = 2                  # trial header +1 = start member (bits 0-1) | (id - 1) << 2 (trials_parse id: 1-64)
# Saved cleared bits (spec section 29): in the dead network save block 0x9BEF90 (20 entries of 0x22 bytes, filled with 0xFF + a 0
# at +0x20 by the boot init before the card load, copied to / from the card by the normal save).  Each entry keeps its 0xFF at +0
# and the 0 at +0x20 (the stock game sees 20 empty entries); 3 chars per entry: char id c -> entry c / 3, bytes 1 + (c % 3) * 8,
# 8 bytes = 64 ids (bit (id - 1) & 7 of byte (id - 1) >> 3).  Entry 16 bytes 1-4 = CLR_MAGIC; anything else -> zero + magic.
NET_BLK = 0x9BEF90
NET_ENT = 0x22
CLR_MAGIC = b"MGT\x01"
CLR_MAGIC_ENT = 16
DIRTY = 0x9E9740              # u8 != 0: the practice exit FUN_0033A290 saves (AUTO SAVE on); set by a new CLEAR / KEY SETTING
TCLR = TS + 0x88              # u32: the picked char's 8 saved bytes (CLR_SYNC)
ALLNEW = TS + 0x8C            # u8: this CLEAR cleared the char's last open trial (te_clr): gold CLEAR!! + ALL_SE (spec 30.2)
AN_ST = TS + 0x8D             # u8: ANA_DEMO bank (TE_ANA): 0 idle, 1 loading (TE_GFX starts it at the trials fight start), 2 loaded
AN_DELAY = 30                 # ALL_SE this many frames after the CLEAR is shown (LK_T): same-frame SE_PLAY with CL_SE played the jingle twice (ATG, ISO 67)
AN_PLAY = TS + 0x8E           # u8: 1 = play ALL_SE once the CLEAR is shown and AN_ST is 2 (ANA_LEAF sets it)
CLR_SYNC = 0x252500           # leaf (a0 = char id): magic check, TCLR, header CLR_BIT from the saved bits
CLR_SET = 0x252680            # leaf: the current trial is cleared: header CLR_BIT + saved bit (+ DIRTY when new)
CLR_END = 0x252700
# Gold frame in the trials char select (spec section 30): TM_HIDE jumps to TM_GOLD for a roster sprite of a char with trials; the
# black disc layer (frames 5-7) of a char whose trials are all cleared (saved bits) gets GOLD_TAB as frame table (entries 5-7 = the
# white disc trials_gfx.GOLD_UV) and the vertex colour COL_GOLD; trials_gfx also removes the black outline from the roster portraits.
TM_GOLD = 0x252700
TM_GOLD_END = 0x252880
GOLD_TAB = 0x252880           # 8 frame entries of 14 bytes (only 5-7 used)
GOLD_TAB_END = 0x252900
CLR_ALL = 0x252900            # leaf (a0 = char id): v0 = 1 when all its trials are cleared (saved bits)
CLR_ALL_END = 0x252A80
TM_CUR = 0x252A80             # cursor draw wrapper: gold disc entry under the highlighted portrait of an all-cleared char
TM_CUR_END = 0x252C00
QRSUP_IMM = 0x3B2E40          # `addiu t3,zero,N` in the base ISO's QRC hook (ukemi_ps2.UK_QRX): N frames without dummy ukemi after a QUICK RESET
TM_RND = 0x252C00             # Start-held test of the char select: trials -> never held, so Start+Up / Start+Down (random) do nothing
TM_RND_END = 0x252C40
RND_SITE = 0x1329F8           # `andi v0,s1,0xffff ; andi v0,v0,0x2000` before the random toggles (FUN_001325D0)
RND_BNEL = 0x1329E0           # bnel to 0x1329FC (mode != 0xD) -> retargeted to RND_SITE so both paths pass the hook
CUR_SITE = 0x1332E0           # jal FUN_00314DA0 (cursor task: ring + portrait entries)
DRAW_ENTRIES = 0x314DA0
CUR_MAX = 6                   # entry buffer sp+0xF0..sp+0x338 = 6 entries of 0x60 (vanilla uses 2)
CUR_GOLD_OFF = -6             # ring center: -11 + 31.5 = 20.5; disc (trials_gfx.CUR_GOLD_UV, 54 px) center -6 + 26.5 = 20.5
CUR_GOLD_SCALE = 1.0          # 1:1 (the 40 px roster disc scaled 1.31 looked pixelated, ATG ISO 57)
CUR_GOLD_DEPTH = 0.015        # over the ring (0.0), under the portrait (0.03)
FRAME_TAB = 0x35C960          # director 0 frame table (u16 type, u16 blend, u8 texture, pad, s16 u, v, w, h)
CURSOR_UV = 0x35C730          # cursor portrait UVs (u16 u, v per char, 56 x 56)
# Old game bug (all char selects): the 1P side draws its portraits mirrored (entry flag 1), and the mirrored sprite lands 2 px to the
# right of its ring / disc (measured: 1P cursor black 5 px left / 1 px right of the portrait, 2P 3 / 3).  1P x offsets -2.
FLIP_FIX = ((0x133108, 0x2406FFF9, 0x2406FFF7),     # 1P cursor portrait: addiu a2,zero,-7 -> -9 (x)
            (0x13315C, 0x00C0382D, 0x2407FFF9),     # move a3,a2 -> addiu a3,zero,-7 (y stays -7)
            (0x1340D8, 0x24060104, 0x24060102),     # 1P team portraits 1-3: x 260 -> 258
            (0x1341E8, 0x24060104, 0x24060102),
            (0x1342D8, 0x24060104, 0x24060102))
COL_GOLD = COL_TITLE           # sprite +0x138 vertex colour 0xAARRGGBB (0xFF = 1.0, measured), same gold as the title
CL_DATA = 0x24FF00            # CLEAR overlay text pairs (end of the TT block): CLEAR in the middle, HINTS, the two hint lines
HINT_X, HINT_Y = 172, 356     # hint lines (left edge, first line), LINE_DY apart
HINT_LINES = ("   : REPEAT TRIAL", "   : NEXT TRIAL")   # the 3 spaces (24 px) hold the button icon (TE_BAN, spec 30.4)
HINT_ICON_DY = -19            # icon top relative to the text line y (the printer draws text about 14 px above its POSY)
HINT_ICON_DX = 0              # icon left relative to HINT_X
SPRQ_N, SPRQ_LIMIT = 0x1CB0C68, 0xB8   # sprite queue count / last safe count (0xB9 entries)
BOX = (156, 344, 328, 52)     # dark box behind the hints: x, y, w, h (pixels, printer space)
CL_BOX = CL_DATA + 0xC0       # box glyph (spec 24.4): +0 u16 u, v, w, h (solid part of a font glyph), +8 u32 colour, +0xC f32 x,
                              # +0x10 f32 y, +0x14 f32 sort key, +0x18 f32 scale x, +0x1C f32 scale y (patched into the entry)
BOX_RECT = (214, 7, 2, 2)     # inside the '-' glyph (cell 208,0)
BOX_COL = 0xC0000000          # black, about 75 % opaque (vertex alpha (0xC0 + 1) >> 1)
BOX_KEY = 16.99               # printer sort key: our text uses 17.0 (higher = in front), the HUD stays below 15.6
CL_BAN = CL_BOX + 0x24        # CLEAR!! banner (spec 24.7): +0 u16 w, +2 u16 h (before the 90 degree turn, final size), +4 u16 centre x,
                              # +6 u16 centre y, +8 u16 alpha; texture SPR03 page 0 (slot 0, resident in practice), u 0 v 0 128 x 512
BAN_W, BAN_H = 56, 224        # 0.4375 of the challenge size 128 x 512 -> 224 x 56 on screen
BAN_X, BAN_Y = 320, 196
BAN_ZOOM = 20                 # frames of the zoom-in (starts at twice the size, like the challenge mode)
CL_SE = CL_BOX + 0x20         # u32: sound ID played once on a CLEAR (FUN_0014E3F0(id, 0)); 0 = none
SE_PLAY = 0x14E3F0            # id = category << 8 | index; category 1 = table 0x398F00 (8 bytes, +0 u16 clip of AFS entry 6)
ALL_SE = 0x141                # free category 1 slot (table 0x398F00 + 0x41 * 8): bank 0 = announcer bank at 0x886CC0, clip ALL_CLIP
ALL_CLIP = 7                  # ANA_DEMO (AFS 003) clip 07 "You are great" (ATG 2026-11-28)
SE_TAB = 0x398F00
ANA_CUR = 0x35E078            # u8: announcer bank in 0x886CC0 (0 ANA_TITLE, 1 ANA_DEMO, 2 ANA_GAME; 0xF0 = async load running)
ANA_LOAD = 0x14BD50           # FUN_0014BD50(bank): async announcer bank load (char select uses it), 1 = loaded
ANA_DEMO = 1
TM_TINT = 0x252C40            # wraps the plain-entry call of the 2D queue draw: entry +0x40 == TINT_MAGIC << 24 | rgb -> vertex colours
TM_TINT_END = 0x252D00
TINT_SITE = 0x3033B8          # jal FUN_00302410 (no-flag path of FUN_00303260, delay slot a0 = s0 = entry)
QDRAW = 0x302410
TINT_MAGIC = 0xA5
BAN_GOLD = (0x80, 0x64, 0x18) # COL_TITLE in the GS 0x80 = 1.0 scale
GS_PTR = 0x1CC2480            # packet write pointer; after QDRAW the 4 vertices end it (UV, RGBA, XYZ qwords each)
TM_NOINTRO = 0x252E80         # trials: no match intro (spec 30.3): TM_SKIPIN (char entrances skipped as if a button was pressed) +
TM_NOGO = TM_NOINTRO + 0x40   # TM_NOGO (no READY - GO: the fight start task goes straight to its 'started' state 0x30)
TM_NOINTRO_END = 0x252F00
TM_FF = 0x252F80              # wraps the HUD animation start FUN_00323890: trials, HUDFF > 0 -> the new animation task is ticked
FF_SITE = 0x323890            # FF_TICKS times at once (the HP bars etc. slid in slowly after the skipped intro, ATG ISO 66)
FF_FN = 0x327CF0              # animation task function (script interpreter, one step per call)
FF_TICKS = 90
TM_FF_END = 0x253080
TM_ST1 = 0x253080            # team controller state 1 (table 0x363C44 = FUN_0017DF10, waits for the loaded scene while the fade-in shows the
ST1_TAB = 0x363C44            # team line-up of state 0): trials -> every frame the members get the skip placement of FUN_0017DF70 first
TE_ICON = 0x2531C0            # CLEAR hint button icons (spec 30.4), called by TE_BAN
TE_ICON_END = 0x253300
TM_ST1_END = 0x2531C0         # (point stand action 0 / state 2, bench 0x57 / 5, x from 0x363E60, y 0x2A0, facing), ATG ISO 66 'flicker'
HUDFF = TS + 0x90             # u8: frames left in which new HUD animations are fast-forwarded (TM_NOGO sets it, TE_ANA counts down)
HUDFF_FRAMES = 90
SKIPIN_SITE = 0x17DFBC        # `or v0,s0,v0` in the pad loop of the intro controller FUN_0017DF70 (bits 0x1F00 = skip the entrances)
NOGO_SITE = 0x1917D8          # `move s0,a0 ; lbu a0,1(s1)` in FUN_001917C0 (state 0 -> READY - GO animation FUN_00323890(0,1,2), wait)
TE_ANA = 0x252D00             # TE_FRAME helper: the ALL_SE sequence (AN_ST); ANA_LEAF = te_clr leaf (ALLNEW)
ANA_LEAF = TE_ANA + 0xE0
TE_ANA_END = 0x252E80
CLEAR_SE = 0x137              # AFS 006 clip 52 (ATG's test pick 2026-11-28)
TXT_ENT, TXT_N = 0x1DA4DF0, 0x1DA29E0   # printer entries (0x118 bytes) and their count
TXT_CB = 0x31D8F0            # draw callback of a printer glyph entry (+0x114)
MSG_Y = 236                   # recorder message line (normal practice): under HIT COMBO, the DMG / STUN lines sit at the top
DISP_X, DISP_Y = 16, 104      # left edge / y of the first line (pixels, 640 x 448): top, under the HP bars (spec section 23)
ADV, ADV_SP = 14, 8
LINE_DY = 18                  # pixels between lines
WRAP = 42
MAX_LINES = 2                 # notation lines that fit; the build warns above that (no scrolling, ATG 2026-12-03)
NEUTRAL = 0xFF                # step byte of a glyph that is never coloured (title, separators, hints)
LASTDD = TS + 0x24            # u8: complete steps shown in the previous frame (0xFF = CLEAR)
FAILR = TS + 0x25             # u8: shown count before the fail (shown blue + the missed step red until the try goes on again)
LASTD = TS + 0x26             # u8: raw steps reached (TS+0, 0xFF = CLEAR) in the previous frame
FAILD = TS + 0x27             # u8: raw steps reached before the fail (!= 0: fail view)
HITFLAG = 0x40                # glyph step byte flag: move part of a step with a `mash` hint, blue as soon as the move hit
                              # (the `mash X` glyphs need the complete step; ATG 2026-11-28, Vanessa 41236P > mash P)
COL_DONE = FA.COL_PLUS        # blue of the frame advantage display
COL_FAIL = FA.COL_MINUS       # red
QR_COUNT = TS + 0x0C          # u8, +1 per QUICK RESET (not cleared; the recorder detects QUICK RESET with it)
TTP = TS + 0x28               # u32: trial table of the picked char (0 = engine idle: normal practice, or no trials)
TFLAG = TS + 0x2C             # u8: 1 = trials mode (main menu NETWORK row)
TLEAD = TS + 0x2D             # u8: leader index of the picked char's team (TM_SKIP -> TM_POST)
MSG_FLAG = TS + 0x20          # != 0: draw the glyph string MSG instead of the trial text (written by the PINE recorder)
MSG = TS + 0x100              # up to 0xFF glyph indices, 0xFE = new line, 0xFF end
TQ_PEND = TS + 0x30           # u8: run a QUICK RESET with the current trial index on the next unpaused frame (TE_FRAME)
TQ_SET = TS + 0x31            # u8: the next TE_QR keeps the trial index (no next / previous)
TM_SEL = TS + 0x32            # u8: trial shown in the pause menu's TRIAL row
BK_VALID = TS + 0x33          # u8: BK holds the player's practice settings
BK = TS + 0x34                # SET_N bytes copy of SET, then +SET_N GUARD ALL flag, +SET_N+1 its menu mirror
QSEL = TS + 0x43              # u8: this QUICK RESET came from the SELECT button (TE_QRS)
TBUF = TS + 0x44              # pause menu TRIAL row text (up to 0x1C bytes)
LK_T = TS + 0x70              # u8: unpaused frames since the CLEAR is SHOWN (TE_FRAME, saturates at 255, 0 before / without)
CL_SHOWN = TS + 0x76          # u8: 1 = CLEAR shown (combo over after the internal CLEAR, or CL_MAXWAIT reached), spec 24.6
DEMO_ON = TS + 0x78           # u8: a play demo runs (TE_DEMO sets it, TE_QR clears it): reaching every step gives no CLEAR
DEMO_OK = TS + 0x79           # u8: the play demo reached every step (instead of the CLEAR; read by the test driver t_demo.py)
CL_WAIT = TS + 0x77           # u8: unpaused frames since the internal CLEAR while not shown yet
CL_MAXWAIT = 180              # show the CLEAR at the latest 3 s after the last step (combo counter never fell)
COMBO0 = 0x9BDB50 + 7         # side 0 team: combo counter (attacker = player)
LK_MASK = TS + 0x72           # u16: raw pad bits of side 0 hidden from the game (all but Start while CLEAR; afterwards the
                              #      buttons still held stay hidden until released, so the unlocking press does not attack)
LK_PREV = TS + 0x74           # u16: raw held word of side 0 in the previous poll (own press edge: the game's edge repeats while masked)
LK_GRACE = 60                 # frames after the CLEAR before Triangle / Circle are taken (a press during the combo end is ignored)
PAD_RAW = 0x9BEA20            # side 0: +0 held, +2 press edge, +4 previous, +6 repeat (active high)
BTN_START, BTN_TRI, BTN_CIR = 0x0008, 0x1000, 0x2000


def glyphs(txt):
    return [G.get(c, G[' ']) for c in txt.upper()]


def wrap(txt, width=WRAP):
    lines, cur = [], ''
    for w in txt.split():
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + ' ' + w) if cur else w
    if cur:
        lines.append(cur)
    return lines


def display_notation(src):
    """The file's notation for the game display: `(dream cancel)` and `(c)` dropped, the charge `[4],646E` shown as `[4]646E`."""
    s = src.replace('(dream cancel)', '').replace('(c)', '').replace('[4],', '[4]')
    return re.sub(r'\s+', ' ', s).strip()


def display_pairs(src, spans):
    """display_notation() on (char, engine step) pairs: every char of a checked token carries the engine step index of that
    token (its colour follows the step), all others NEUTRAL.  Returns the wrapped lines as lists of pairs."""
    st = [NEUTRAL] * len(src)
    for a, e, k in spans:
        for i in range(a, e):
            st[i] = k
    pr = list(zip(src, st))

    def text():
        return ''.join(c for c, _ in pr)
    for sub, keep in (('(dream cancel)', ''), ('(c)', ''), ('[4],', '[4]')):
        while sub in text():
            i = text().index(sub)
            pr[i:i + len(sub)] = pr[i:i + len(keep)]
    # chunks: words split after ',' / '>' too (a combo is mostly one long word); (space before, pairs)
    chunks, cur, sp = [], [], False
    for c, k in pr:
        if c.isspace():
            if cur:
                chunks.append((sp, cur))
            cur, sp = [], True
            continue
        cur.append((c, k))
        if c in ',>':
            chunks.append((sp, cur))
            cur, sp = [], False
    if cur:
        chunks.append((sp, cur))
    lines, ln = [], []
    for sp, w in chunks:
        add = ([(' ', NEUTRAL)] if sp and ln else []) + w
        if ln and len(ln) + len(add) > WRAP:
            lines.append(ln)
            ln = list(w)
        else:
            ln = ln + add
    if ln:
        lines.append(ln)
    assert ''.join(' '.join(''.join(c for c, _ in l) for l in lines).split()) == ''.join(display_notation(src).split()), src
    return lines


POS_X = {'mid': (608, 928), 'corner': (1437, 1504), 'player cornered': (32, 99)}


def step_key(names):
    return tuple(n.replace(' ', '') for n in names)


TXT_DIR = None                # --txt DIR: read <Char>.txt from DIR instead of trials/ (e.g. the committed files while ATG edits)
RECORD_ALL = False            # --record-all: every trials/<Char>.txt is selectable; trials without a recording get one step that never
                              # matches (no CLEAR, so the input lock never blocks a recording try), no demo: one ISO to record many files
NEVER = {'kind': 'HIT', 'cid': 0xFF, 'acts': [0xFFFF], 'start': 0xFFFF, 'hits': 1, 'n': '?'}


def fold_restart(steps):
    """A recorded RESTART (the game's combo counter fell to 0 and the combo went on: Duck 9, Kula 14, Ryo 11 ...) is no step of
    its own: the next step gets restart_ok, the engine then lets the counter fall before it (KF_RESTART)."""
    out, pend = [], False
    for s in steps:
        if s['kind'] == 'RESTART':
            pend = True
            continue
        if pend:
            s = dict(s, restart_ok=True)
            pend = False
        out.append(s)
    return out


def load_trials(char):
    """Order, names, notation and start x from trials/<char>.txt (trials_parse.py); steps from the recordings
    trials/rec/<char>/NN.json, matched by the list of checked steps (moves + shifts, STUN left out), so the file can be
    reordered or renamed without recording again. Trials without a recording are left out (printed)."""
    import trials_parse as P
    d = P.parse(open(os.path.join(TXT_DIR or os.path.join(REPO, 'trials'), f'{char}.txt'), encoding='utf-8').read())
    team_cids = [cid_of(n) for n in d['team']]
    rd = os.path.join(REPO, 'trials', 'rec', char)
    recs, hit_of = {}, {}
    for f in sorted(os.listdir(rd)) if os.path.isdir(rd) else ():
        if re.fullmatch(r'\d\d\.json', f):
            r = json.load(open(os.path.join(rd, f), encoding='utf-8'))
            r['steps'] = fold_restart(r['steps'])
            recs[step_key(s['n'] for s in r['steps'] if s['kind'] != 'STUN')] = r
    # hit actions per (char, start action) from ALL recordings (partners too: Terry 19 has Oswald's 214C 207 only with the hit in
    # the shift out 85, its hit action 211 is in Oswald's own recordings; ATG 2026-12-02: 214C turned red although it hit)
    for f in glob.glob(os.path.join(REPO, 'trials', 'rec', '*', '[0-9][0-9].json')):
        for s in json.load(open(f, encoding='utf-8')).get('steps', []):
            if s['kind'] == 'HIT':
                hit_of.setdefault((s['cid'], s['start']), set()).update(a for a in s['acts'] if a not in SHIFT_OUT)
    af = os.path.join(rd, 'alt.json')
    alt = json.load(open(af, encoding='utf-8')) if os.path.exists(af) else {}
    out = []
    for t in d['trials']:
        key = step_key(x['n'] if x['t'] == 'move' else x['v'] for x in P.checked(t['steps']))
        r = recs.pop(key, None)
        if r is None:
            print(f"  no recording: {t['name']}" + (' (placeholder, never clears)' if RECORD_ALL else ''))
            if not RECORD_ALL:
                continue
        vs = t['vs']
        x = tuple(vs['x']) if vs['pos'] == 'xy' else POS_X[vs['pos']]
        if r is None:
            flags = ACTION[vs['stance']] | (bool(vs.get('counter')) << 4) | (vs.get('attack', 0) << 5) | (vs.get('guard', 0) << 8)
            start = team_cids.index(cid_of(vs['start'])) if vs.get('start') else 0
            spans = [(x_['s'], x_['e'], 0) for x_ in P.checked(t['steps'])]
            out.append({'name': t['name'], 'src': t['src'], 'start_x': x, 'steps': [dict(NEVER)], 'alt': alt, 'flags': flags,
                        'start': start | ((t['id'] - 1) << ID_SHIFT), 'spans': spans, 'demo': None})
            continue
        # `mash P` after a move (hint): the mash actions of alt.json "cid:notation:mash" become required for that step
        mashed, ci, mspan = set(), -1, []
        for tok in t['steps']:
            if tok['t'] in ('move', 'shift'):
                ci += 1
            elif tok['t'] == 'hint' and tok['v'].lower().startswith('mash') and ci >= 0:
                mashed.add(ci)
                if 's' in tok:
                    mspan.append((tok['s'], tok['e'], ci))   # `mash P` is part of that step (its actions are required)
        jt, ci, hint = {}, -1, ''
        for tok in t['steps']:
            if tok['t'] == 'hint':
                hint = tok['v'].lower()
            elif tok['t'] in ('move', 'shift'):
                ci += 1
                if tok['t'] == 'move' and re.fullmatch(r'j\.[ABCD]', tok['n']):
                    jt[ci] = jump_types(hint)
                hint = ''
        steps, ci, eng = [], -1, []
        for k, s in enumerate(r['steps']):
            if s['kind'] == 'HIT' and all(a in SHIFT_OUT for a in s['acts']):
                # the recorded hit came in the quick shift out (shift buffered): the move's own hit action is unknown here, so
                # accept the ones other recordings saw for this start action (Oswald 214C after 214B: 207 -> 211, trial 19)
                s = dict(s, more=sorted(hit_of.get((s['cid'], s['start']), ())))
            if s['kind'] != 'STUN':
                ci += 1
                eng.append(k)                # checked token ci -> engine step k
                if ci in mashed:
                    s = dict(s, mash=True)
                if ci in jt and s['kind'] == 'HIT':
                    s = dict(s, jt=list(jt[ci]))
                    kr = (s['start'] - AIR_BASE[s['n'][-1]] + 1) // 12
                    if kr not in jt[ci]:
                        print(f"  JUMP TYPE {char} '{t['name']}' {s['n']}: notation says {JT_NAMES[jt[ci][0]]}, the recording has {JT_NAMES.get(kr, kr)} (action {s['start']}): the demo will not match, fix the notation or re-record")
            steps.append(s)
        mashed_eng = {eng[j] for _, _, j in mspan}
        spans = [(x['s'], x['e'], eng[j] | (HITFLAG if eng[j] in mashed_eng else 0)) for j, x in enumerate(P.checked(t['steps']))]
        spans += [(a, e, eng[j]) for a, e, j in mspan]
        assert len(steps) <= 0x3F, f"{t['name']}: too many steps for the glyph step byte"
        flags = ACTION[vs['stance']] | (bool(vs.get('counter')) << 4) | (vs.get('attack', 0) << 5) | (vs.get('guard', 0) << 8)
        start = 0
        if vs.get('start'):
            sc = cid_of(vs['start'])
            if sc not in team_cids:
                raise ValueError(f"{char} '{t['name']}': start {vs['start']} is not in the team {d['team']}")
            start = team_cids.index(sc)          # team slot (the trials team sits in file order in slots 0-2)
        out.append({'name': t['name'], 'src': t['src'], 'start_x': x, 'steps': steps, 'alt': alt, 'flags': flags, 'start': start | ((t['id'] - 1) << ID_SHIFT),
                    'spans': spans, 'demo': demo_of(r, vs['stance'])})
    for r in recs.values():
        print(f"  recording not in the file: {r['name']} ({r['src']})")
    return out


DEMO_KEEP = 20               # words kept after the last step's action start; later presses are cleared (ATG 2026-12-02: jumps /
                             # 2A pressed after the combo showed up in the playback)
DEMO_TAIL = 2                # zero words after every demo, outside its count: the playback reads one word past the count (the next
                             # demo's u16 count came out as a jump / 2A after the combo whenever the demo had an odd length, ATG
                             # 2026-12-02: Terry 3 / 4 / 5 / 7 / 9, Duck 5)


def demo_trim(rec, d):
    """Clear the presses after the last step (DEMO_KEEP words after its action start), from the raw try the demo was made of;
    trials with a `mash` hint keep everything (the mash runs on after the move starts).  Without a raw try of the same length the
    words stay."""
    src = rec.get('demo_src') or (f"{rec['char']}/raw/try{rec['try']:03d}.json" if rec.get('try') else None)
    path = os.path.join(REPO, 'trials', 'rec', src) if src else None
    if path and os.path.exists(path) and 'mash' not in rec.get('src', '').lower():
        fr = [f for f in json.load(open(path, encoding='utf-8')) if not f['pause']]
        t0 = fr[0]['tick'] if fr else 0
        if fr and fr[-1]['tick'] - t0 + 1 == len(d):
            st = next((x for x in reversed(rec['steps']) if x['kind'] in ('HIT', 'MISS', 'BLOCK')), None)
            want = st.get('start', (st.get('acts') or [None])[0]) if st else None
            ts = [it['t'] for it in rec.get('items', []) if it.get('k') == 'move' and it.get('start') == want
                  and it.get('cid') == st.get('cid')]
            if ts:
                end = ts[-1] - t0 + 1 + DEMO_KEEP
                d = d[:end] + [0] * max(0, len(d) - end)
    return d


def demo_of(rec, stance):
    """Play demo of a recording (COMMAND words, facing right, one per game tick from the QUICK RESET, spec 25): the idle time
    before the first input is cut to DEMO_LEAD words, except with a jumping dummy (its jump phase decides the timing)."""
    d = rec.get('demo')
    if not d:
        return None
    if not rec.get('demo_src'):
        print(f"  NOTE {rec['char']} {rec['trial']:02d} {rec['name']}: demo from before the duplicate-tick fix, may desync")
    d = demo_trim(rec, list(d))
    cut = 0
    # a guard cancel answers the dummy's attack, which is timed from the QUICK RESET: its idle lead stays as recorded
    gc = any(str(x.get('n', '')).startswith('GC') for x in rec.get('steps', []))
    if stance in ('standing', 'crouching') and not gc:
        lead = next((i for i, w in enumerate(d) if w), len(d))
        cut = max(0, lead - DEMO_LEAD)
        d = d[cut:]
        d = [0] * max(0, DEMO_LEAD - lead) + list(d)     # a try started right after the QUICK RESET gets the same idle lead
        # a short first blip (a stray direction tap) followed by a long idle gap: that gap is cut to DEMO_LEAD too (ATG ISO 59:
        # Oswald 6 / 16 started with `8` x5-6, then 85-100 idle words before the real inputs)
        b0 = next((i for i, w in enumerate(d) if w), len(d))
        b1 = next((i for i in range(b0, len(d)) if not d[i]), len(d))
        g1 = next((i for i in range(b1, len(d)) if d[i]), len(d))
        if b1 - b0 <= DEMO_BLIP and g1 < len(d) and g1 - b1 > DEMO_BLIP_GAP:
            print(f"  demo {rec['char']} {rec['name'].strip()}: idle after the first blip {g1 - b1} -> {DEMO_LEAD} words")
            d = d[:b1] + d[g1 - DEMO_LEAD:]
    return list(d)


# Equivalent action versions of one notation ("cid:notation"): ANY of the listed actions counts as a hit of that step (nothing required).
# Jazu 5C depends on the move it is chained from: 94 from 5A, 95 from 5B, 184 in the 5A>5C of Ralf trial 11 (ATG's live log 2026-12-02;
# the recordings only knew 94 / 184, so his 5A>5B>5C turned red).
EQUIV = {"37:5C": [94, 95, 184],
         "27:214K": [198, 199]}       # K' (as point of any team): follow-up hit of the B / D version (ATG 2026-12-03, K' trial 3)
# MISS / BLOCK steps: other action starts of the same notation (P / K moves also take them from alt.json)
EQUIV_MISS = {"27:214K": [196, 197]}
# Air normals j.A / j.B / j.C / j.D: the action id is base + 12 * k (k 0 jump, 1 hop, 2 hyperhop, 3 superjump / crossup), base A 101, B 104,
# C 107, D 110 (all chars; measured in the recordings: hop j.D 122, hyperhop j.D 134, Clark hop A 125, Gato crossup B 140 ...).  ATG (2026-12-02):
# every jump type of the same attack counts (the notation hop / hyperhop / superjump is only a hint for the player), so ANY of the four ids hits.
AIR_BASE = {'A': 101, 'B': 104, 'C': 107, 'D': 110}
# The jump TYPE comes from the hint in front of the move (ATG 2026-12-02): jump = all jump directions (k 0), hop = all hop directions
# (k 1), hyperhop (k 2), superjump (k 3); `crossup` alone = jump or superjump version.  Directions: id base + 12 k + {-1 (up), 0 (forward), +1 (back)}
# (Kula j.D 109 / 110, jump back j.C 108, hyperhop back j.D 135).  Only the ids of that type count, not the recorded one.
JT_NAMES = {0: 'jump', 1: 'hop', 2: 'hyperhop', 3: 'superjump / crossup'}


def jump_types(hint):
    """Two families (ATG 2026-12-02): hop / hyperhop, and jump / superjump / crossup. Either member of a family counts."""
    h = (hint or '').lower()
    if 'hop' in h:
        return (1, 2)
    return (0, 3)




def conv_steps(steps, alt=None):
    """HIT actions: only the recorded start + hit actions of this trial (strict, ATG 2026-11-27): a move and its cancel version
    are different actions and must stay apart (Oswald 3A = 184, 3A cancelled out of 2A / 5D = 185).  Exception: P / K moves
    (either button counts) also accept the other version's actions from trials/rec/<char>/alt.json ("cid:notation")."""
    out = []
    for s in steps:
        k = s['kind']
        if k == 'HIT':
            acts = []
            extra = (alt or {}).get(f"{s['cid']}:{s.get('n')}", []) if re.search(r'[PK]', s.get('n') or '') else []
            req = []
            for a in s['acts']:              # every recorded hit action must hit once (Oswald 236E: spin 214 + perfect 215)
                if a not in req and a not in SHIFT_OUT:
                    req.append(a)
            if f"{s['cid']}:{s.get('n')}" in EQUIV:
                req = []
                extra = list(extra) + EQUIV[f"{s['cid']}:{s.get('n')}"]
            am = re.fullmatch(r'j\.([ABCD])', s.get('n') or '')
            if am:
                req = []
                extra = list(extra) + [AIR_BASE[am.group(1)] + 12 * k for k in range(4)]
            if s.get('any'):                 # equivalent versions (Ralf hop j.C 119 = hyperhop j.C 131, ATG 2026-12-02): any listed action hits
                req = []
            if s.get('mash'):                # `mash P` in the file: the mash-only actions are required too (Vanessa 41236P 192 / 193)
                ma = (alt or {}).get(f"{s['cid']}:{s.get('n')}:mash")
                if not ma:
                    raise ValueError(f"mash step {s['cid']}:{s.get('n')} has no '...:mash' entry in alt.json")
                req += [a for a in ma if a not in req]
            cand = req + [s['start']] + list(extra) + list(s.get('more', []))
            if am and s.get('jt') is not None:
                cand = [AIR_BASE[am.group(1)] + 12 * k + d for k in s['jt'] for d in (0, -1, 1)]
            for a in cand:
                if a not in acts:
                    acts.append(a)
            nreq = min(len(req), NACT, 7)
            out.append((KIND[k] | (KF_THROW if s.get('throw') else 0), s['cid'], (nreq << 5) | min(s['hits'], 31), acts[:NACT]))
        elif k in ('MISS', 'BLOCK'):
            # BLOCK (blocked by the dummy, blockstring before a guard crush): the combo counter does not see blocked hits,
            # so it is checked like MISS (the step's action starts)
            acts = [s.get('start', s['acts'][0])]
            key = f"{s['cid']}:{s.get('n')}"
            extra = (alt or {}).get(key, []) if re.search(r'[PK]', s.get('n') or '') else []
            for a in list(extra) + EQUIV_MISS.get(key, []):     # either button version counts for a whiff too
                if a not in acts and len(acts) < NACT:
                    acts.append(a)
            out.append((KIND['MISS'], s['cid'], 0, acts))
        elif k == 'SHIFT':
            out.append((KIND[k], s['cid'], 0, []))
        elif k == 'STUN':
            out.append((KIND[k], 0, 0, []))
        else:
            raise ValueError(k)
        if s.get('restart_ok'):
            out[-1] = (out[-1][0] | KF_RESTART,) + out[-1][1:]
    return out


def trial_table(trials):
    n = len(trials)
    head = bytearray(struct.pack('<BB', n, 0) + b'\0' * (2 * n))
    head += b'\0' * (-len(head) % 4)
    tmp = []
    for i, t in enumerate(trials):
        txt = []
        for g in glyphs(f"{i + 1}/{n}: {t['name']}"):
            txt += [g, TITLE]
        txt += [NL, NEUTRAL]
        lines = display_pairs(t['src'], t.get('spans', []))
        if len(lines) > MAX_LINES:
            print(f"  WARNING trial {i + 1} {t['name']!r}: {len(lines)} notation lines (> {MAX_LINES})")
        for ln in lines:
            for c, k in ln:
                txt += [glyphs(c)[0], k]
            txt += [NL, NEUTRAL]
        tmp.append((t['start_x'], conv_steps(t['steps'], t.get('alt')), bytes(txt + [END, NEUTRAL]), t.get('flags', 0),
                    t.get('demo'), t.get('start', 0)))
    offs, pos = [], len(head)
    for _, steps, _, _, _, _ in tmp:
        offs.append(pos)
        pos += HDR + STEP_SIZE * len(steps)
    tlen = sum(len(x[2]) for x in tmp)
    dpos = pos + tlen + (-(pos + tlen) % 4)          # play demos after the texts: u16 count + words (COMMAND record format)
    demos, doffs = bytearray(), []
    for x in tmp:
        d = x[4]
        if d:
            doffs.append(dpos + len(demos))
            demos += struct.pack(f'<H{len(d)}H', len(d), *d) + bytes(2 * DEMO_TAIL)
            demos += b'\0' * (-len(demos) % 4)
        else:
            doffs.append(0)
    assert dpos + len(demos) <= 0xFFFF, f"trial table {dpos + len(demos):#x} bytes, u16 offsets overflow"
    body, texts = bytearray(), bytearray()
    for ((x1, x2), steps, txt, flags, _, start), doff in zip(tmp, doffs):
        body += struct.pack('<BBHHHHH', len(steps), start, x1, x2, pos + len(texts), flags, doff)
        vis = 0
        for kind, cid, hits, acts in steps:
            vis += (kind & KIND_MASK) != KIND['STUN']
            body += struct.pack(f'<BBBB{NACT}H', kind, cid, hits, vis, *(list(acts) + [0] * (NACT - len(acts))))
        texts += txt
    for i, o in enumerate(offs):
        struct.pack_into('<H', head, 2 + 2 * i, o)
    t = bytes(head + body + texts)
    t += b'\0' * (dpos - len(t)) + bytes(demos)
    assert len(t) <= TT_END - TT, len(t)
    return t


def li(reg, addr):
    hi, lo = M.hi_lo(addr)
    return f"    lui {reg}, {hi:#x}\n    addiu {reg}, {reg}, {M.sx(lo)}"


def saddr(k):
    """t5 = t1 (trial) + 16 * k; step fields at +12 kind, +13 cid, +14 hits, +16 actions (header 12 bytes)."""
    return f"""
    sll $t5, {k}, 4
    addu $t5, $t5, $t1"""


def match(k, out, tag):
    """out = action slot + 1 if step k (register) is HIT, char id == t3 and action t2 is in its list, else 0.  Uses t5-t7."""
    return f"""{saddr(k)}
    daddu {out}, $zero, $zero
    lbu $t6, 12($t5)
    andi $t6, $t6, {KIND_MASK:#x}
    addiu $t7, $zero, 1
    bne $t6, $t7, m_no_{tag}
    nop
    lbu $t6, 13($t5)
    bne $t6, $t3, m_no_{tag}
    addiu $t7, $zero, {NACT}
m_lp_{tag}:
    lhu $t6, 16($t5)
    beqz $t6, m_no_{tag}
    nop
    beq $t6, $t2, m_yes_{tag}
    addiu $t7, $t7, -1
    bnez $t7, m_lp_{tag}
    addiu $t5, $t5, 2
    b m_no_{tag}
    nop
m_yes_{tag}:
    addiu {out}, $zero, {NACT}
    subu {out}, {out}, $t7
m_no_{tag}:
"""


def num(tag):
    """Writes the number t6 (0..99) as glyphs at s0 (advances s0).  Uses t5, t6, t7."""
    return f"""
    daddu $t5, $zero, $zero
n0_{tag}:
    sltiu $t7, $t6, 10
    bnez $t7, nt_{tag}
    nop
    addiu $t6, $t6, -10
    b n0_{tag}
    addiu $t5, $t5, 1
nt_{tag}:
    beqz $t5, n1_{tag}
    nop
    addiu $t7, $t5, {G['1'] - 1}
    sb $t7, 0($s0)
    addiu $s0, $s0, 1
n1_{tag}:
    bnez $t6, n2_{tag}
    addiu $t7, $t6, {G['1'] - 1}
    addiu $t7, $zero, {G['0']}
n2_{tag}:
    sb $t7, 0($s0)
    addiu $s0, $s0, 1
"""


def req_ok(k, tag):
    """t6 = 1 if step k (register) has all its required hit actions hit (mask TS+0x16, count = top 3 bits of byte +14),
    else 0.  Steps without requirement (MISS, SHIFT, STUN) are always complete.  Uses t5-t7."""
    return f"""{saddr(k)}
    lbu $t7, 14($t5)
    srl $t7, $t7, 5
    addiu $t6, $zero, 1
    sllv $t6, $t6, $t7
    addiu $t6, $t6, -1
    lbu $t5, 0x16($t0)
    and $t5, $t5, $t6
    xor $t5, $t5, $t6
    sltiu $t6, $t5, 1
"""


def fail():
    return """
    lbu $t6, 7($t0)
    addiu $t6, $t6, 1
    sb $t6, 7($t0)
    daddu $t4, $zero, $zero
    sb $zero, 1($t0)"""


QR_GUARD = TS + 0x1C          # u8: frames left in which TE_FRAME re-checks the QUICK RESET result
QR_GUARD_FRAMES = 30


def qr_guard_code():
    """Safety net after a QUICK RESET with order reset (ATG 2026-11-27, his emulator only, reproducible: tag / quick shift
    away from the start char (team member 0), QUICK RESET -> order and states restored, but the final QRC had no effect: the
    start char stayed hidden (+0x8C = 0x3E, bench flags) on her bench position; a second QUICK RESET fixed it). For
    QR_GUARD_FRAMES frames after a QUICK RESET, once the order reset is no longer pending (TRD+1 == 0): if the point char of
    either side is still hidden (+0x8C & 0x3C), run QRC again."""
    t1 = 0x248
    return f"""
{li('$t0', TS)}
    lbu $t6, {QR_GUARD - TS:#x}($t0)
    beqz $t6, qg_out
    nop
{li('$t7', M.TRD)}
    lbu $t7, 1($t7)
    bnez $t7, qg_out
    nop
    addiu $t6, $t6, -1
    sb $t6, {QR_GUARD - TS:#x}($t0)
{li('$t9', M.TEAM0)}
    addiu $t5, $zero, 2
    daddu $t4, $zero, $zero
qg_side:
    lbu $t6, 3($t9)
    sltiu $t7, $t6, 3
    beqz $t7, qg_next
    sll $t6, $t6, 2
    addu $t6, $t6, $t9
    lw $t6, 0x78($t6)
    beqz $t6, qg_next
    nop
    lw $t6, 0x10($t6)
    beqz $t6, qg_next
    nop
    lbu $t6, 0x8C($t6)
    andi $t6, $t6, 0x3C
    or $t4, $t4, $t6
qg_next:
    addiu $t5, $t5, -1
    bnez $t5, qg_side
    addiu $t9, $t9, {t1:#x}
    beqz $t4, qg_out
    nop
    lbu $t6, {QR_GUARD + 1 - TS:#x}($t0)
    addiu $t6, $t6, 1
    sb $t6, {QR_GUARD + 1 - TS:#x}($t0)
    jal {M.QRC:#x}
    daddu $a0, $zero, $zero
qg_out:
"""


def check_code():
    """Order per frame: HIT (attributed to the previous point when the point changed this frame), SHIFT, STUN, MISS, DROP."""
    d1 = 0x248
    return f"""
{li('$t0', TS)}
    lw $t1, {TTP - TS:#x}($t0)
    bnez $t1, te_go
    nop
    b te_tail
    sw $zero, 0x18($t0)
te_go:
    lbu $t6, 0x0D($t0)
    lbu $t7, 0($t1)
    sltu $t5, $t6, $t7
    bnez $t5, te_idx
    nop
    daddu $t6, $zero, $zero
    sb $zero, 0x0D($t0)
te_idx:
    sll $t6, $t6, 1
    addu $t6, $t6, $t1
    lhu $t6, 2($t6)
    addu $t1, $t1, $t6
    sw $t1, 0x18($t0)
    lbu $t8, 0($t1)
{li('$t9', M.TEAM0)}
    lbu $a1, 7($t9)
    lbu $a2, 2($t0)
    sb $a1, 2($t0)
    lbu $t6, 3($t0)
    bnez $t6, te_tail
    nop
    sb $zero, 0x0B($t0)
    sh $zero, {DUMMY_ACT - TS:#x}($t0)
    lbu $t6, {d1 + 3:#x}($t9)
    sll $t6, $t6, 2
    addu $t6, $t6, $t9
    lw $t6, {d1 + 0x78:#x}($t6)
    beqz $t6, te_nod
    nop
    lw $t6, 0x10($t6)
    beqz $t6, te_nod
    nop
    lhu $t7, 0xEC($t6)
    sh $t7, {DUMMY_ACT - TS:#x}($t0)
    lbu $t6, 0x4F0($t6)
    andi $t6, $t6, 0x40
    sb $t6, 0x0B($t0)
te_nod:
    lbu $a3, 3($t9)
    sll $t6, $a3, 2
    addu $t6, $t6, $t9
    lw $t6, 0x78($t6)
    beqz $t6, te_tail
    nop
    lw $v1, 0x10($t6)
    beqz $v1, te_tail
    nop
    lhu $t2, 0xEC($v1)
    lhu $t3, 0xEA($v1)
    lhu $a0, 0x10($t0)
    sh $a0, {PREV2 - TS:#x}($t0)
    sh $t2, 0x10($t0)
    lhu $s2, 0xEE($v1)
    lhu $t6, 0x1E($t0)
    sh $s2, 0x1E($t0)
    xor $s2, $s2, $t6
    lbu $t4, 0($t0)
    lbu $t6, 0x0A($t0)
    xor $t6, $t6, $a3
    sb $t6, 0x15($t0)
    sb $a3, 0x0A($t0)
    daddu $v1, $t2, $zero
    daddu $a3, $t3, $zero
# --- HIT (t2 / t3 = attacker action / char id; restored to the current point afterwards)
    sltu $t6, $a2, $a1
    beqz $t6, te_shift
    nop
    subu $t9, $a1, $a2
    lbu $t6, 0x15($t0)
    beqz $t6, te_hcur
    nop
    lhu $t2, 0x12($t0)
    b te_h0
    lbu $t3, 0x14($t0)
te_hcur:
    addiu $t6, $t2, -85
    sltiu $t6, $t6, 2
    beqz $t6, te_h0
    nop
    lhu $t2, 0x12($t0)
te_h0:
    lbu $t6, {DROP_PEND - TS:#x}($t0)
    beqz $t6, te_h0b
    lhu $t6, {DUMMY_PREV - TS:#x}($t0)
    sltiu $t6, $t6, {DUMMY_FREE}
    beqz $t6, te_h0b                 # the hit came while the dummy was still down (OTG): the trial goes on
    nop
    daddu $t4, $zero, $zero          # the dummy was already up before this hit: the drop counts (ATG: must be the OTG)
    sb $zero, 1($t0)
te_h0b:
    sb $zero, {DROP_PEND - TS:#x}($t0)
    sh $t2, 4($t0)
    sb $t3, 6($t0)
    lhu $t6, 8($t0)
    addu $t6, $t6, $t9
    sh $t6, 8($t0)
    daddu $a0, $zero, $zero
    sltu $t6, $t4, $t8
    beqz $t6, te_h1
    nop
{match('$t4', '$a0', 'adv')}
te_h1:
    daddu $v0, $zero, $zero
    beqz $t4, te_h2
    addiu $s1, $t4, -1
{match('$s1', '$v0', 'abs')}
te_h2:
    beqz $a0, te_h3
    nop
    beqz $t4, te_adv
    nop
{req_ok('$s1', 'adv')}
    beqz $t6, te_h3
    nop
    beqz $v0, te_adv
    nop
{saddr('$s1')}
    lbu $t6, 14($t5)
    andi $t6, $t6, 0x1F
    lbu $t7, 1($t0)
    sltu $t6, $t7, $t6
    bnez $t6, te_abs
    nop
te_adv:
    addiu $t4, $t4, 1
    sb $t9, 1($t0)
    addiu $t6, $a0, -1
    addiu $t7, $zero, 1
    sllv $t7, $t7, $t6
    b te_hend
    sb $t7, 0x16($t0)
te_h3:
    bnez $v0, te_abs
    nop
    bnez $a0, te_h3x                 # the current action matched but its required hits are not complete yet: no retry
    nop
    sltu $t6, $t4, $t8
    beqz $t6, te_h3x
    nop
    lhu $t6, {PREV2 - TS:#x}($t0)
    beqz $t6, te_h3x
    nop
    beq $t6, $t2, te_h3x
    nop
    sh $t2, {SAVE2 - TS:#x}($t0)     # RETRY with the previous frame's action: a chain / cancel (5A > 5B pressed fast, ATG 2026-12-02)
    daddu $t2, $t6, $zero            # switches the action in the very tick the first move's hit counts
{match('$t4', '$a0', 'rty')}
    lhu $t2, {SAVE2 - TS:#x}($t0)
    beqz $a0, te_h3x
    nop
    b te_adv
    nop
te_h3x:
    sltiu $s1, $t4, 1                # s1 = 1: the fail happens at step 0 (wrong first hit, e.g. 623P instead of the 5E counter)
{fail()}
{match('$t4', '$a0', 'fst')}
    beqz $a0, te_h3n
    nop
    b te_adv
    nop
te_h3n:
    beqz $s1, te_hend
    addiu $t6, $zero, 1
    b te_hend
    sb $t6, {F0FAIL - TS:#x}($t0)
te_abs:
    lbu $t6, 1($t0)
    addu $t6, $t6, $t9
    sb $t6, 1($t0)
    addiu $t6, $v0, -1
    addiu $t7, $zero, 1
    sllv $t7, $t7, $t6
    lbu $t6, 0x16($t0)
    or $t6, $t6, $t7
    sb $t6, 0x16($t0)
te_hend:
    daddu $t2, $v1, $zero
    daddu $t3, $a3, $zero
# --- THROW (the dummy is grabbed this frame; the combo counter stays)
te_shift:
    lhu $t6, {DUMMY_ACT - TS:#x}($t0)
    lhu $t7, {DUMMY_PREV - TS:#x}($t0)
    sh $t6, {DUMMY_PREV - TS:#x}($t0)
    sltiu $t5, $t6, {THROWN_MIN}
    bnez $t5, te_shift2
    sltiu $t5, $t7, {THROWN_MIN}
    beqz $t5, te_shift2
    sltu $t6, $t4, $t8
    beqz $t6, te_shift2
    nop
{saddr('$t4')}
    lbu $t6, 12($t5)
    andi $t6, $t6, {KF_THROW}
    beqz $t6, te_shift2
    nop
{match('$t4', '$a0', 'thr')}
    beqz $a0, te_shift2
    nop
    b te_adv
    addiu $t9, $zero, 1
# --- SHIFT
te_shift2:
    lbu $t6, 0x15($t0)
    beqz $t6, te_stun
    or $t6, $a1, $a2
    beqz $t6, te_stun
    nop
    sltu $t6, $t4, $t8
    beqz $t6, te_fin
    nop
{saddr('$t4')}
    lbu $t6, 12($t5)
    andi $t6, $t6, {KIND_MASK:#x}
    addiu $t7, $zero, 2
    bne $t6, $t7, te_sfail
    nop
    lbu $t6, 13($t5)
    bne $t6, $t3, te_sfail
    nop
    addiu $t4, $t4, 1
    b te_stun
    sb $zero, 1($t0)
te_sfail:
{fail()}
# --- STUN
te_stun:
    sltu $t6, $t4, $t8
    beqz $t6, te_drop                # all steps reached but the last one incomplete (Vanessa 41236P without mash): a drop must
                                     # still reset (was te_fin: d stayed, nothing turned red; ATG, trials-ui-test2)
    nop
{saddr('$t4')}
    lbu $t6, 12($t5)
    andi $t6, $t6, {KIND_MASK:#x}
    addiu $t7, $zero, 4
    bne $t6, $t7, te_miss
    nop
    lbu $t6, 0x0B($t0)
    beqz $t6, te_miss
    nop
    addiu $t4, $t4, 1
    b te_fin
    sb $zero, 1($t0)
# --- MISS (t5 = step d, t6 = its kind)
te_miss:
    addiu $t7, $zero, 3
    bne $t6, $t7, te_drop
    nop
    bne $t2, $a0, te_mstart
    nop
    beqz $s2, te_drop
    nop
te_mstart:
    lbu $t6, 13($t5)
    bne $t6, $t3, te_drop
    nop
    addiu $t7, $zero, {NACT}
te_mlp:
    lhu $t6, 16($t5)
    beqz $t6, te_drop
    nop
    beq $t6, $t2, te_mhit
    addiu $t7, $t7, -1
    bnez $t7, te_mlp
    addiu $t5, $t5, 2
    b te_drop
    nop
te_mhit:
    addiu $t4, $t4, 1
    sb $zero, 1($t0)
# --- DROP (a drop only resets once the dummy has recovered: DROP_PEND)
te_drop:
    lbu $t6, {DROP_PEND - TS:#x}($t0)
    beqz $t6, te_dchk
    lhu $t7, {DUMMY_ACT - TS:#x}($t0)
    sltiu $t7, $t7, {DUMMY_FREE}
    beqz $t7, te_dchk                # still in a hit / knockdown action: a late hit (OTG descale) may go on with the trial
    nop
    sb $zero, {DROP_PEND - TS:#x}($t0)
    daddu $t4, $zero, $zero
    sb $zero, 1($t0)
te_dchk:
    bnez $a1, te_fin
    nop
    beqz $a2, te_fin
    nop
    lbu $t6, 0x0B($t0)
    bnez $t6, te_fin
    nop
    beqz $t4, te_fin
    addiu $s1, $t4, -1
{saddr('$s1')}
    lbu $t6, 12($t5)
    andi $t6, $t6, {KIND_MASK:#x}
    addiu $t7, $zero, 4
    beq $t6, $t7, te_fin
    nop
    sltu $t6, $t4, $t8
    beqz $t6, te_drst
    nop
{saddr('$t4')}
    lbu $t6, 12($t5)
    andi $t6, $t6, {KF_RESTART}
    bnez $t6, te_fin                 # recorded RESTART: the counter may fall to 0 before this step (Duck 9, Kula 14 ...)
    nop
te_drst:
    addiu $t6, $zero, 1
    sb $t6, {DROP_PEND - TS:#x}($t0)
te_fin:
    sb $t3, 0x14($t0)
    addiu $t6, $t2, -85
    sltiu $t6, $t6, 2
    bnez $t6, te_f1
    nop
    sh $t2, 0x12($t0)
te_f1:
    sb $t4, 0($t0)
    bne $t4, $t8, te_tail
    addiu $s1, $t4, -1
{req_ok('$s1', 'clr')}
    beqz $t6, te_tail
    nop
    lbu $t7, {DEMO_ON - TS:#x}($t0)
    beqz $t7, te_clr
    addiu $t6, $zero, 1
    b te_tail
    sb $t6, {DEMO_OK - TS:#x}($t0)
te_clr:
    sb $t6, 3($t0)
    jal {CLR_SET:#x}
    nop
    jal {ANA_LEAF:#x}
    daddu $a0, $v0, $zero
"""


def draw_code():
    """Trial text (glyph, step) pairs into BUF2, plus a "CLEAR" line after a CLEAR, drawn line by line with the text printer.
    Colour per glyph (spec section 23): step < shown count (complete steps, CLEAR = all) -> COL_DONE, else white.  When the shown
    count falls (fail / drop) FAILR = the count before it, and until the count rises again the failed try stays on screen:
    step < FAILR -> COL_DONE, step == FAILR (the step that was missed) -> COL_FAIL (ATG, trials-ui-test1).
    Glyphs with HITFLAG (move part of a `mash` step) use the raw reached count instead (blue once the move hit), live and in the
    fail view (FAILD), so a missing mash only turns `mash X` red.  s4 = shown | FAILR << 8 | raw << 16 | FAILD << 24.
    The recorder's MSG (one byte per glyph) is drawn white.  s3 = stride (1 MSG, 2 pairs), s4 = shown count | FAILR << 8."""
    g_hi, g_lo = M.hi_lo(M.GLYPHTAB)
    c_hi, c_lo = M.hi_lo(M.CTX)
    out = [f"""
te_tail:
{li('$t0', TS)}
    lw $t1, 0x18($t0)
    lbu $t6, {MSG_FLAG - TS:#x}($t0)
    beqz $t6, td_norm
    nop
    addiu $s3, $zero, 1
    daddu $s4, $zero, $zero
    addiu $s0, $t0, {MSG - TS:#x}
    addiu $s1, $zero, {DISP_X}
    b td_lp
    addiu $s2, $zero, {MSG_Y}
td_norm:
    beqz $t1, td_out
    nop
    lbu $t6, {TFLAG - TS:#x}($t0)
    beqz $t6, td_shown
    lui $t6, {M.hi_lo(PAUSE_FLAG)[0]:#x}
    lbu $t6, {M.sx(M.hi_lo(PAUSE_FLAG)[1])}($t6)
    bnez $t6, td_out
    nop
td_shown:
    daddu $s4, $zero, $zero
    lbu $t6, 0($t0)
    daddu $t8, $t6, $zero
    beqz $t6, td_dd
    nop
    addiu $s1, $t6, -1
{req_ok('$s1', 'disp')}
    addu $s4, $s1, $t6
td_dd:
    lbu $t6, 3($t0)
    beqz $t6, td_dd2
    nop
    addiu $s4, $zero, 0xFF
    addiu $t8, $zero, 0xFF
td_dd2:
    lbu $t7, {LASTD - TS:#x}($t0)
    sltu $t6, $t8, $t7
    beqz $t6, td_up
    nop
    sb $t7, {FAILD - TS:#x}($t0)
    sb $zero, {FAGE - TS:#x}($t0)
    lbu $t6, {LASTDD - TS:#x}($t0)
    sb $t6, {FAILR - TS:#x}($t0)
td_up:
    sltu $t6, $t7, $t8
    beqz $t6, td_keep
    nop
    sb $zero, {FAILD - TS:#x}($t0)
    sb $zero, {FAILR - TS:#x}($t0)
td_keep:
    lbu $t6, {FAGE - TS:#x}($t0)
    sltiu $t7, $t6, 255
    addu $t6, $t6, $t7
    sb $t6, {FAGE - TS:#x}($t0)
    lbu $t6, {F0FAIL - TS:#x}($t0)
    beqz $t6, td_keep2
    nop
    sb $zero, {F0FAIL - TS:#x}($t0)
    lbu $t6, {FAILD - TS:#x}($t0)
    beqz $t6, td_f0set
    nop
    lbu $t6, {FAGE - TS:#x}($t0)
    sltiu $t6, $t6, 45
    bnez $t6, td_keep2                 # a fail view of the previous try is still shown: keep it (a late 623P hitting after the combo dropped
    nop                                # must not wipe the red 623P with a red 2A, ATG 2026-12-02); an old view (45+ frames) is replaced
td_f0set:
    sb $zero, {FAGE - TS:#x}($t0)
    addiu $t6, $zero, 1
    sb $t6, {FAILD - TS:#x}($t0)       # fail view with nothing reached: FAILR 0 = step 0 red
    sb $zero, {FAILR - TS:#x}($t0)
td_keep2:
    sb $t8, {LASTD - TS:#x}($t0)
    sb $s4, {LASTDD - TS:#x}($t0)
    lbu $t6, {FAILR - TS:#x}($t0)
    sll $t6, $t6, 8
    or $s4, $s4, $t6
    andi $t6, $t8, 0xFF
    sll $t6, $t6, 16
    or $s4, $s4, $t6
    lbu $t6, {FAILD - TS:#x}($t0)
    sll $t6, $t6, 24
    or $s4, $s4, $t6
    addiu $s3, $zero, 2
{li('$s0', BUF2)}
    lw $a0, {TTP - TS:#x}($t0)
    lhu $t6, 6($t1)
    addu $a0, $a0, $t6
    daddu $a1, $s0, $zero
    jal {TE_WIN:#x}
    daddu $a2, $s4, $zero
    daddu $s0, $v0, $zero
{li('$t0', TS)}
    lbu $t6, 3($t0)
    beqz $t6, td_end
    nop"""]
    out.append(f"""
{li('$t7', CL_DATA)}
td_cl:
    lbu $t6, 0($t7)
    lbu $t5, 1($t7)
    addiu $t4, $zero, {END}
    beq $t6, $t4, td_end
    addiu $t4, $zero, {SHOWN}
    bne $t6, $t4, td_hn
    nop
    lbu $t4, {CL_SHOWN - TS:#x}($t0)
    beqz $t4, td_end
    nop
    b td_cl
    addiu $t7, $t7, 2
td_hn:
    addiu $t4, $zero, {HINTS}
    bne $t6, $t4, td_clc
    nop
    lbu $t4, {LK_T - TS:#x}($t0)
    sltiu $t4, $t4, {LK_GRACE}
    bnez $t4, td_end
    nop
    b td_cl
    addiu $t7, $t7, 2
td_clc:
    sb $t6, 0($s0)
    sb $t5, 1($s0)
    addiu $t7, $t7, 2
    b td_cl
    addiu $s0, $s0, 2
""")
    out.append(f"""
td_end:
    addiu $t6, $zero, {END}
    sb $t6, 0($s0)
    jal {TE_BAN:#x}
    nop
{li('$t0', TS)}
    lbu $t6, 3($t0)
    beqz $t6, td_nobox
    lbu $t6, {LK_T - TS:#x}($t0)
    sltiu $t6, $t6, {LK_GRACE}
    bnez $t6, td_nobox
    nop
{li('$t6', CL_BOX)}
    daddu $a0, $t6, $zero
    lui $a1, {M.hi_lo(M.CTX)[0]:#x}
    addiu $a1, $a1, {M.sx(M.hi_lo(M.CTX)[1])}
    daddu $a2, $zero, $zero
    addiu $a3, $zero, 1
    lw $t0, 8($t6)
    daddu $t1, $zero, $zero
    lwc1 $f12, 0xC($t6)
    lwc1 $f13, 0x10($t6)
    lwc1 $f14, 0x14($t6)
    lui $t2, 0x4400
    jal {M.PRINTER:#x}
    mtc1 $t2, $f15
{li('$t6', CL_BOX)}
    lui $t7, {M.hi_lo(TXT_N)[0]:#x}
    lw $t7, {M.sx(M.hi_lo(TXT_N)[1])}($t7)
    blez $t7, td_nobox
    addiu $t7, $t7, -1
    addiu $t5, $zero, 0x118
    mult $t7, $t5
    mflo $t7
{li('$t5', TXT_ENT)}
    addu $t7, $t7, $t5
    lw $t5, 0x114($t7)
    lui $t4, {TXT_CB >> 16:#x}
    ori $t4, $t4, {TXT_CB & 0xFFFF:#x}
    bne $t5, $t4, td_nobox
    nop
    lw $t5, 0x18($t6)
    sw $t5, 0x38($t7)
    lw $t5, 0x1C($t6)
    sw $t5, 0x3C($t7)
td_nobox:
{li('$s0', BUF2)}
td_draw:
    addiu $s1, $zero, {DISP_X}
    addiu $s2, $zero, {DISP_Y}
td_lp:
    lbu $t4, 0($s0)
    addiu $t5, $zero, {END}
    beq $t4, $t5, td_out
    nop
    addiu $t5, $zero, {NL}
    bne $t4, $t5, td_ch
    nop
    addiu $s1, $zero, {DISP_X}
    b td_nx
    addiu $s2, $s2, {LINE_DY}
td_ch:
    addiu $t5, $zero, {POSX}
    bne $t4, $t5, td_py
    lbu $t6, 1($s0)
    b td_nx
    sll $s1, $t6, 2
td_py:
    addiu $t5, $zero, {POSY}
    bne $t4, $t5, td_ch2
    nop
    b td_nx
    sll $s2, $t6, 1
td_ch2:
    addiu $t5, $zero, {G[' ']}
    beq $t4, $t5, td_sp
    nop
    addiu $t9, $zero, -1
    addiu $t6, $zero, 1
    beq $s3, $t6, td_col
    nop
    lbu $t6, 1($s0)
    addiu $t5, $zero, {NEUTRAL}
    beq $t6, $t5, td_col
    addiu $t5, $zero, {TITLE}
    bne $t6, $t5, td_step
    nop
{li('$t5', WSTATE)}
    lbu $t5, 1($t5)
    nop
    sll $t5, $t5, 3
    sltiu $t7, $t5, 0x100
    bnez $t7, td_al
    nop
    addiu $t5, $zero, 0xFF
td_al:
    sll $t7, $t5, 24
{li('$t5', TS)}
    lw $t5, 0x18($t5)
    lbu $t5, 9($t5)
    andi $t5, $t5, {CLR_BIT}
    beqz $t5, td_alpha
    nop
    lui $t9, {COL_TITLE >> 16:#x}
    ori $t9, $t9, {COL_TITLE & 0xFFFF:#x}
td_alpha:
    sll $t9, $t9, 8
    srl $t9, $t9, 8
    b td_col
    or $t9, $t9, $t7
td_step:
    andi $t7, $t6, {HITFLAG}
    andi $t6, $t6, 0x3F
    srl $t5, $s4, 24
    andi $t5, $t5, 0xFF
    bnez $t5, td_fv
    nop
    beqz $t7, td_lv
    andi $t5, $s4, 0xFF
    srl $t5, $s4, 16
    andi $t5, $t5, 0xFF
td_lv:
    sltu $t5, $t6, $t5
    bnez $t5, td_blue
    nop
    b td_col
    nop
td_fv:
    beqz $t7, td_fv2
    nop
    sltu $t8, $t6, $t5
    bnez $t8, td_blue
    nop
td_fv2:
    srl $t5, $s4, 8
    andi $t5, $t5, 0xFF
    sltu $t8, $t6, $t5
    bnez $t8, td_blue
    nop
    bne $t6, $t5, td_col
    nop
    lui $t9, {COL_FAIL >> 16:#x}
    b td_col
    ori $t9, $t9, {COL_FAIL & 0xFFFF:#x}
td_blue:
    lui $t9, {COL_DONE >> 16:#x}
    ori $t9, $t9, {COL_DONE & 0xFFFF:#x}
td_col:
    sll $t4, $t4, 3
    lui $t0, {g_hi:#x}
    addiu $t0, $t0, {M.sx(g_lo)}
    addu $a0, $t0, $t4
    lui $a1, {c_hi:#x}
    addiu $a1, $a1, {M.sx(c_lo)}
    daddu $a2, $zero, $zero
    addiu $a3, $zero, 1
    or $t0, $t9, $zero
    daddu $t1, $zero, $zero
    mtc1 $s1, $f0
    cvt.s.w $f12, $f0
    mtc1 $s2, $f1
    cvt.s.w $f13, $f1
    lui $t2, 0x4188
    mtc1 $t2, $f14
    lui $t2, 0x4400
    mtc1 $t2, $f15
    jal {M.PRINTER:#x}
    nop
    addiu $s1, $s1, {ADV}
    b td_nx
    nop
td_sp:
    addiu $s1, $s1, {ADV_SP}
td_nx:
    b td_lp
    addu $s0, $s0, $s3
td_out:
""")
    return "\n".join(out)


def arrow_draw(u):
    """one 16 x 16 direction arrow of the INPUT display (SPR03 page 1 v 128, resident in the trials fight); $s2 = x, $s1 = y."""
    return f"""
    lui $t9, {M.hi_lo(SPRQ_N)[0]:#x}
    lw $t8, {M.sx(M.hi_lo(SPRQ_N)[1])}($t9)
    sltiu $t8, $t8, {SPRQ_LIMIT:#x}
    beqz $t8, wa_skip_{u}
    nop
    daddu $a0, $s2, $zero
    daddu $a1, $s1, $zero
    addiu $a2, $zero, -0x57cd
    addiu $a3, $zero, 16
    addiu $t0, $zero, 16
    addiu $t1, $zero, {u}
    addiu $t2, $zero, 128
    addiu $t3, $zero, 16
    addiu $t6, $zero, 16
    sd $t6, 0($sp)
    addiu $t6, $zero, 0xFF
    sd $t6, 8($sp)
    sd $zero, 0x10($sp)
    addiu $t6, $zero, 1
    jal 0x302ea0
    sd $t6, 0x18($sp)
wa_skip_{u}:"""


def code_win():
    """TE_WIN(a0 = trial text pairs, a1 = BUF2, a2 = the draw code's s4): copies the text, v0 = address of the END pair.  The real
    PS2 slows down from about 145 glyphs on (4 notation lines, ATG 2026-12-03; PCSX2 does not), so only the title and WIN_LINES
    notation lines are shown.  The window starts at the top; its first line
    is the line of the LAST DONE step (or of the step before the missed one), the next line below, so a line's last move is seen
    turning blue before it scrolls (ATG 2026-12-04); arrows behind the first / last shown line mark hidden lines."""
    return M.opt_asm(f"""
    andi $t9, $a2, 0xFF
    srl $t0, $a2, 24
    beqz $t0, w_cur
    nop
    srl $t9, $a2, 8
    andi $t9, $t9, 0xFF
w_cur:
{li('$t0', TS)}
    lbu $t1, 0x0D($t0)
{li('$t0', WSTATE)}
    lbu $t2, 0($t0)
    addiu $t1, $t1, 1
    lbu $t3, 1($t0)
    beq $t1, $t2, w_same
    nop
    sb $t1, 0($t0)
    addiu $t3, $zero, {TITLE_T}
w_same:
    beqz $t9, w_run
    nop
    daddu $t3, $zero, $zero
w_run:
    beqz $t3, w_stored
    nop
    addiu $t3, $t3, -1
w_stored:
    sb $t3, 1($t0)
    beqz $t9, w_first
    nop
    addiu $t9, $t9, -1
w_first:
    daddu $t0, $a0, $zero
    daddu $t1, $zero, $zero
    daddu $t2, $zero, $zero
    addiu $t3, $zero, {END}
    addiu $t4, $zero, {NL}
w_scan:
    lbu $t5, 0($t0)
    lbu $t6, 1($t0)
    beq $t5, $t3, w_scanned
    addiu $t0, $t0, 2
    bne $t5, $t4, w_glyph
    nop
    b w_scan
    addiu $t1, $t1, 1
w_glyph:
    beqz $t1, w_scan
    sltiu $t7, $t6, 0x80
    beqz $t7, w_scan
    andi $t6, $t6, 0x3F
    bnez $t2, w_scan
    sltu $t7, $t6, $t9
    bnez $t7, w_scan
    nop
    b w_scan
    daddu $t2, $t1, $zero
w_scanned:
    addiu $t1, $t1, -1
    bnez $t2, w_have
    nop
    daddu $t2, $t1, $zero
w_have:
    daddu $v1, $zero, $zero
    sltiu $t7, $t1, {WIN_LINES + 1}
    bnez $t7, w_copy
    nop
    addiu $v1, $t2, -1
    bgez $v1, w_max
    nop
    daddu $v1, $zero, $zero
w_max:
    addiu $t7, $t1, -{WIN_LINES}
    slt $t8, $t7, $v1
    beqz $t8, w_copy
    nop
    daddu $v1, $t7, $zero
w_copy:
{li('$t0', WSTATE)}
    lbu $t3, 1($t0)
    addiu $t4, $zero, {NL}
    daddu $t0, $a0, $zero
    daddu $t2, $zero, $zero
    addiu $t8, $zero, {G[' ']}
w_tw:
    lbu $t5, 0($t0)
    addiu $t0, $t0, 2
    beq $t5, $t4, w_twend
    nop
    beq $t5, $t8, w_tw
    addiu $t2, $t2, {ADV_SP}
    b w_tw
    addiu $t2, $t2, {ADV - ADV_SP}
w_twend:
    beqz $t3, w_notitle
    nop
    addiu $t7, $zero, 640
    subu $t7, $t7, $t2
    srl $t7, $t7, 3
    addiu $t5, $zero, {POSX}
    sb $t5, 0($a1)
    sb $t7, 1($a1)
    addiu $t5, $zero, {POSY}
    sb $t5, 2($a1)
    addiu $t5, $zero, {TITLE_Y // 2}
    sb $t5, 3($a1)
    addiu $a1, $a1, 4
w_tc:
    lbu $t5, 0($a0)
    lbu $t6, 1($a0)
    addiu $a0, $a0, 2
    beq $t5, $t4, w_tcend
    nop
    sb $t5, 0($a1)
    sb $t6, 1($a1)
    b w_tc
    addiu $a1, $a1, 2
w_tcend:
    addiu $t5, $zero, {POSX}
    sb $t5, 0($a1)
    addiu $t5, $zero, {DISP_X // 4}
    sb $t5, 1($a1)
    addiu $t5, $zero, {POSY}
    sb $t5, 2($a1)
    addiu $t5, $zero, {DISP_Y // 2}
    sb $t5, 3($a1)
    b w_body
    addiu $a1, $a1, 4
w_notitle:
    daddu $a0, $t0, $zero
w_body:
    daddu $a3, $a1, $zero
    addiu $t3, $zero, {END}
    addiu $t0, $zero, 1
w_loop:
    lbu $t5, 0($a0)
    lbu $t6, 1($a0)
    beq $t5, $t3, w_end
    addiu $a0, $a0, 2
    beqz $t0, w_keep
    addiu $t7, $t0, -1
    subu $t7, $t7, $v1
    sltiu $t7, $t7, {WIN_LINES}
    beqz $t7, w_skip
    nop
w_keep:
    sb $t5, 0($a1)
    sb $t6, 1($a1)
    addiu $a1, $a1, 2
w_skip:
    bne $t5, $t4, w_loop
    nop
    b w_loop
    addiu $t0, $t0, 1
w_end:
    sb $t3, 0($a1)
    sb $t6, 1($a1)
    sltiu $t7, $t1, {WIN_LINES + 1}
    bnez $t7, w_ret
    nop
    addiu $sp, $sp, -0x60
    sd $ra, 0x20($sp)
    sd $a1, 0x28($sp)
    sd $v1, 0x30($sp)
    sd $t1, 0x38($sp)
    sd $s1, 0x40($sp)
    sd $s2, 0x48($sp)
    addiu $t0, $zero, 1
    addiu $t2, $zero, {DISP_X}
    addiu $t3, $zero, {END}
    addiu $t4, $zero, {NL}
    addiu $t8, $zero, {G[' ']}
w_len:
    lbu $t5, 0($a3)
    addiu $a3, $a3, 2
    beq $t5, $t3, w_eol
    nop
    beq $t5, $t4, w_eol
    nop
    beq $t5, $t8, w_len
    addiu $t2, $t2, {ADV_SP}
    b w_len
    addiu $t2, $t2, {ADV - ADV_SP}
w_eol:
    addiu $t7, $zero, 1
    bne $t0, $t7, w_not1
    addiu $t7, $zero, {WIN_LINES}
    sw $t2, 0x50($sp)
w_not1:
    bne $t0, $t7, w_not3
    nop
    sw $t2, 0x58($sp)
w_not3:
    addiu $t2, $zero, {DISP_X}
    bne $t5, $t3, w_len
    addiu $t0, $t0, 1
    beqz $v1, w_noup
    nop
    lw $s2, 0x50($sp)
    addiu $s2, $s2, {ARROW_GAP}
    addiu $s1, $zero, {DISP_Y + ARROW_DY}
{arrow_draw(0)}
w_noup:
    ld $v1, 0x30($sp)
    ld $t1, 0x38($sp)
    addiu $t7, $v1, {WIN_LINES}
    slt $t7, $t7, $t1
    beqz $t7, w_nodown
    nop
    lw $s2, 0x58($sp)
    addiu $s2, $s2, {ARROW_GAP}
    addiu $s1, $zero, {DISP_Y + (WIN_LINES - 1) * LINE_DY + ARROW_DY}
{arrow_draw(64)}
w_nodown:
    ld $ra, 0x20($sp)
    ld $a1, 0x28($sp)
    ld $s1, 0x40($sp)
    ld $s2, 0x48($sp)
    addiu $sp, $sp, 0x60
w_ret:
    jr $ra
    daddu $v0, $a1, $zero
""", TE_WIN)


def clear_data():
    """CL_DATA pairs: CLEAR (step 0: blue, the shown count is 0xFF after a CLEAR) at CL_X / CL_Y, HINTS, the hint lines white."""
    d = bytearray([SHOWN, 0, HINTS, 0])        # the CLEAR!! itself is the SPR03 banner (TE_FRAME draw, spec 24.7)
    for i, line in enumerate(HINT_LINES):
        d += bytes([POSX, HINT_X // 4, POSY, (HINT_Y + i * LINE_DY) // 2])
        for g in glyphs(line):
            d += bytes([g, NEUTRAL])
    return bytes(d + bytes([END, 0]))


def box_data():
    u, v, w, h = BOX_RECT
    bx, by, bw, bh = BOX
    return struct.pack('<4HI5fI5H', u, v, w, h, BOX_COL, bx + bw / 2 - w / 2, by + bh / 2 - h / 2, BOX_KEY, bw / w, bh / h, CLEAR_SE,
                       BAN_W, BAN_H, BAN_X, BAN_Y, 0xFF)


def code_frame():
    return M.opt_asm(f"""
    bnez $a0, te_out
    nop
    addiu $sp, $sp, -0x40
    sd $ra, 0x38($sp)
    sd $a0, 0x30($sp)
    sd $s0, 0x28($sp)
    sd $s1, 0x20($sp)
    sd $s2, 0x18($sp)
    sd $s3, 0x10($sp)
    sd $s4, 0x08($sp)
{pend_code()}
    jal {TE_ANA:#x}
    nop
{demo_end_code()}
{lock_tick_code()}
{qr_guard_code()}
{check_code()}
{draw_code()}
    ld $ra, 0x38($sp)
    ld $a0, 0x30($sp)
    ld $s0, 0x28($sp)
    ld $s1, 0x20($sp)
    ld $s2, 0x18($sp)
    ld $s3, 0x10($sp)
    ld $s4, 0x08($sp)
    addiu $sp, $sp, 0x40
te_out:
    j {M.TR_QT:#x}
    nop
""", TE_FRAME)


def code_qr():
    """QUICK RESET hook (a0 = side, then `j TR_QR`).  Trials (TTP != 0): the trial index stays (TQ_SET from the pause menu /
    fight start); through the SELECT button (TE_QRS sets QSEL): LEFT held -> previous trial, RIGHT held -> next trial (both
    wrap), no direction restarts (ATG 2026-12-04); the QUICK RESET key binding restarts the same trial (directions and CLEAR do not change it, ATG 2026-11-28).
    All 5 rows of QR_TAB get the trial's start x (so the held direction cannot pick a Mad Gear corner row), SET gets the trial's
    ACTION (stand / crouch) and GUARD.  Normal practice (TTP == 0): QR_TAB is rewritten from M.QR_POS (undoes the trials rows)."""
    p_hi, p_lo = M.hi_lo(PAD0)
    norm = []
    for i, (x1, x2, fc) in enumerate(M.QR_POS):
        norm += [f"    addiu $t6, $zero, {x1}", f"    sh $t6, {8 * i}($t9)", f"    addiu $t6, $zero, {x2}",
                 f"    sh $t6, {8 * i + 2}($t9)", f"    addiu $t6, $zero, {fc}", f"    sh $t6, {8 * i + 4}($t9)"]
    norm = "\n".join(norm)
    return M.opt_asm(f"""
{li('$t0', TS)}
    lbu $t3, {QSEL - TS:#x}($t0)
    sb $zero, {QSEL - TS:#x}($t0)
    lbu $t6, {MSG_FLAG - TS:#x}($t0)
    bnez $t6, q_clr
    nop
    lw $t1, {TTP - TS:#x}($t0)
    beqz $t1, q_norm
    nop
    lbu $t8, 0($t1)
    lbu $t4, 0x0D($t0)
    lbu $t6, {TQ_SET - TS:#x}($t0)
    beqz $t6, q_noset
    nop
    b q_pos
    sb $zero, {TQ_SET - TS:#x}($t0)
q_noset:
    beqz $t3, q_pos
    nop
    lui $t7, {p_hi:#x}
    lbu $t7, {M.sx(p_lo)}($t7)
    andi $t6, $t7, 4
    bnez $t6, q_prev
    andi $t6, $t7, 8
    beqz $t6, q_pos
    nop
    b q_pos
    addiu $t4, $t4, 1
q_prev:
    bnez $t4, q_dec
    nop
    addu $t4, $t8, $zero
q_dec:
    b q_pos
    addiu $t4, $t4, -1
q_pos:
    sltu $t6, $t4, $t8
    bnez $t6, q_ok
    nop
    daddu $t4, $zero, $zero
q_ok:
    sb $t4, 0x0D($t0)
    sh $zero, {DEMO_ON - TS:#x}($t0)
    lui $t6, {M.hi_lo(PLAYBACK)[0]:#x}
    sb $zero, {M.sx(PLAYBACK & 0xFFFF)}($t6)
    sll $t6, $t4, 1
    addu $t6, $t6, $t1
    lhu $t6, 2($t6)
    addu $t6, $t6, $t1
    lhu $t7, 2($t6)
    lhu $t5, 4($t6)
    lhu $t3, 8($t6)
    lbu $t2, 1($t6)
    andi $t2, $t2, 3
{li('$t9', M.TRD + 8)}
    sb $t2, 0($t9)
    addiu $t8, $zero, 1
    sb $t8, 2($t9)
    addiu $t8, $zero, 2
    sb $t8, 3($t9)
    addu $t8, $t9, $t2
    sb $zero, 1($t8)
    sb $t2, 1($t9)
{li('$t9', QR_TAB)}
    addiu $t2, $zero, {len(M.QR_POS)}
q_row:
    sh $t7, 0($t9)
    sh $t5, 2($t9)
    addiu $t6, $zero, 2
    sh $t6, 4($t9)
    addiu $t2, $t2, -1
    bnez $t2, q_row
    addiu $t9, $t9, 8
{li('$t9', SET)}
{flags_code('$t3', '$t9', '$t6')}
    b q_clr
    nop
q_norm:
{li('$t9', QR_TAB)}
{norm}
q_clr:
    lw $t1, {TTP - TS:#x}($t0)
    lbu $t6, {MSG_FLAG - TS:#x}($t0)
    or $t1, $t1, $t6
    beqz $t1, q_tick
{li('$t9', GTICK)}
    lw $t6, 0($t9)
    subu $t7, $zero, $t6
    addiu $t7, $t7, {QR_PHASE}
    andi $t7, $t7, 0x7F
    addu $t6, $t6, $t7
    sw $t6, 0($t9)
q_tick:
    addiu $t1, $zero, {QR_GUARD_FRAMES}
    sb $t1, {QR_GUARD - TS:#x}($t0)
    sw $zero, 0($t0)
    sw $zero, 4($t0)
    sw $zero, 8($t0)
    sw $zero, {LASTDD - TS:#x}($t0)
    lbu $t1, {QR_COUNT - TS:#x}($t0)
    addiu $t1, $t1, 1
    j {M.TR_QR:#x}
    sb $t1, {QR_COUNT - TS:#x}($t0)
""", TE_QR)


def code_demo():
    """TE_DEMO replaces `jal CE_CODE` in FUN_001A28B0 (a0 = side; v0 = press-edge word, the vanilla COMMAND check follows on it).
    Trials (TTP != 0), side 0, not paused: a press of a button bound to COMMAND (KEY SETTING value 12) is taken out of the word (no
    vanilla playback of the practice COMMAND slot), then TE_QR restarts the current trial (QUICK RESET, same trial) and the
    playback entry of side 0 gets the trial's play demo (header +10, 0 = no demo: only the QUICK RESET).  Spec section 25."""
    return M.opt_asm(f"""
    addiu $sp, $sp, -0x20
    sd $ra, 0x18($sp)
    sd $a0, 0x10($sp)
    jal {M.CE_CODE:#x}
    nop
    ld $a0, 0x10($sp)
    bnez $a0, d_out
    andi $t5, $v0, 0xFFFF
    beqz $t5, d_out
    nop
{li('$t0', TS)}
    lw $t1, {TTP - TS:#x}($t0)
    beqz $t1, d_out
    nop
{li('$t2', PAUSE_FLAG)}
    lbu $t2, 0($t2)
    bnez $t2, d_out
    nop
{li('$t2', M.IN_CFG)}
{li('$t3', PAD_BITS)}
    daddu $t4, $zero, $zero
    addiu $t7, $zero, 8
d_loop:
    lbu $t6, 0($t2)
    addiu $t6, $t6, -{KEY_COMMAND}
    bnez $t6, d_next
    lhu $t6, 0($t3)
    or $t4, $t4, $t6
d_next:
    addiu $t2, $t2, 1
    addiu $t7, $t7, -1
    bnez $t7, d_loop
    addiu $t3, $t3, 2
    and $t6, $t4, $t5
    beqz $t6, d_out
    nop
    nor $t4, $t4, $zero
    and $v0, $v0, $t4
    sd $v0, 8($sp)
    jal {TE_QR:#x}
    daddu $a0, $zero, $zero
{li('$t0', TS)}
    lw $t1, {TTP - TS:#x}($t0)
    lbu $t4, 0x0D($t0)
    sll $t6, $t4, 1
    addu $t6, $t6, $t1
    lhu $t6, 2($t6)
    addu $t6, $t6, $t1
    lhu $t6, 10($t6)
    beqz $t6, d_ret
    addu $t6, $t6, $t1
{li('$t2', PLAYBACK)}
    sh $zero, 2($t2)
    sw $t6, 4($t2)
    addiu $t6, $zero, 3
    sb $t6, 0($t2)
    addiu $t6, $zero, 1
    sb $t6, {DEMO_ON - TS:#x}($t0)
d_ret:
    ld $v0, 8($sp)
d_out:
    ld $ra, 0x18($sp)
    jr $ra
    addiu $sp, $sp, 0x20
""", TE_DEMO)


def code_rl():
    """TE_RL replaces `jal RL_CODE` at RL_SITE (Mad Gear REPLAY label wrapper, which draws REPLAY from SPR03 glyphs only while
    the tracker 0x1CB0C73 is 7): with SPR03 loaded as set 9 (tracker 0x1CB0C79 == 9, the trials mode via TE_GFX) the vanilla rect
    would read V W X Y Z [ too, so jump into the wrapper's glyph path; else the wrapper as before.
    Only in the trials mode (TFLAG): in normal PRACTICE the set-9 tracker can be stale (pause font loaded as set 9 earlier, set 3
    loaded over it since), which drew glyphs from the wrong atlas ("2_0_9" instead of REPLAY on the dummy side, ATG 2026-12-01)."""
    t_hi, t_lo = M.hi_lo(FONT_TRACK[1])
    f_hi, f_lo = M.hi_lo(TFLAG)
    return M.opt_asm(f"""
    lui $t8, {f_hi:#x}
    lbu $t9, {M.sx(f_lo)}($t8)
    beqz $t9, rl_orig
    lui $t8, {t_hi:#x}
    lbu $t9, {M.sx(t_lo)}($t8)
    addiu $t7, $zero, 9
    beq $t9, $t7, rl_glyph
    nop
rl_orig:
    j {M.RL_CODE:#x}
    nop
rl_glyph:
    j {RL_BODY:#x}
    nop
""", TE_RL)


def code_stk():
    """TE_STK replaces the clamp `addiu $a1,$a1,0x150` of FUN_0018D010 (jumped to; the delay slot `lui $v1,0x9c` is harmless):
    cap = 0x150 + 112 * dead members as before, but in the trials mode (TFLAG) always 0x230 = 5 power stocks (ATG 2026-12-02:
    MAX+SKILL with 5 stocks; vanilla gives 4/5 only with 1/2 dead members). GAUGE stays LEADER MAX (every member's LDM)."""
    f_hi, f_lo = M.hi_lo(TFLAG)
    return M.opt_asm(f"""
    addiu $a1, $a1, 0x150
    lui $t8, {f_hi:#x}
    lbu $t9, {M.sx(f_lo)}($t8)
    beqz $t9, stk_ret
    nop
    addiu $a1, $zero, 0x230
stk_ret:
    j {STK_SITE[0] + 8:#x}
    nop
""", TE_STK)


def code_ldm():
    """TE_LDM replaces `lui $v1,0x9d` at 0x165678 by a jump: reads the GAUGE byte like the original, but in the trials mode (TFLAG)
    value 4 (MAX+SKILL) counts as 3 (LEADER MAX), so every member may LDM while the gauges are only filled at QUICK RESET and are
    consumed normally (ATG 2026-12-02: the power stock stayed at 5 after a super with LEADER MAX forcing every frame)."""
    f_hi, f_lo = M.hi_lo(TFLAG)
    return M.opt_asm(f"""
    lui $v1, 0x9d
    lbu $v1, -0x4dba($v1)
    lui $t8, {f_hi:#x}
    lbu $t9, {M.sx(f_lo)}($t8)
    beqz $t9, ldm_cmp
    addiu $t8, $zero, 4
    bne $v1, $t8, ldm_cmp
    nop
    addiu $v1, $zero, 3
ldm_cmp:
    addiu $a0, $zero, 3
 
    bne $v1, $a0, ldm_no
    nop
    j 0x1656d4
    nop
ldm_no:
    j 0x16568c
    nop
""", TE_LDM)


def code_dkeep():
    """TE_DKEEP: replaces the side 0 `sb zero` (stop COMMAND playback) of the builder's QRC hook UK_QRX.  When QUICK RESET has to
    swap the team order back, a second QRC runs a frame later and stopped the trial demo TE_DEMO had just started (first press of
    COMMAND did nothing).  Trials with DEMO_ON set: keep the playback; TE_QR clears DEMO_ON before every real reset.
    Only $t3 may be changed here ($t1 is tested after the hook, $t2 is the playback base)."""
    p_lo = M.hi_lo(PLAYBACK)[1]
    return M.opt_asm(f"""
    lui $t3, {M.hi_lo(TS + (TTP - TS))[0]:#x}
    lw $t3, {M.sx(M.hi_lo(TS + (TTP - TS))[1])}($t3)
    beqz $t3, k_stop
    nop
    lui $t3, {M.hi_lo(DEMO_ON)[0]:#x}
    lbu $t3, {M.sx(M.hi_lo(DEMO_ON)[1])}($t3)
    bnez $t3, k_back
    nop
k_stop:
    sb $zero, {M.sx(p_lo)}($t2)
k_back:
    j {DKEEP_SITE + 8:#x}
    nop
""", TE_DKEEP)


def code_qrs():
    """TE_QRS: the SELECT button's QUICK RESET (practice SELECT BUTTON = QUICK RESET, forced in the trials mode): QSEL = 1,
    then TE_QR (a0 / ra kept) -> next / previous trial."""
    return M.opt_asm(f"""
{li('$t0', TS)}
    addiu $t1, $zero, 1
    j {TE_QR:#x}
    sb $t1, {QSEL - TS:#x}($t0)
""", TE_QRS)


def pend_code():
    """TE_FRAME, first: a QUICK RESET requested by the pause menu / fight start (TQ_PEND) runs on the first unpaused frame,
    with the trial index kept (TQ_SET)."""
    f_hi, f_lo = M.hi_lo(PAUSE_FLAG)
    return f"""
{li('$t0', TS)}
    lbu $t1, {TQ_PEND - TS:#x}($t0)
    beqz $t1, tp_out
    nop
    lui $t2, {f_hi:#x}
    lbu $t2, {M.sx(f_lo)}($t2)
    bnez $t2, tp_out
    nop
    sb $zero, {TQ_PEND - TS:#x}($t0)
    addiu $t1, $zero, 1
    sb $t1, {TQ_SET - TS:#x}($t0)
    jal {TE_QR:#x}
    daddu $a0, $zero, $zero
tp_out:
"""


def demo_end_code():
    """TE_FRAME: a play demo that has ended (playback no longer type 3) with the combo over (last counter 0) clears DEMO_ON.
    Before, only TE_QR cleared it: watching the demo and then playing without a QUICK RESET turned every step blue but gave
    no CLEAR (ATG, ISO 59, Oswald 23).  If the demo reached every step (DEMO_OK) the try state is reset like at round start
    (TE_GA): a demo ending in a stun keeps d = all steps (the dizzy counter drop is no fail), so the check gave a CLEAR right after
    DEMO_ON went off (ATG, ISO 61, Oswald 16)."""
    return f"""
{li('$t0', TS)}
    lbu $t1, {DEMO_ON - TS:#x}($t0)
    beqz $t1, de_out
    lui $t2, {M.hi_lo(PLAYBACK)[0]:#x}
    lbu $t2, {M.sx(PLAYBACK & 0xFFFF)}($t2)
    addiu $t3, $zero, 3
    beq $t2, $t3, de_out
    lbu $t1, 2($t0)
    bnez $t1, de_out
    lbu $t1, {DEMO_OK - TS:#x}($t0)
    beqz $t1, de_out
    sb $zero, {DEMO_ON - TS:#x}($t0)
    sw $zero, 0($t0)
    sw $zero, 4($t0)
    sw $zero, 8($t0)
    sw $zero, {LASTDD - TS:#x}($t0)
de_out:
"""


def lock_tick_code():
    """TE_FRAME (spec 24.6): no CLEAR (TS+3 == 0) -> LK_T / CL_SHOWN / CL_WAIT = 0.  Internal CLEAR, not shown yet: CL_WAIT + 1;
    once the combo counter of side 0 is 0 (combo over) or CL_WAIT reaches CL_MAXWAIT -> CL_SHOWN = 1 and the sound CL_SE.
    Shown: LK_T + 1 (saturates)."""
    return f"""
{li('$t0', TS)}
    lbu $t1, 3($t0)
    bnez $t1, tl_clr
    nop
    sb $zero, {LK_T - TS:#x}($t0)
    sb $zero, {CL_SHOWN - TS:#x}($t0)
    b tl_out
    sb $zero, {CL_WAIT - TS:#x}($t0)
tl_clr:
    addiu $t1, $zero, {UK_SUP_FRAMES}              # no dummy ukemi while a CLEAR is up: a tech pressed on the frame of the
    lui $t2, {M.hi_lo(UK.UK_QRSUP)[0]:#x}                    # next-trial reset came out as a roll (ATG 2026-12-03, Vanessa 7)
    sb $t1, {M.sx(M.hi_lo(UK.UK_QRSUP)[1])}($t2)
    lbu $t1, {CL_SHOWN - TS:#x}($t0)
    bnez $t1, tl_inc
    nop
    lbu $t2, {CL_WAIT - TS:#x}($t0)
    addiu $t2, $t2, 1
    sb $t2, {CL_WAIT - TS:#x}($t0)
    sltiu $t2, $t2, {CL_MAXWAIT}
    beqz $t2, tl_show
    lui $t3, {M.hi_lo(COMBO0)[0]:#x}
    lbu $t3, {M.sx(M.hi_lo(COMBO0)[1])}($t3)
    bnez $t3, tl_out
    nop
tl_show:
    addiu $t1, $zero, 1
    sb $t1, {CL_SHOWN - TS:#x}($t0)
    lw $t1, {TTP - TS:#x}($t0)
    beqz $t1, tl_out
    nop
{li('$t1', CL_SE)}
    lw $a0, 0($t1)
    beqz $a0, tl_out
    nop
    jal {SE_PLAY:#x}
    daddu $a1, $zero, $zero
    b tl_out
    nop
tl_inc:
    lbu $t2, {LK_T - TS:#x}($t0)
    sltiu $t1, $t2, 255
    addu $t2, $t2, $t1
    sb $t2, {LK_T - TS:#x}($t0)
tl_out:
"""


def code_lock():
    """TE_LOCK (spec 24.2), at the end of every pad poll, before `j 0x1A2F50` (a0 kept).  Trials mode only, not while paused.
    After a CLEAR (TS+3 == 1) the game sees only Start of side 0; after LK_GRACE frames Triangle (press edge) = repeat the trial,
    Circle = next trial (wraps): TQ_PEND (TE_FRAME runs the QUICK RESET with the index kept, which ends the CLEAR).  Buttons that
    are still held when the CLEAR ends stay hidden until released (LK_MASK)."""
    f_hi, f_lo = M.hi_lo(PAUSE_FLAG)
    s_hi, s_lo = M.hi_lo(SCENE)
    return M.opt_asm(f"""
{li('$t0', TS)}
    lw $t1, {TTP - TS:#x}($t0)
    beqz $t1, lk_out
    nop
    lui $t2, {f_hi:#x}
    lbu $t2, {M.sx(f_lo)}($t2)
    bnez $t2, lk_out
    lui $t2, {s_hi:#x}
    lhu $t2, {M.sx(s_lo)}($t2)
    addiu $t3, $zero, 0x303
    bne $t2, $t3, lk_out
    nop
{li('$t3', PAD_RAW)}
    lhu $t4, 0($t3)
    lhu $t5, 2($t3)
    lhu $t2, {LK_PREV - TS:#x}($t0)
    sh $t4, {LK_PREV - TS:#x}($t0)
    nor $t2, $t2, $zero
    and $t2, $t2, $t4
    lhu $t6, {LK_MASK - TS:#x}($t0)
    lbu $t8, 3($t0)
    addiu $t7, $zero, 1
    bne $t8, $t7, lk_apply
    and $t6, $t6, $t4
    lbu $t7, {LK_T - TS:#x}($t0)
    sltiu $t7, $t7, {LK_GRACE}
    bnez $t7, lk_all
    andi $t7, $t2, {BTN_TRI:#x}
    bnez $t7, lk_pend
    andi $t7, $t2, {BTN_CIR:#x}
    beqz $t7, lk_all
    nop
    lbu $t8, 0($t1)
    lbu $t9, 0x0D($t0)
    addiu $t9, $t9, 1
    sltu $t7, $t9, $t8
    bnez $t7, lk_idx
    nop
    daddu $t9, $zero, $zero
lk_idx:
    sb $t9, 0x0D($t0)
lk_pend:
    lbu $t7, {TQ_PEND - TS:#x}($t0)
    bnez $t7, lk_all
    addiu $t7, $zero, 1
    sb $t7, {TQ_PEND - TS:#x}($t0)
lk_all:
    ori $t6, $zero, {0xFFFF ^ BTN_START:#x}
lk_apply:
    sh $t6, {LK_MASK - TS:#x}($t0)
    nor $t7, $t6, $zero
    and $t4, $t4, $t7
    and $t5, $t5, $t7
    sh $t4, 0($t3)
    sh $t5, 2($t3)
    lhu $t4, 6($t3)
    and $t4, $t4, $t7
    sh $t4, 6($t3)
lk_out:
    j 0x1A2F50
    nop
""", TE_LOCK)


def icon_draw(i, name):
    """one hint icon (spec 30.4): menu sprite queue FUN_00302EA0, SPR03 page 1 (resident in the trials fight, TE_GFX)."""
    u, v = trials_gfx.ICON_UV[name]
    return f"""
    lui $t9, {M.hi_lo(SPRQ_N)[0]:#x}
    lw $t8, {M.sx(M.hi_lo(SPRQ_N)[1])}($t9)
    sltiu $t8, $t8, {SPRQ_LIMIT:#x}
    beqz $t8, ti_out
    nop
    addiu $a0, $zero, {HINT_X + HINT_ICON_DX}
    addiu $a1, $zero, {HINT_Y + i * LINE_DY + HINT_ICON_DY}
    addiu $a2, $zero, -0x57cd
    addiu $a3, $zero, {trials_gfx.ICON_PX}
    addiu $t0, $zero, {trials_gfx.ICON_PX}
    addiu $t1, $zero, {u}
    addiu $t2, $zero, {v}
    addiu $t3, $zero, {trials_gfx.ICON_PX}
    addiu $t6, $zero, {trials_gfx.ICON_PX}
    sd $t6, 0($sp)
    addiu $t6, $zero, 0xFF
    sd $t6, 8($sp)
    sd $zero, 0x10($sp)
    addiu $t6, $zero, {trials_gfx.ICON_PAGE}
    jal 0x302ea0
    sd $t6, 0x18($sp)"""


def code_icon():
    """TE_ICON (spec 30.4, from TE_BAN while the CLEAR is shown): after LK_GRACE (with the hint text) the Triangle / Circle icons."""
    return M.opt_asm(f"""
    addiu $sp, $sp, -0x40
    sd $ra, 0x38($sp)
{li('$t0', TS)}
    lbu $t6, {LK_T - TS:#x}($t0)
    sltiu $t6, $t6, {LK_GRACE}
    bnez $t6, ti_out
    nop
{icon_draw(0, 'triangle')}
{icon_draw(1, 'circle')}
ti_out:
    ld $ra, 0x38($sp)
    jr $ra
    addiu $sp, $sp, 0x40
""", TE_ICON)


def code_ban():
    """TE_BAN (spec 24.7), called by the draw: once the CLEAR is shown, the CLEAR!! of SPR03 page 0 (texture slot 0, resident in practice)
    through the rotated sprite enqueue FUN_00302F50 (like the challenge result task FUN_00353890): CL_BAN size / centre / alpha,
    zoom from twice the size to the final size over BAN_ZOOM frames (LK_T)."""
    return M.opt_asm(f"""
    addiu $sp, $sp, -0x40
    sd $ra, 0x38($sp)
{li('$t0', TS)}
    lbu $t6, {CL_SHOWN - TS:#x}($t0)
    beqz $t6, tb_out
    lbu $t6, {LK_T - TS:#x}($t0)
    sltiu $t7, $t6, {BAN_ZOOM}
    bnez $t7, tb_bz
    addiu $t5, $zero, {BAN_ZOOM}
    addiu $t6, $zero, {BAN_ZOOM}
tb_bz:
    subu $t5, $t5, $t6
    addiu $t5, $t5, {BAN_ZOOM}
{li('$t9', CL_BAN)}
    lhu $t6, 0($t9)
    mult $t6, $t5
    mflo $t6
    addiu $t7, $zero, {BAN_ZOOM}
    div $zero, $t6, $t7
    mflo $a3
    lhu $t6, 2($t9)
    mult $t6, $t5
    mflo $t6
    div $zero, $t6, $t7
    mflo $t0
    lhu $a0, 4($t9)
    srl $t6, $a3, 1
    subu $a0, $a0, $t6
    lhu $a1, 6($t9)
    srl $t6, $t0, 1
    subu $a1, $a1, $t6
    addiu $t6, $zero, 0x200
    sd $t6, 0($sp)
    lhu $t6, 8($t9)
    sd $t6, 8($sp)
    lui $t6, {M.hi_lo(ALLNEW)[0]:#x}
    lbu $t6, {M.sx(M.hi_lo(ALLNEW)[1])}($t6)
    beqz $t6, tb_nt
    sd $zero, 0x10($sp)
{li('$t6', TINT_MAGIC << 24 | BAN_GOLD[0] << 16 | BAN_GOLD[1] << 8 | BAN_GOLD[2])}
    sd $t6, 0x10($sp)
tb_nt:
    sd $zero, 0x18($sp)
    addiu $t6, $zero, 90
    sd $t6, 0x20($sp)
    addiu $a2, $zero, -0x57cd
    daddu $t1, $zero, $zero
    daddu $t2, $zero, $zero
    jal 0x302f50
    addiu $t3, $zero, 0x80
    jal {TE_ICON:#x}
    nop
tb_out:
    ld $ra, 0x38($sp)
    jr $ra
    addiu $sp, $sp, 0x40
""", TE_BAN)


def code_gfx():
    """TE_GFX (tail call from TM_START): both 'loaded' trackers of the 0x1CCF500 buffer (FONT_TRACK) = 0xFF, then FUN_00301AE0(0, 9)
    loads MENU/SPR03.GRC (page 0 = CLEAR!! / FAILED!!).  Normal practice gets it from the practice menu's GAME START (set 7); the trials
    mode skips that menu, so the main menu atlas SPR01 (set 3) was still there until the first pause."""
    return M.opt_asm(f"""
{li('$t0', TS)}
    addiu $t1, $zero, 1
    sb $t1, {AN_ST - TS:#x}($t0)
    sb $zero, {AN_PLAY - TS:#x}($t0)
    lui $t0, {M.hi_lo(FONT_TRACK[0])[0]:#x}
    addiu $t1, $zero, 0xFF
    sb $t1, {M.sx(M.hi_lo(FONT_TRACK[0])[1])}($t0)
    sb $t1, {M.sx(M.hi_lo(FONT_TRACK[1])[1])}($t0)
    daddu $a0, $zero, $zero
    j 0x301ae0
    addiu $a1, $zero, 9
""", TE_GFX)


def code_ga():
    return M.opt_asm(f"""
{li('$t0', TS)}
    sw $zero, 0($t0)
    sw $zero, 4($t0)
    sw $zero, {LASTDD - TS:#x}($t0)
    j {M.TR_GA:#x}
    sw $zero, 8($t0)
""", TE_GA)


def code_cmd():
    """Tail stub in front of FUN_00171810(pad side, mode): the game calls it to consume the input buffer when an input command
    matched, both for normals (command matcher FUN_001684E0) and specials (FUN_00165AF0). The stub counts it per side
    (CMD_LOG + side * 4 + 2) and stores the mode (+3), then jumps to the original (ra kept). The PINE recorder uses it to tell
    actions started by input from automatic follow-up actions (Oswald 214C: 205 -> 209)."""
    return M.opt_asm(f"""
    andi $t0, $a0, 1
    sll $t0, $t0, 2
{li('$t1', CMD_LOG)}
    addu $t1, $t1, $t0
    lbu $t2, 2($t1)
    addiu $t2, $t2, 1
    sb $t2, 2($t1)
    j {CMD_CONSUME:#x}
    sb $a1, 3($t1)
""", TE_CMD)


def cid_of(name):
    low = {k.lower(): v for k, v in NAME2CID.items()}
    n = name.strip().lower()
    if n not in low:
        raise ValueError(f"unknown character name {name!r} (add it to NAME2CID)")
    return low[n]


def team_of(char):
    """(member char ids in file order, leader index) from the first line of trials/<char>.txt"""
    import trials_parse as P
    d = P.parse(open(os.path.join(TXT_DIR or os.path.join(REPO, 'trials'), f'{char}.txt'), encoding='utf-8').read())
    return tuple(cid_of(n) for n in d['team']), d['leader'] or 0


def tdir_table(chars):
    """chars: {file char name: trials}.  TDIR + the per-character trial tables (each one as before, offsets from its own start)."""
    t = bytearray(TDIR_SIZE)
    for name, trials in chars.items():
        cid = cid_of(name)
        team, lead = team_of(name)
        assert cid in team, f"{name}: the file's team {team} does not contain the character itself"
        t += b'\0' * (-len(t) % 4)
        struct.pack_into('<IBBBB', t, 8 * cid, len(t), *team, lead)
        t += trial_table(trials)
    struct.pack_into('<BBBB', t, DUMMY_OFF, *(cid_of(n) for n in DUMMY_TEAM), 0)
    t[FIRST_OFF] = min(cid_of(n) for n in chars)
    assert len(t) <= TT_END - TT, len(t)
    return bytes(t)


def code_mode():
    """In front of the main menu dispatcher (a0 / a1 kept): trials mode = the NETWORK row (row 3, column 1 of the mode table
    0x404658, cursor words 0x1DDE800 row / 0x1DDE7F8 column), netcut points its mode byte to PRACTICE.
    Trials are 1P only: a0 / byte 0x9E9720 = the side that confirmed, forced to 0 (a 2P pick made 2P the player, ATG)."""
    return M.opt_asm(f"""
{li('$t0', TS)}
    sw $zero, {TTP - TS:#x}($t0)
    lui $t1, 0x1de
    lw $t2, -0x1800($t1)
    lw $t3, -0x1808($t1)
    xori $t2, $t2, 3
    xori $t3, $t3, 1
    or $t2, $t2, $t3
    sltiu $t2, $t2, 1
{li('$t3', M.TRD)}
    sb $t2, 5($t3)
    beqz $t2, m_go
    nop
    daddu $a0, $zero, $zero
    lui $t1, 0x9f
    sb $zero, -0x68e0($t1)
m_go:
    j {DISPATCH:#x}
    sb $t2, {TFLAG - TS:#x}($t0)
""", TM_MODE)


def member_color(cid_reg):
    """v0 = color for char id in {cid_reg} (an s register) like the game's automatic teams: FUN_0013b010(cid, FUN_0013b150(0x100))"""
    return f"""
    jal {COLOR_BTN:#x}
    addiu $a0, $zero, 0x100
    daddu $a0, {cid_reg}, $zero
    jal {COLOR_RESOLVE:#x}
    daddu $a1, $v0, $zero"""


def code_csi():
    """Character select init (replaces `lui v0,0x41 ; sb zero,0x5bf8(v0)` at the end of state 0, via jal).  Trials mode: side 0
    picks ONE character (team+5 = 1), side 1 gets the dummy team and is marked finished (team+0x50 |= 9, the game's own
    'team fixed' path copies it)."""
    return M.opt_asm(f"""
    addiu $sp, $sp, -0x30
    sd $ra, 0x28($sp)
    sd $s0, 0x20($sp)
    sd $s1, 0x18($sp)
    sd $s2, 0x10($sp)
    sd $s3, 0x08($sp)
    lui $v0, 0x41
    sb $zero, 0x5bf8($v0)
{li('$t0', TS)}
    lbu $t1, {TFLAG - TS:#x}($t0)
    beqz $t1, c_out
    nop
{li('$s0', M.TEAM0)}
    addiu $t1, $zero, 1
    sb $t1, 5($s0)
    addiu $s0, $s0, {M.STRIDE:#x}
{li('$s1', TT + DUMMY_OFF)}
    daddu $s2, $zero, $zero
c_loop:
    addu $t2, $s1, $s2
    lbu $s3, 0($t2)
    sll $t3, $s2, 5
    addu $t3, $t3, $s0
    sb $s3, 0x150($t3)
    sb $zero, 0x14c($t3)
{member_color('$s3')}
    sll $t3, $s2, 5
    addu $t3, $t3, $s0
    sb $v0, 0x151($t3)
    sb $v0, 0x152($t3)
    addiu $s2, $s2, 1
    sltiu $t2, $s2, 3
    bnez $t2, c_loop
    nop
    addiu $t1, $zero, 3
    sb $t1, 5($s0)
    lbu $t1, 0x50($s0)
    ori $t1, $t1, 9
    sb $t1, 0x50($s0)
c_out:
    ld $ra, 0x28($sp)
    ld $s0, 0x20($sp)
    ld $s1, 0x18($sp)
    ld $s2, 0x10($sp)
    ld $s3, 0x08($sp)
    jr $ra
    addiu $sp, $sp, 0x30
""", TM_CSI)


def code_skip():
    """Replaces `jal FUN_001347f0` (true = skip the order select, FUN_00134970 sets order 0,1,2 and goes to the match).
    Trials mode: always true; the picked char (side 0 member 0) selects its TDIR entry: team members from the file (the picked
    char keeps the player's color), TTP = its trial table, engine state cleared.  A char without trials keeps the one pick
    (FUN_00134970 copies it to all three members because team+5 is still 1), TTP stays 0."""
    return M.opt_asm(f"""
{li('$t0', TS)}
    lbu $t1, {TFLAG - TS:#x}($t0)
    bnez $t1, s_go
    nop
    j {SKIP_FN:#x}
    nop
s_go:
    addiu $sp, $sp, -0x30
    sd $ra, 0x28($sp)
    sd $s0, 0x20($sp)
    sd $s1, 0x18($sp)
    sd $s2, 0x10($sp)
    sd $s3, 0x08($sp)
    sd $s4, 0x00($sp)
    sw $zero, {TTP - TS:#x}($t0)
    sb $zero, {TLEAD - TS:#x}($t0)
{li('$s0', M.TEAM0)}
    lbu $s4, 0x150($s0)
    sltiu $t2, $s4, {TDIR_N}
    beqz $t2, s_done
    nop
    sll $t2, $s4, 3
{li('$s1', TT)}
    addu $s1, $s1, $t2
    lw $t3, 0($s1)
    beqz $t3, s_done
    nop
{li('$t4', TT)}
    addu $t4, $t4, $t3
    sw $t4, {TTP - TS:#x}($t0)
    jal {CLR_SYNC:#x}
    daddu $a0, $s4, $zero
{li('$t0', TS)}
    lbu $t3, 7($s1)
    sb $t3, {TLEAD - TS:#x}($t0)
{li('$t5', WSTATE)}
    sh $zero, 0($t5)
    sw $zero, 0($t0)
    sw $zero, 4($t0)
    sw $zero, 8($t0)
    sb $zero, 0x0D($t0)
    sw $zero, 0x18($t0)
    lbu $t5, 0x151($s0)
    sb $t5, {TLEAD + 1 - TS:#x}($t0)
    daddu $s2, $zero, $zero
s_loop:
    addu $t2, $s1, $s2
    lbu $s3, 4($t2)
    sll $t3, $s2, 5
    addu $t3, $t3, $s0
    sb $s3, 0x150($t3)
    bne $s3, $s4, s_col
    sb $zero, 0x14c($t3)
{li('$t0', TS)}
    b s_put
    lbu $v0, {TLEAD + 1 - TS:#x}($t0)
s_col:
{member_color('$s3')}
s_put:
    sll $t3, $s2, 5
    addu $t3, $t3, $s0
    sb $v0, 0x151($t3)
    sb $v0, 0x152($t3)
    addiu $s2, $s2, 1
    sltiu $t2, $s2, 3
    bnez $t2, s_loop
    nop
    addiu $t1, $zero, 3
    sb $t1, 5($s0)
s_done:
    ld $ra, 0x28($sp)
    ld $s0, 0x20($sp)
    ld $s1, 0x18($sp)
    ld $s2, 0x10($sp)
    ld $s3, 0x08($sp)
    ld $s4, 0x00($sp)
    addiu $sp, $sp, 0x30
    jr $ra
    addiu $v0, $zero, 1
""", TM_SKIP)


def code_post():
    """Wraps FUN_00134970 (it sets leader 0 for human teams): trials mode -> team+1 = the file's leader index (side 0) and
    the dummy team's leader (side 1).  Also TM_FORCE here: the fight intro (READY? GO!) runs before TM_START, and with the
    player's DISPLAY setting the DMG / STUN lines were visible until GO (ATG, trials-ui-test1)."""
    return M.opt_asm(f"""
    addiu $sp, $sp, -0x10
    sd $ra, 0x08($sp)
    jal {POST_FN:#x}
    nop
{li('$t0', TS)}
    lbu $t1, {TFLAG - TS:#x}($t0)
    beqz $t1, p_out
    nop
{li('$t2', M.TEAM0)}
    lbu $t1, {TLEAD - TS:#x}($t0)
    sb $t1, 1($t2)
{li('$t3', TT + DUMMY_OFF)}
    lbu $t1, 3($t3)
    sb $t1, {M.STRIDE + 1:#x}($t2)
    jal {TM_FORCE:#x}
    nop
p_out:
    ld $ra, 0x08($sp)
    jr $ra
    addiu $sp, $sp, 0x10
""", TM_POST)


def allowed(reg, tmp, no_label):
    """branch to no_label unless char id {reg} has trials (TDIR offset != 0).  Uses {tmp} and t9."""
    return f"""
    sltiu {tmp}, {reg}, {TDIR_N}
    beqz {tmp}, {no_label}
    sll {tmp}, {reg}, 3
    lui $t9, {M.hi_lo(TT)[0]:#x}
    addu {tmp}, {tmp}, $t9
    lw {tmp}, {M.sx(M.hi_lo(TT)[1])}({tmp})
    beqz {tmp}, {no_label}
    nop"""


def code_cur0():
    """Replaces `lhu a0,4(s0) ; sb a0,0xd(s0)` (side 0 cursor start = Ash) via jal + nop: trials -> the first char with trials.
    v1 must survive (the caller compares the game mode with it right after)."""
    return M.opt_asm(f"""
    lhu $a0, 4($s0)
{li('$t0', TS)}
    lbu $t1, {TFLAG - TS:#x}($t0)
    beqz $t1, k_out
    nop
{li('$t1', TT + FIRST_OFF)}
    lbu $a0, 0($t1)
    sh $a0, 4($s0)
k_out:
    jr $ra
    sb $a0, 0xd($s0)
""", TM_CUR0)


def code_move():
    """Wraps FUN_00132290(side, char, dir 0..3).  Trials mode, side 0: step with the game's own grid move (it already skips
    locked chars) until a char with trials comes up (at most 48 steps, stops when it is back at the start); if the grid
    direction has none: left / right step through the char ids (cyclic), up / down stay."""
    return M.opt_asm(f"""
{li('$t0', TS)}
    lbu $t1, {TFLAG - TS:#x}($t0)
    beqz $t1, v_orig
    nop
    beqz $a0, v_go
    nop
v_orig:
    j {MOVE_FN:#x}
    nop
v_go:
    addiu $sp, $sp, -0x30
    sd $ra, 0x28($sp)
    sd $s0, 0x20($sp)
    sd $s1, 0x18($sp)
    sd $s2, 0x10($sp)
    sd $s3, 0x08($sp)
    andi $s1, $a1, 0xffff
    daddu $s0, $s1, $zero
    daddu $s2, $a2, $zero
    addiu $s3, $zero, 48
v_grid:
    daddu $a0, $zero, $zero
    daddu $a1, $s0, $zero
    jal {MOVE_FN:#x}
    daddu $a2, $s2, $zero
    andi $s0, $v0, 0xffff
    beq $s0, $s1, v_ids
    addiu $s3, $s3, -1
{allowed('$s0', '$t2', 'v_nok')}
    b v_ret
    daddu $v0, $s0, $zero
v_nok:
    bnez $s3, v_grid
    nop
v_ids:
    addiu $t3, $zero, 1
    addiu $t4, $zero, 3
    beq $s2, $t4, v_step
    addiu $t4, $zero, 2
    bne $s2, $t4, v_stay
    nop
    addiu $t3, $zero, -1
v_step:
    daddu $s0, $s1, $zero
    addiu $s3, $zero, {TDIR_N}
v_loop:
    addu $s0, $s0, $t3
    andi $s0, $s0, {TDIR_N - 1}
{allowed('$s0', '$t2', 'v_lnok')}
    b v_ret
    daddu $v0, $s0, $zero
v_lnok:
    addiu $s3, $s3, -1
    bnez $s3, v_loop
    nop
v_stay:
    daddu $v0, $s1, $zero
v_ret:
    ld $ra, 0x28($sp)
    ld $s0, 0x20($sp)
    ld $s1, 0x18($sp)
    ld $s2, 0x10($sp)
    ld $s3, 0x08($sp)
    jr $ra
    addiu $sp, $sp, 0x30
""", TM_MOVE)


def code_hide():
    """jal from FUN_00327F10's visible test, delay slot `lbu v1,0(v1)` (the slot's visible byte): returns v1 = 1 to draw, 0 to hide.
    Trials mode in the char select: a sprite whose center is the roster slot (+20) of a char without trials is hidden."""
    r_hi, r_lo = M.hi_lo(ROSTER)
    s_hi, s_lo = M.hi_lo(SCENE)
    return M.opt_asm(f"""
    andi $v1, $v1, 1
    beqz $v1, h_out
    nop
{li('$t0', TS)}
    lbu $t1, {TFLAG - TS:#x}($t0)
    beqz $t1, h_out
    nop
    lui $t1, {s_hi:#x}
    lhu $t1, {M.sx(s_lo)}($t1)
    addiu $t2, $zero, 0x301
    bne $t1, $t2, h_out
    nop
    lh $t3, 0xC($s3)
    lh $t4, 0xE($s3)
    addiu $t3, $t3, -{SPRITE_OFF}
    addiu $t4, $t4, -{SPRITE_OFF}
    daddu $t5, $zero, $zero
    lui $t6, {r_hi:#x}
    addiu $t6, $t6, {M.sx(r_lo)}
h_loop:
    lh $t7, 2($t6)
    bne $t7, $t3, h_next
    lh $t7, 4($t6)
    bne $t7, $t4, h_next
    sll $t8, $t5, 3
    lui $t9, {M.hi_lo(TT)[0]:#x}
    addu $t8, $t8, $t9
    lw $t8, {M.sx(M.hi_lo(TT)[1])}($t8)
    beqz $t8, h_hide
    nop
    j {TM_GOLD:#x}
    nop
h_hide:
    b h_out
    daddu $v1, $zero, $zero
h_next:
    addiu $t5, $t5, 1
    sltiu $t7, $t5, {ROSTER_VIS}
    bnez $t7, h_loop
    addiu $t6, $t6, 10
h_out:
    jr $ra
    nop
""", TM_HIDE)


def code_clr_all():
    """CLR_ALL (leaf, a0 = char id < 0x30; uses t0-t8, keeps a0): v0 = 1 when the char has trials and every one of them has its
    saved bit (no valid CLR_MAGIC = nothing cleared), else 0."""
    m_at = CLR_MAGIC_ENT * NET_ENT + 1
    chk = "\n".join(f"    lbu $t2, {m_at + k:#x}($t0)\n    addiu $t3, $zero, {b}\n    bne $t2, $t3, ca_no\n    nop"
                    for k, b in enumerate(CLR_MAGIC))
    return M.opt_asm(f"""
    sltiu $t0, $a0, 0x30
    beqz $t0, ca_no
    sll $t8, $a0, 3
{li('$t1', TT)}
    addu $t8, $t8, $t1
    lw $t8, 0($t8)
    beqz $t8, ca_no
    nop
{li('$t0', NET_BLK)}
{chk}
    sll $t3, $a0, 6
    sll $t4, $a0, 4
    addu $t3, $t3, $t4
    sll $t4, $a0, 2
    addu $t3, $t3, $t4
    sll $t4, $a0, 1
    addu $t3, $t3, $t4
    srl $t2, $t3, 8
    sll $t3, $t2, 1
    addu $t3, $t3, $t2
    subu $t3, $a0, $t3
    sll $t4, $t2, 5
    sll $t5, $t2, 1
    addu $t4, $t4, $t5
    addu $t4, $t4, $t0
    addiu $t4, $t4, 1
    sll $t3, $t3, 3
    addu $t4, $t4, $t3
    addu $t1, $t1, $t8
    lbu $t5, 0($t1)
    beqz $t5, ca_no
    daddu $t6, $zero, $zero
ca_lp:
    sll $t7, $t6, 1
    addu $t7, $t7, $t1
    lhu $t7, 2($t7)
    addu $t7, $t7, $t1
    lbu $t8, 1($t7)
    srl $t8, $t8, {ID_SHIFT}
    srl $t2, $t8, 3
    addu $t2, $t2, $t4
    lbu $t2, 0($t2)
    andi $t8, $t8, 7
    srlv $t2, $t2, $t8
    andi $t2, $t2, 1
    beqz $t2, ca_no
    addiu $t6, $t6, 1
    bne $t6, $t5, ca_lp
    nop
    jr $ra
    addiu $v0, $zero, 1
ca_no:
    jr $ra
    daddu $v0, $zero, $zero
""", CLR_ALL)


def code_gold():
    """TM_GOLD (entered by `j` from TM_HIDE, t5 = char id, s3 = sprite data; returns v1 = 1 to TM_HIDE's caller): a black disc
    sprite (frame 5-7) of a char with all trials cleared (CLR_ALL) -> GOLD_TAB + COL_GOLD; otherwise a disc still on GOLD_TAB goes
    back to FRAME_TAB + white."""
    return M.opt_asm(f"""
    lhu $t0, 0($s3)
    addiu $t0, $t0, -5
    sltiu $t0, $t0, 3
    beqz $t0, g_out
    nop
    addiu $sp, $sp, -0x20
    sd $ra, 0($sp)
    sd $a0, 8($sp)
    sd $v0, 0x10($sp)
    jal {CLR_ALL:#x}
    daddu $a0, $t5, $zero
    beqz $v0, g_no
    nop
{li('$t0', GOLD_TAB)}
    sw $t0, 0xC8($s3)
{li('$t0', COL_GOLD)}
    b g_end
    sw $t0, 0x138($s3)
g_no:
    lw $t0, 0xC8($s3)
{li('$t1', GOLD_TAB)}
    bne $t0, $t1, g_end
    nop
{li('$t0', FRAME_TAB)}
    sw $t0, 0xC8($s3)
    addiu $t0, $zero, -1
    sw $t0, 0x138($s3)
g_end:
    ld $ra, 0($sp)
    ld $a0, 8($sp)
    ld $v0, 0x10($sp)
    addiu $sp, $sp, 0x20
g_out:
    jr $ra
    addiu $v1, $zero, 1
""", TM_GOLD)


def code_rnd():
    """TM_RND (jal at RND_SITE, delay slot `andi v0,s1,0x2000` = Start held): trials mode -> v0 = 0.  The char select task
    (FUN_001325D0) only toggles its mode byte (+0xC: 1 = random select, Start+Up; 2 = team random, Start+Down) while Start is held,
    so in the trials char select both stay off (ATG, 2026-12-03).  Normal practice untouched."""
    return M.opt_asm(f"""
{li('$t9', TFLAG)}
    lbu $t9, 0($t9)
    bnezl $t9, rn_out
    daddu $v0, $zero, $zero
rn_out:
    jr $ra
    nop
""", TM_RND)


def code_ana():
    """TE_ANA (spec 30.2), from TE_FRAME: the ALL_SE sequence.  "You are great" is in ANA_DEMO, the fight loads ANA_GAME (READY - GO),
    both share the bank buffer 0x886CC0 (no room for the clip there or on the disc).  The trials fight has no match intro any more
    (TM_NOINTRO, spec 30.3), so nothing needs ANA_GAME there: TE_GFX sets AN_ST 1 at the trials fight start, AN_ST 1 =
    FUN_0014BD50(ANA_DEMO) polled until loaded (async, like the char select), 2 = loaded.  ISO 64-67 loaded it only after the
    last-open-trial CLEAR; the CLEAR jingle then played twice (ATG, ISO 67), so no disc load runs at CLEAR time any more.
    AN_ST 2 + AN_PLAY + CLEAR shown -> SE_PLAY(ALL_SE), AN_PLAY 0.  The next normal fight's init FUN_003211F0 loads ANA_GAME again.
    ANA_LEAF (from te_clr, a0 = CLR_SET v0 = the trial was not cleared before): ALLNEW = a0 and every trial header of the char has
    CLR_BIT; AN_PLAY = ALLNEW.  ALL_SE waits AN_DELAY frames after the shown CLEAR (LK_T < LK_GRACE, so before any next trial)."""
    head = M.opt_asm(f"""
    addiu $sp, $sp, -0x10
    sd $ra, 0($sp)
{li('$t0', TS)}
    lbu $t1, {HUDFF - TS:#x}($t0)
    beqz $t1, an_ff
    addiu $t1, $t1, -1
    sb $t1, {HUDFF - TS:#x}($t0)
an_ff:
    lbu $t1, {AN_ST - TS:#x}($t0)
    beqz $t1, an_out
    addiu $t2, $zero, 1
    bne $t1, $t2, an_s2
    nop
    jal {ANA_LOAD:#x}
    addiu $a0, $zero, {ANA_DEMO}
    beqz $v0, an_out
    nop
{li('$t0', TS)}
    addiu $t1, $zero, 2
    b an_out
    sb $t1, {AN_ST - TS:#x}($t0)
an_s2:
    lbu $t3, {CL_SHOWN - TS:#x}($t0)
    beqz $t3, an_out
    lbu $t3, {AN_PLAY - TS:#x}($t0)
    beqz $t3, an_out
    lbu $t3, {LK_T - TS:#x}($t0)
    sltiu $t3, $t3, {AN_DELAY}
    bnez $t3, an_out
    nop
    sb $zero, {AN_PLAY - TS:#x}($t0)
    addiu $a0, $zero, {ALL_SE}
    jal {SE_PLAY:#x}
    daddu $a1, $zero, $zero
an_out:
    ld $ra, 0($sp)
    jr $ra
    addiu $sp, $sp, 0x10
""", TE_ANA)
    assert len(head) <= ANA_LEAF - TE_ANA, len(head)
    leaf = M.opt_asm(f"""
{li('$t0', TS)}
    beqz $a0, al_set
    daddu $v0, $zero, $zero
    lw $t1, {TTP - TS:#x}($t0)
    beqz $t1, al_set
    lbu $t2, 0($t1)
    beqz $t2, al_set
    daddu $t3, $zero, $zero
al_loop:
    sll $t4, $t3, 1
    addu $t4, $t4, $t1
    lhu $t4, 2($t4)
    addu $t4, $t4, $t1
    lbu $t4, 9($t4)
    andi $t4, $t4, {CLR_BIT}
    beqz $t4, al_set
    addiu $t3, $t3, 1
    bne $t3, $t2, al_loop
    nop
    addiu $v0, $zero, 1
al_set:
    sb $v0, {ALLNEW - TS:#x}($t0)
    sb $v0, {AN_PLAY - TS:#x}($t0)             # every CLEAR rewrites it: a stale 1 (reset within AN_DELAY) cannot fire later
    jr $ra
    nop
""", ANA_LEAF)
    assert ANA_LEAF + len(leaf) <= TE_ANA_END, len(leaf)
    return head + b"\0" * (ANA_LEAF - TE_ANA - len(head)) + leaf


def code_tint():
    """TM_TINT (jal at TINT_SITE, a0 = s0 = queue entry, 0x44 bytes): FUN_00302410 writes the entry as a GS sprite strip with fixed
    vertex colour 0x80 0x80 0x80 (= 1.0, no tint parameter).  Entry +0x40 (param 11 of the enqueue FUN_00302F50, unused by the plain
    draw) == TINT_MAGIC << 24 | rgb -> the R, G, B words of its 4 vertices (RGBA qwords 0x30 apart, the last one 0x20 before the
    packet pointer) are rewritten.  Used by the CLEAR!! banner of a last-open-trial CLEAR (gold)."""
    return M.opt_asm(f"""
    addiu $sp, $sp, -0x20
    sd $ra, 0($sp)
    sd $s0, 8($sp)
    jal {QDRAW:#x}
    daddu $s0, $a0, $zero
    lw $t0, 0x40($s0)
    srl $t1, $t0, 24
    addiu $t2, $zero, {TINT_MAGIC}
    bne $t1, $t2, ti_out
    srl $t3, $t0, 16
    andi $t3, $t3, 0xFF
    srl $t4, $t0, 8
    andi $t4, $t4, 0xFF
    andi $t5, $t0, 0xFF
    lui $t6, {M.hi_lo(GS_PTR)[0]:#x}
    lw $t6, {M.sx(M.hi_lo(GS_PTR)[1])}($t6)
    addiu $t7, $t6, -0xB0
    addiu $t6, $t6, 0x10                           # loop end: RGBA of vertex k at end - 0xB0 + k * 0x30, k = 0..3
ti_loop:
    sw $t3, 0($t7)
    sw $t4, 4($t7)
    sw $t5, 8($t7)
    addiu $t7, $t7, 0x30
    bne $t7, $t6, ti_loop
    nop
ti_out:
    ld $ra, 0($sp)
    ld $s0, 8($sp)
    jr $ra
    addiu $sp, $sp, 0x20
""", TM_TINT)


def code_nointro():
    """TM_NOINTRO (spec 30.3, ATG 2026-12-03: the match intro only caused HUD / timing bugs in the trials mode), trials only:
    TM_SKIPIN (jal at SKIPIN_SITE, delay slot = the loop's addiu s1): v0 = s0 | v0 (the replaced or) | 0x100 -> the intro controller
    FUN_0017DF70 sees a pressed button and skips the char entrances like the vanilla button skip.
    TM_NOGO (jal at NOGO_SITE, delay slot = the replaced move s0,a0): a0 = state byte 1(s1) of the fight start task FUN_001917C0,
    0x30 in the trials mode -> no READY - GO animation / voices, the task goes straight on (flag 4, practice menu point TM_START).
    v1 (= 0x30, compared next) is kept."""
    skip = M.opt_asm(f"""
    or $v0, $s0, $v0
{li('$t9', TFLAG)}
    lbu $t8, 0($t9)
    beqz $t8, si_out
    addiu $t8, $zero, {HUDFF_FRAMES}
    sb $t8, {HUDFF - TFLAG:#x}($t9)
    ori $v0, $v0, 0x100
si_out:
    jr $ra
    nop
""", TM_NOINTRO)
    assert len(skip) <= TM_NOGO - TM_NOINTRO, len(skip)
    nogo = M.opt_asm(f"""
    lbu $a0, 1($s1)
{li('$t9', TFLAG)}
    lbu $t8, 0($t9)
    beqz $t8, ng_out
    addiu $t8, $zero, {HUDFF_FRAMES}
    sb $t8, {HUDFF - TFLAG:#x}($t9)
    addiu $a0, $zero, 0x30
ng_out:
    jr $ra
    nop
""", TM_NOGO)
    return skip + b"\0" * (TM_NOGO - TM_NOINTRO - len(skip)) + nogo


def code_st1():
    """TM_ST1 (team controller state 1, a0 = task, data +0 = side; tail jump to FUN_0017DF10): trials -> the 3 members get the
    placement of the intro skip in FUN_0017DF70 each frame (member i = team +0x78 + 4 * byte(team +0x28 + i) -> object +0x10: action
    +0xF2 = 0 / 0x57, state +0xF6 = 2 / 5, FUN_00160FD0(obj), x = u32 table 0x363E60[side * 3 + i] (608 688 528 / 928 848 1008), y 0x2A0, facing bit 2 of +0x8C
    set for side 0).  So the fade-in shows the fight placement, not the entrance line-up (spec 30.3)."""
    return M.opt_asm(f"""
{li('$t9', TFLAG)}
    lbu $t9, 0($t9)
    beqz $t9, s1_vanilla
    nop
    addiu $sp, $sp, -0x40
    sd $ra, 0($sp)
    sd $a0, 8($sp)
    sd $s0, 0x10($sp)
    sd $s1, 0x18($sp)
    sd $s2, 0x20($sp)
    sd $s3, 0x28($sp)
    lw $t0, 0x10($a0)
    lbu $s3, 0($t0)
    addiu $t1, $zero, 0x248
    mult $s3, $t1
    mflo $t1
{li('$s0', M.TEAM0)}
    addu $s0, $s0, $t1
    daddu $s1, $zero, $zero
s1_loop:
    addu $t0, $s0, $s1
    lbu $t0, 0x28($t0)
    sll $t0, $t0, 2
    addu $t0, $t0, $s0
    lw $t0, 0x78($t0)
    beqz $t0, s1_next
    nop
    lw $s2, 0x10($t0)
    beqz $s2, s1_next
    addiu $t1, $zero, 0x57
    addiu $t2, $zero, 5
    bnez $s1, s1_act
    nop
    daddu $t1, $zero, $zero
    addiu $t2, $zero, 2
s1_act:
    sh $t1, 0xF2($s2)
    sb $t2, 0xF6($s2)
    jal 0x160fd0
    daddu $a0, $s2, $zero
    addiu $t0, $zero, 12
    mult $s3, $t0
    mflo $t0
    sll $t1, $s1, 2
    addu $t0, $t0, $t1
{li('$t1', 0x363E60)}
    addu $t0, $t0, $t1
    lh $t0, 0($t0)
    sh $t0, 0($s2)
    addiu $t0, $zero, 0x2A0
    sh $t0, 2($s2)
    lbu $t0, 0x8C($s2)
    andi $t0, $t0, 0xFD
    bnezl $s3, s1_face
    nop
    ori $t0, $t0, 2
s1_face:
    sb $t0, 0x8C($s2)
s1_next:
    addiu $s1, $s1, 1
    sltiu $t0, $s1, 3
    bnez $t0, s1_loop
    nop
    ld $ra, 0($sp)
    ld $a0, 8($sp)
    ld $s0, 0x10($sp)
    ld $s1, 0x18($sp)
    ld $s2, 0x20($sp)
    ld $s3, 0x28($sp)
    addiu $sp, $sp, 0x40
s1_vanilla:
    j 0x17df10
    nop
""", TM_ST1)


def code_ff():
    """TM_FF (FF_SITE entry patched to `j TM_FF`): calls the real FUN_00323890 through FF_TRAMP (its 2 displaced prologue words), then
    in the trials mode with HUDFF > 0 ticks the new animation task (v0) up to FF_TICKS times, stopping once it flags its end (data
    +0xC & 0x60: the next tick would kill it).  Returns v0 unchanged."""
    main = M.opt_asm(f"""
    addiu $sp, $sp, -0x20
    sd $ra, 0($sp)
    sd $s0, 8($sp)
    sd $s1, 0x10($sp)
    jal {TM_FF + 0xE0:#x}
    nop
    daddu $s0, $v0, $zero
    beqz $s0, ff_out
{li('$t9', TFLAG)}
    lbu $t8, 0($t9)
    beqz $t8, ff_out
    lbu $t8, {HUDFF - TFLAG:#x}($t9)
    beqz $t8, ff_out
    addiu $s1, $zero, {FF_TICKS}
ff_loop:
    lw $t0, 0x10($s0)
    lhu $t0, 0xC($t0)
    andi $t0, $t0, 0x60
    bnez $t0, ff_out
    nop
    jal {FF_FN:#x}
    daddu $a0, $s0, $zero
    addiu $s1, $s1, -1
    bnez $s1, ff_loop
    nop
ff_out:
    daddu $v0, $s0, $zero
    ld $ra, 0($sp)
    ld $s0, 8($sp)
    ld $s1, 0x10($sp)
    jr $ra
    addiu $sp, $sp, 0x20
""", TM_FF)
    assert len(main) <= 0xE0, len(main)
    tramp = M.opt_asm(f"""
    addiu $sp, $sp, -0x60
    j {FF_SITE + 8:#x}
    sd $ra, 0x50($sp)
""", TM_FF + 0xE0)
    return main + b"\0" * (0xE0 - len(main)) + tramp


def code_cur():
    """TM_CUR replaces `jal FUN_00314DA0` at CUR_SITE (cursor draw: a1 = entry buffer, a2 = entry count, s5 = cursor task data,
    char id u16 at +4).  Trials char select + char with all trials cleared: one more entry, the white disc trials_gfx.CUR_GOLD_UV
    (1:1, the size of the black inside of the pink ring), tinted COL_GOLD, depth between ring (0.0) and portrait (0.03).  Then the call."""
    sc = struct.unpack('<I', struct.pack('<f', CUR_GOLD_SCALE))[0]
    dp = struct.unpack('<I', struct.pack('<f', CUR_GOLD_DEPTH))[0]
    s_hi, s_lo = M.hi_lo(SCENE)
    return M.opt_asm(f"""
    addiu $sp, $sp, -0x30
    sd $ra, 0($sp)
    sd $a0, 8($sp)
    sd $a1, 0x10($sp)
    sd $a2, 0x18($sp)
{li('$t0', TS)}
    lbu $t1, {TFLAG - TS:#x}($t0)
    beqz $t1, c_call
    lui $t1, {s_hi:#x}
    lhu $t1, {M.sx(s_lo)}($t1)
    addiu $t2, $zero, 0x301
    bne $t1, $t2, c_call
    nop
    jal {CLR_ALL:#x}
    lhu $a0, 4($s5)
    beqz $v0, c_call
    ld $a1, 0x10($sp)
    ld $a2, 0x18($sp)
    sltiu $t1, $a2, {CUR_MAX}
    beqz $t1, c_call
    sll $t0, $a2, 6
    sll $t1, $a2, 5
    addu $t0, $t0, $t1
    addu $t0, $t0, $a1
    addiu $t1, $zero, 0x18
    daddu $t2, $t0, $zero
c_zero:
    sw $zero, 0($t2)
    addiu $t1, $t1, -1
    bnez $t1, c_zero
    addiu $t2, $t2, 4
    addiu $t1, $zero, {CUR_GOLD_OFF}
    sh $t1, 2($t0)
    sh $t1, 4($t0)
{li('$t1', dp)}
    sw $t1, 8($t0)
    addiu $t1, $zero, {trials_gfx.CUR_GOLD_UV[0]}
    sh $t1, 0xC($t0)
    addiu $t1, $zero, {trials_gfx.CUR_GOLD_UV[1]}
    sh $t1, 0xE($t0)
    addiu $t1, $zero, {trials_gfx.CUR_GOLD_CELL}
    sh $t1, 0x10($t0)
    sh $t1, 0x12($t0)
{li('$t1', sc)}
    sw $t1, 0x18($t0)
    sw $t1, 0x1C($t0)
    addiu $t1, $zero, 0x400
    sh $t1, 0x20($t0)
    sh $t1, 0x22($t0)
{li('$t1', COL_GOLD)}
    sw $t1, 0x24($t0)
    sw $t1, 0x28($t0)
    sw $t1, 0x2C($t0)
    sw $t1, 0x30($t0)
    addiu $a2, $a2, 1
    sd $a2, 0x18($sp)
c_call:
    ld $a0, 8($sp)
    ld $a1, 0x10($sp)
    jal {DRAW_ENTRIES:#x}
    ld $a2, 0x18($sp)
    ld $ra, 0($sp)
    jr $ra
    addiu $sp, $sp, 0x30
""", TM_CUR)


def gold_tab():
    t = bytearray(GOLD_TAB_END - GOLD_TAB)
    for fr in (5, 6, 7):
        struct.pack_into('<7h', t, 14 * fr, 0, 0, 0, *trials_gfx.GOLD_UV, trials_gfx.CELL, trials_gfx.CELL)
    return bytes(t)


def flags_code(f, st, tmp):
    """Trial flags (header +8) -> practice settings at register st (= SET): ACTION, COUNTER, ATTACK, GUARD."""
    return f"""    andi {tmp}, {f}, 0xF
    sb {tmp}, 1({st})
    srl {tmp}, {f}, 4
    andi {tmp}, {tmp}, 1
    sb {tmp}, 3({st})
    srl {tmp}, {f}, 5
    andi {tmp}, {tmp}, 7
    sb {tmp}, 2({st})
    srl {tmp}, {f}, 8
    andi {tmp}, {tmp}, 0xF
    sb {tmp}, 4({st})"""


def code_force():
    """TM_FORCE (leaf, keeps t9 / a0-a3): back up SET + GUARD ALL flag + mirror once (BK_VALID), then write FORCED, GUARD ALL
    flag 0 and the current trial's dummy settings (flags_code; stand / off without a trial table)."""
    forced = "\n".join(f"    addiu $t1, $zero, {v}\n    sb $t1, {o}($t2)" for o, v in FORCED)
    return M.opt_asm(f"""
{li('$t0', TS)}
    lbu $t1, {BK_VALID - TS:#x}($t0)
    bnez $t1, f_set
    nop
{li('$t2', SET)}
    addiu $t3, $zero, {SET_N}
    daddu $t4, $t0, $zero
f_cp:
    lbu $t5, 0($t2)
    sb $t5, {BK - TS:#x}($t4)
    addiu $t2, $t2, 1
    addiu $t3, $t3, -1
    bnez $t3, f_cp
    addiu $t4, $t4, 1
{li('$t2', M.GA_ALL)}
    lbu $t5, 0($t2)
    sb $t5, {BK - TS + SET_N:#x}($t0)
    lbu $t5, 1($t2)
    sb $t5, {BK - TS + SET_N + 1:#x}($t0)
    addiu $t1, $zero, 1
    sb $t1, {BK_VALID - TS:#x}($t0)
f_set:
{li('$t2', M.GA_ALL)}
    sb $zero, 0($t2)
{li('$t2', SET)}
{forced}
    sb $zero, 1($t2)
    sb $zero, 4($t2)
    lw $t1, {TTP - TS:#x}($t0)
    beqz $t1, f_out
    nop
    lbu $t3, 0x0D($t0)
    sll $t3, $t3, 1
    addu $t3, $t3, $t1
    lhu $t3, 2($t3)
    addu $t3, $t3, $t1
    lhu $t3, 8($t3)
{flags_code('$t3', '$t2', '$t4')}
f_out:
    jr $ra
    nop
""", TM_FORCE)


def code_rest():
    """TM_REST (leaf, keeps t9 / a0-a3): restore SET + GUARD ALL flag + mirror from BK if BK_VALID, clear BK_VALID."""
    return M.opt_asm(f"""
{li('$t0', TS)}
    lbu $t1, {BK_VALID - TS:#x}($t0)
    beqz $t1, r_out
    nop
{li('$t2', SET)}
    addiu $t3, $zero, {SET_N}
    daddu $t4, $t0, $zero
r_cp:
    lbu $t5, {BK - TS:#x}($t4)
    sb $t5, 0($t2)
    addiu $t2, $t2, 1
    addiu $t3, $t3, -1
    bnez $t3, r_cp
    addiu $t4, $t4, 1
{li('$t2', M.GA_ALL)}
    lbu $t5, {BK - TS + SET_N:#x}($t0)
    sb $t5, 0($t2)
    lbu $t5, {BK - TS + SET_N + 1:#x}($t0)
    sb $t5, 1($t2)
    sb $zero, {BK_VALID - TS:#x}($t0)
r_out:
    jr $ra
    nop
""", TM_REST)


def code_dim():
    """TM_DIM(task): per frame while the pause flag is set the VS dim FUN_00302DB0, else FUN_00155CA0(task) ends it."""
    f_hi, f_lo = M.hi_lo(PAUSE_FLAG)
    return M.opt_asm(f"""
    addiu $sp, $sp, -0x20
    sd $ra, 0x10($sp)
    lui $v0, {f_hi:#x}
    lbu $v0, {M.sx(f_lo)}($v0)
    bnez $v0, d_draw
    nop
    jal 0x155ca0
    nop
    b d_out
    nop
d_draw:
    jal 0x302db0
    nop
d_out:
    ld $ra, 0x10($sp)
    jr $ra
    addiu $sp, $sp, 0x20
""", TM_DIM)


def code_open():
    """TM_OPEN in place of FUN_003059E0 at the two practice pause-open sites: trials -> starts the overlay task TM_DIM first
    (like FUN_00330330 does for the game's own task 0x330350, which in mode 8 draws the practice dim FUN_00302D60 from texture
    slot 0: wrong texture in the trials mode, a light box), then TM_TASK (a0 kept)."""
    return M.opt_asm(f"""
{li('$t0', TS)}
    lbu $t1, {TFLAG - TS:#x}($t0)
    beqz $t1, o_out
    nop
    addiu $sp, $sp, -0x20
    sd $ra, 0x10($sp)
    sd $a0, 0x08($sp)
{li('$a0', TM_DIM)}
{li('$a1', 0x404650)}
    daddu $a2, $zero, $zero
    daddu $a3, $zero, $zero
    jal 0x155b50
    daddu $t0, $zero, $zero
    ld $a0, 0x08($sp)
    ld $ra, 0x10($sp)
    addiu $sp, $sp, 0x20
o_out:
    j {TM_TASK:#x}
    nop
""", TM_OPEN)


def code_task():
    """TM_TASK(fn) in place of FUN_003059E0 at TASK_SITES.  Trials: the practice menu (pause open) becomes VS_RET (loads the
    pause font, then for mode 8 VS_PAUSE4) after TM_FORCE; VS_RET itself (back from KEY SETTING, which now takes the VS path
    through TM_MODE8) only gets TM_FORCE (the font is still loaded: no reload, no black frame); VS_PAUSE4 becomes TM_PAUSE
    (TM_SEL = current trial)."""
    return M.opt_asm(f"""
{li('$t0', TS)}
    lbu $t1, {TFLAG - TS:#x}($t0)
    beqz $t1, k_out
    nop
{li('$t2', PM_TASK)}
    bne $a0, $t2, k_pause
    nop
    daddu $t9, $ra, $zero
    jal {TM_FORCE:#x}
    nop
    daddu $ra, $t9, $zero
    addiu $t1, $zero, -1
    lui $t2, {FONT_TRACK[0] >> 16:#x}
    sb $t1, {FONT_TRACK[0] & 0xFFFF:#x}($t2)
    sb $t1, {FONT_TRACK[1] & 0xFFFF:#x}($t2)
{li('$a0', VS_RET)}
    b k_out
    nop
k_ret:
    daddu $t9, $ra, $zero
    jal {TM_FORCE:#x}
    nop
    daddu $ra, $t9, $zero
    addiu $t1, $zero, -1
    lui $t2, {FONT_TRACK[1] >> 16:#x}
    sb $t1, {FONT_TRACK[0] & 0xFFFF:#x}($t2)      # BOTH trackers: KEY SETTING / SKILL LIST load their own set 3 / 4 / 7 into the shared
    b k_out                                        # 0x1CCF500 buffer; the 2nd visit then saw tracker [0] still 'loaded' and drew with the pause
    sb $t1, {FONT_TRACK[1] & 0xFFFF:#x}($t2)      # font atlas (garbage, ATG 2026-12-02)
k_pause:
{li('$t2', VS_RET)}
    beq $a0, $t2, k_ret
    nop
{li('$t2', VS_PAUSE4)}
    bne $a0, $t2, k_out
    nop
    lbu $t1, 0x0D($t0)
    sb $t1, {TM_SEL - TS:#x}($t0)
{li('$a0', TM_PAUSE)}
k_out:
    j {SET_TASK:#x}
    nop
""", TM_TASK)


def code_start():
    """TM_START in place of `jal FUN_003054D0` at the fight start.  Trials: no practice menu; TM_FORCE, then the practice
    menu's own GAME START path (FUN_00339930(0) copies the settings for its change check, FUN_0033A220 applies them and
    starts the fight), and a QUICK RESET to the current trial's start state on the first frame (TQ_PEND)."""
    return M.opt_asm(f"""
{li('$t0', TS)}
    lbu $t1, {TFLAG - TS:#x}($t0)
    bnez $t1, s_tr
    nop
    j 0x3054d0
    nop
s_tr:
    addiu $sp, $sp, -0x20
    sd $ra, 0x10($sp)
    jal {TM_FORCE:#x}
    nop
    jal {TE_GFX:#x}
    nop
    jal 0x339930
    daddu $a0, $zero, $zero
    jal 0x33a220
    nop
{li('$t0', TS)}
    addiu $t1, $zero, 1
    sb $t1, {TQ_PEND - TS:#x}($t0)
    ld $ra, 0x10($sp)
    jr $ra
    addiu $sp, $sp, 0x20
""", TM_START)


PM_TEMPLATE = b"TRIAL < 00/00 >\0"
PM_TEMPLATE_C = b"TRIAL < 00'/00 >\0"     # the shown trial is cleared (header +9 bit CLR_BIT, ATG 2026-12-03); pause font: `*` is a big X, `'` a small tick
PM_STR_RESTART = TM_PDATA + 0x20
PM_STR_TEMPLATE = TM_PDATA + 0x30
PM_STR_TEMPLATE_C = TM_PDATA + 0x48


def code_clr_sync():
    """CLR_SYNC (leaf, a0 = char id < TDIR_N, called by TM_SKIP after TTP is set; uses t0-t9): saved bits valid? (CLR_MAGIC in
    entry CLR_MAGIC_ENT of NET_BLK, else bytes 1-24 of entries 0-15 = 0 + magic), TCLR = the char's 8 bytes, then every trial
    header's CLR_BIT = its saved bit."""
    m_at = CLR_MAGIC_ENT * NET_ENT + 1
    chk = "\n".join(f"    lbu $t2, {k}($t1)\n    addiu $t3, $zero, {b}\n    bne $t2, $t3, cs_init\n    nop" for k, b in enumerate(CLR_MAGIC))
    put = "\n".join(f"    addiu $t3, $zero, {b}\n    sb $t3, {k}($t1)" for k, b in enumerate(CLR_MAGIC))
    return M.opt_asm(f"""
{li('$t0', NET_BLK)}
    addiu $t1, $t0, {m_at:#x}
{chk}
    b cs_ok
    nop
cs_init:
    addiu $t3, $t0, 1
    addiu $t5, $zero, 16
ci_e:
    addiu $t6, $zero, 24
    daddu $t7, $t3, $zero
ci_b:
    sb $zero, 0($t7)
    addiu $t6, $t6, -1
    bnez $t6, ci_b
    addiu $t7, $t7, 1
    addiu $t5, $t5, -1
    bnez $t5, ci_e
    addiu $t3, $t3, {NET_ENT}
{put}
cs_ok:
    sll $t3, $a0, 6
    sll $t4, $a0, 4
    addu $t3, $t3, $t4
    sll $t4, $a0, 2
    addu $t3, $t3, $t4
    sll $t4, $a0, 1
    addu $t3, $t3, $t4
    srl $t2, $t3, 8
    sll $t3, $t2, 1
    addu $t3, $t3, $t2
    subu $t3, $a0, $t3
    sll $t4, $t2, 5
    sll $t5, $t2, 1
    addu $t4, $t4, $t5
    addu $t4, $t4, $t0
    addiu $t4, $t4, 1
    sll $t3, $t3, 3
    addu $t4, $t4, $t3
{li('$t0', TS)}
    sw $t4, {TCLR - TS:#x}($t0)
    lw $t1, {TTP - TS:#x}($t0)
    lbu $t5, 0($t1)
    daddu $t6, $zero, $zero
cs_lp:
    beq $t6, $t5, cs_out
    sll $t7, $t6, 1
    addu $t7, $t7, $t1
    lhu $t7, 2($t7)
    addu $t7, $t7, $t1
    lbu $t8, 1($t7)
    srl $t8, $t8, {ID_SHIFT}
    srl $t9, $t8, 3
    addu $t9, $t9, $t4
    lbu $t9, 0($t9)
    andi $t8, $t8, 7
    srlv $t9, $t9, $t8
    andi $t9, $t9, 1
    sll $t9, $t9, 7
    lbu $t8, 9($t7)
    andi $t8, $t8, {0xFF ^ CLR_BIT}
    or $t8, $t8, $t9
    sb $t8, 9($t7)
    b cs_lp
    addiu $t6, $t6, 1
cs_out:
    jr $ra
    nop
""", CLR_SYNC)


def code_clr_set():
    """CLR_SET (leaf, from te_clr; uses t0-t9): current trial header (TS+0x18) CLR_BIT, its saved bit at TCLR; a bit that was not
    set yet also sets DIRTY, so leaving the trials mode saves (AUTO SAVE on).  v0 = 1 when the header CLR_BIT was not set before."""
    return M.opt_asm(f"""
{li('$t0', TS)}
    lw $t7, 0x18($t0)
    lbu $t6, 9($t7)
    andi $v0, $t6, {CLR_BIT}
    xori $v0, $v0, {CLR_BIT}
    srl $v0, $v0, 7
    ori $t6, $t6, {CLR_BIT}
    sb $t6, 9($t7)
    lw $t4, {TCLR - TS:#x}($t0)
    beqz $t4, cx_out
    lbu $t8, 1($t7)
    srl $t8, $t8, {ID_SHIFT}
    srl $t9, $t8, 3
    addu $t9, $t9, $t4
    lbu $t5, 0($t9)
    andi $t8, $t8, 7
    addiu $t6, $zero, 1
    sllv $t6, $t6, $t8
    and $t3, $t5, $t6
    bnez $t3, cx_out
    or $t5, $t5, $t6
    sb $t5, 0($t9)
    lui $t3, {M.hi_lo(DIRTY)[0]:#x}
    addiu $t6, $zero, 1
    sb $t6, {M.sx(M.hi_lo(DIRTY)[1])}($t3)
cx_out:
    jr $ra
    nop
""", CLR_SET)


def code_clrt():
    """TM_CLRT (leaf, from TM_PAUSE): t0 = TS, t1 = TRIAL row template (PM_TEMPLATE_C with the `*` when the trial shown in the
    row (TM_SEL) is cleared, header +9 CLR_BIT), t7 = TBUF address of the trial count digits."""
    d1 = PM_TEMPLATE.rindex(b'00')
    return M.opt_asm(f"""
{li('$t0', TS)}
{li('$t1', PM_STR_TEMPLATE)}
    addiu $t7, $t0, {TBUF - TS + d1:#x}
    lw $t5, {TTP - TS:#x}($t0)
    beqz $t5, c_out
    lbu $t6, {TM_SEL - TS:#x}($t0)
    sll $t6, $t6, 1
    addu $t6, $t6, $t5
    lhu $t6, 2($t6)
    addu $t6, $t6, $t5
    lbu $t6, 9($t6)
    andi $t6, $t6, {CLR_BIT}
    beqz $t6, c_out
    nop
{li('$t1', PM_STR_TEMPLATE_C)}
    addiu $t7, $t7, 1
c_out:
    jr $ra
    nop
""", TM_CLRT)


def code_mode8():
    """TM_MODE8 (leaf, keeps v1): v0 = mode byte 0x9E9780, but 0 instead of 8 in the trials mode."""
    return M.opt_asm(f"""
    lui $v0, 0x9f
    lbu $v0, -0x6880($v0)
{li('$t0', TS)}
    lbu $t1, {TFLAG - TS:#x}($t0)
    beqz $t1, m_out
    xori $t1, $v0, 8
    bnez $t1, m_out
    nop
    daddu $v0, $zero, $zero
m_out:
    jr $ra
    nop
""", TM_MODE8)


def pm_data():
    """row string pointers (CONTINUE, TRIAL row buffer, RESTART, then the game's C-CHANGE / SKILL LIST / KEY SETTING /
    GAME END strings of the 5-row VS pause table 0x403350), "RESTART", the TRIAL row template"""
    ptrs = (0x403354, TBUF, PM_STR_RESTART, 0x403380, 0x4033AC, 0x4033D8, 0x403404)
    d = bytearray(struct.pack(f'<{PM_ROWS}I', *ptrs))
    d += b'\0' * (0x20 - len(d)) + b"RESTART\0".ljust(0x10, b'\0') + PM_TEMPLATE
    d += b'\0' * (PM_STR_TEMPLATE_C - TM_PDATA - len(d)) + PM_TEMPLATE_C
    assert len(d) <= TE_QRS - TM_PDATA and len(PM_TEMPLATE_C) <= 0x1C
    return bytes(d)


def code_pause():
    """TM_PAUSE: the trials pause menu, a copy of the game's 5-row VS pause FUN_00306830 with 7 rows:
    CONTINUE, < TRIAL nn/mm > (left / right choose, Circle starts it), RESTART (trial 1), C-CHANGE (yes / no -> back to the
    trials char select through the practice character change FUN_0033A510), SKILL LIST, KEY SETTING, GAME END (yes / no ->
    practice exit to the main menu FUN_0033A290, which saves changed practice settings to the memory card).  The practice settings are restored (TM_REST) before C-CHANGE / GAME END /
    KEY SETTING (the main menu exit saves changed practice settings to the memory card); TM_TASK forces them again when
    KEY SETTING returns.  Starting a trial: TS+0x0D = index, TQ_PEND, close (QUICK RESET on the next frame).  A cursor past
    the last row (the practice path back from KEY SETTING sets 12) is clamped to KEY SETTING."""
    d0, d1 = PM_TEMPLATE.index(b'00'), PM_TEMPLATE.rindex(b'00')
    assert PM_TEMPLATE_C.index(b'00') == d0 and PM_TEMPLATE_C.rindex(b'00') == d1 + 1
    return M.opt_asm(f"""
    addiu $sp, $sp, -0x60
    sd $ra, 0x50($sp)
    sd $s0, 0x48($sp)
    sd $s1, 0x40($sp)
    sd $s2, 0x38($sp)
    sd $s3, 0x30($sp)
    sd $s4, 0x28($sp)
    lui $t0, 0x9c
    lw $t1, -0x25c0($t0)
    blez $t1, p_t
    nop
    addiu $t1, $zero, 300
    sw $t1, -0x25c0($t0)
p_t:
    lui $s4, 0x9f
    lbu $s4, -0x68d0($s4)
    daddu $a0, $s4, $zero
    daddu $a1, $zero, $zero
    jal 0x1a3420
    addiu $a2, $zero, 8
    beqz $v0, p_draw
    nop
    bal p_apply
    nop
    jal 0x305940
    nop
    b p_ret
    nop
p_draw:
    lui $s0, 0x1de
    lw $t1, -0x1710($s0)
    sltiu $t2, $t1, {PM_ROWS}
    bnez $t2, p_c
    nop
    addiu $t1, $zero, 5
    sw $t1, -0x1710($s0)
p_c:
    jal {TM_CLRT:#x}
    nop
    addiu $t2, $t0, {TBUF - TS:#x}
    addiu $t3, $zero, {len(PM_TEMPLATE_C)}
p_tc:
    lbu $t4, 0($t1)
    sb $t4, 0($t2)
    addiu $t1, $t1, 1
    addiu $t3, $t3, -1
    bnez $t3, p_tc
    addiu $t2, $t2, 1
    lw $t5, {TTP - TS:#x}($t0)
    beqz $t5, p_rows
    nop
    lbu $t1, {TM_SEL - TS:#x}($t0)
    addiu $t1, $t1, 1
    addiu $t2, $t0, {TBUF - TS + d0:#x}
    bal p_num
    nop
    lbu $t1, 0($t5)
    daddu $t2, $t7, $zero
    bal p_num
    nop
    b p_rows
    nop
p_num:
    addiu $t3, $zero, 0x30
p_n10:
    slti $t4, $t1, 10
    bnez $t4, p_n1
    nop
    addiu $t1, $t1, -10
    b p_n10
    addiu $t3, $t3, 1
p_n1:
    sb $t3, 0($t2)
    addiu $t1, $t1, 0x30
    jr $ra
    sb $t1, 1($t2)
p_apply:
{li('$t0', TS)}
    lw $t4, {TTP - TS:#x}($t0)
    beqz $t4, pa_out
    nop
    lbu $t5, {TM_SEL - TS:#x}($t0)
    lbu $t6, 0x0D($t0)
    beq $t5, $t6, pa_out
    nop
    sb $t5, 0x0D($t0)
    addiu $t1, $zero, 1
    sb $t1, {TQ_PEND - TS:#x}($t0)
pa_out:
    jr $ra
    nop
p_rows:
{li('$s1', TM_PDATA)}
    daddu $s2, $zero, $zero
    addiu $s3, $zero, {PM_Y}
p_row:
    lw $t1, -0x1710($s0)
    xor $a3, $t1, $s2
    sltu $a3, $zero, $a3
    sw $a3, -0x1720($s0)
    lw $a2, 0($s1)
    addiu $a0, $zero, {PM_X}
    jal 0x3396f0
    daddu $a1, $s3, $zero
    lw $t1, -0x1710($s0)
    bne $t1, $s2, p_rn
    nop
    addiu $a0, $zero, {PM_X - 0x12}
    daddu $a1, $s3, $zero
{li('$a2', 0x403598)}
    jal 0x3396f0
    daddu $a3, $zero, $zero
p_rn:
    addiu $s2, $s2, 1
    addiu $s3, $s3, {PM_DY}
    slti $t1, $s2, {PM_ROWS}
    bnez $t1, p_row
    addiu $s1, $s1, 4
    sll $t1, $s4, 2
    addu $t1, $t1, $s4
    sll $t1, $t1, 1
    addu $t1, $t1, $s4
    sll $t1, $t1, 2
{li('$t2', 0x403540)}
    addu $t2, $t2, $t1
    lhu $a0, 0($t2)
    lhu $a1, 2($t2)
    addiu $a1, $a1, {PM_TITLE_DY}
    addiu $a2, $t2, 4
    jal 0x3396f0
    addiu $a3, $zero, 2
    daddu $a0, $s4, $zero
    daddu $a1, $zero, $zero
    jal 0x1a3420
    daddu $a2, $zero, $zero
    daddu $s3, $v0, $zero
    lbu $t1, -0x17e8($s0)
    bnez $t1, p_conf
    nop
    daddu $a0, $s4, $zero
    addiu $a1, $zero, 1
    jal 0x1a3420
    addiu $a2, $zero, 0x6000
    bnez $v0, p_nomove
    nop
    lw $a0, -0x1710($s0)
    addiu $a1, $zero, {PM_ROWS}
    jal 0x3365e0
    addiu $a2, $s4, 1
    sw $v0, -0x1710($s0)
p_nomove:
    lw $t1, -0x1710($s0)
    addiu $t2, $zero, 1
    bne $t1, $t2, p_nolr
    nop
    andi $t3, $s3, 0xa0
    beqz $t3, p_nolr
    nop
{li('$t0', TS)}
    lw $t4, {TTP - TS:#x}($t0)
    beqz $t4, p_nolr
    nop
    lbu $t4, 0($t4)
    lbu $t5, {TM_SEL - TS:#x}($t0)
    andi $t6, $s3, 0x20
    beqz $t6, p_left
    nop
    addiu $t5, $t5, 1
    sltu $t6, $t5, $t4
    bnez $t6, p_setsel
    nop
    b p_setsel
    daddu $t5, $zero, $zero
p_left:
    bnez $t5, p_ldec
    nop
    addu $t5, $t4, $zero
p_ldec:
    addiu $t5, $t5, -1
p_setsel:
    sb $t5, {TM_SEL - TS:#x}($t0)
    addiu $a0, $zero, 0x125
    jal 0x14e3f0
    daddu $a1, $zero, $zero
p_nolr:
    addiu $a0, $zero, 0x4000
    jal 0x336a10
    addiu $a1, $s4, 1
    beqz $v0, p_noc
    nop
    addiu $a0, $zero, 0x13e
    jal 0x14e3f0
    daddu $a1, $zero, $zero
    bal p_apply
    nop
    jal 0x305940
    nop
    b p_ret
    nop
p_noc:
    addiu $a0, $zero, 0x2000
    jal 0x336a10
    addiu $a1, $s4, 1
    beqz $v0, p_ret
    nop
    lw $s2, -0x1710($s0)
    bnez $s2, p_snd
    nop
    bal p_apply
    nop
    jal 0x305940
    nop
    b p_ret
    nop
p_snd:
    addiu $a0, $zero, 0x126
    jal 0x14e3f0
    daddu $a1, $zero, $zero
{li('$t0', TS)}
    lbu $t5, {TM_SEL - TS:#x}($t0)
    addiu $t1, $zero, 1
    beq $s2, $t1, p_go
    nop
    addiu $t1, $zero, 2
    bne $s2, $t1, p_r3
    nop
    daddu $t5, $zero, $zero
p_go:
    lw $t4, {TTP - TS:#x}($t0)
    beqz $t4, p_close
    nop
    sb $t5, 0x0D($t0)
    addiu $t1, $zero, 1
    sb $t1, {TQ_PEND - TS:#x}($t0)
p_close:
    jal 0x305940
    nop
    b p_ret
    nop
p_r3:
    addiu $t1, $zero, 3
    beq $s2, $t1, p_ask
    nop
    addiu $t1, $zero, 6
    bne $s2, $t1, p_r4
    nop
p_ask:
    addiu $t1, $zero, 1
    sb $t1, -0x17e8($s0)
    b p_ret
    sw $zero, -0x1718($s0)
p_r4:
    addiu $t1, $zero, 4
    bne $s2, $t1, p_r5
    nop
{li('$a0', 0x307110)}
    jal {SET_TASK:#x}
    nop
    b p_ret
    nop
p_r5:
    lui $t1, {M.hi_lo(DIRTY)[0]:#x}
    addiu $t2, $zero, 1
    sb $t2, {M.sx(M.hi_lo(DIRTY)[1])}($t1)
    jal {TM_REST:#x}
    nop
    sw $zero, -0x17f8($s0)
    sb $zero, -0x17e8($s0)
{li('$a0', 0x333300)}
    jal {SET_TASK:#x}
    nop
    b p_ret
    nop
p_conf:
    andi $t1, $s3, 0xa0
    bnez $t1, p_tog
    nop
    addiu $a0, $zero, 0x2000
    jal 0x336a10
    addiu $a1, $s4, 1
    beqz $v0, p_cx
    nop
    lw $t1, -0x1718($s0)
    addiu $t2, $zero, 1
    bne $t1, $t2, p_no
    nop
    addiu $a0, $zero, 0x126
    jal 0x14e3f0
    daddu $a1, $zero, $zero
    jal {TM_REST:#x}
    nop
    lw $t1, -0x1710($s0)
    addiu $t2, $zero, 3
    bne $t1, $t2, p_end
    nop
    jal 0x33a510
    nop
    b p_ret
    nop
p_end:
    jal 0x33a290
    nop
    addiu $t1, $zero, 3
    sw $t1, -0x1800($s0)
    addiu $t1, $zero, 1
    b p_ret
    sw $t1, -0x1808($s0)
p_cx:
    addiu $a0, $zero, 0x4000
    jal 0x336a10
    addiu $a1, $s4, 1
    beqz $v0, p_yn
    nop
p_no:
    addiu $a0, $zero, 0x13e
    jal 0x14e3f0
    daddu $a1, $zero, $zero
    b p_yn
    sb $zero, -0x17e8($s0)
p_tog:
    addiu $a0, $zero, 0x125
    jal 0x14e3f0
    daddu $a1, $zero, $zero
    lw $t1, -0x1718($s0)
    sltiu $t1, $t1, 1
    sw $t1, -0x1718($s0)
p_yn:
    addiu $a0, $zero, 0xf8
    addiu $a1, $zero, {PM_Y + PM_ROWS * PM_DY}
    jal 0x339e90
    lw $a2, -0x1718($s0)
p_ret:
    ld $ra, 0x50($sp)
    ld $s0, 0x48($sp)
    ld $s1, 0x40($sp)
    ld $s2, 0x38($sp)
    ld $s3, 0x30($sp)
    ld $s4, 0x28($sp)
    jr $ra
    addiu $sp, $sp, 0x60
""", TM_PAUSE)


def patch_menu(b, off):
    """The trials pause menu / settings hooks (spec section 22)."""
    jal = lambda a: 0x0C000000 | (a >> 2)
    stubs = ((TM_FORCE, code_force(), TM_FORCE_END), (TM_REST, code_rest(), TM_OPEN), (TM_OPEN, code_open(), TM_START),
             (TM_START, code_start(), TM_MODE8), (TM_MODE8, code_mode8(), TM_DIM), (TM_DIM, code_dim(), 0x250400),
             (TM_CLRT, code_clrt(), TM_CLRT_END), (CLR_SYNC, code_clr_sync(), CLR_SET), (CLR_SET, code_clr_set(), CLR_END),
             (TM_PAUSE, code_pause(), TM_TASK),
             (TM_TASK, code_task(), TM_PDATA), (TM_PDATA, pm_data(), TE_QRS))
    for a, c, lim in stubs:
        assert a + len(c) <= lim, (hex(a), len(c))
        free = b[off(a):off(lim)]
        assert not any(free) or free == struct.pack('<I', NC.BREAK) * (len(free) // 4), f"region {a:#x} not free"
        b[off(a):off(a) + len(c)] = c
    for sites, stub in ((OPEN_SITES, TM_OPEN), (TASK_SITES, TM_TASK)):
        for s in sites:
            assert struct.unpack_from('<I', b, off(s))[0] == jal(SET_TASK), hex(s)
            struct.pack_into('<I', b, off(s), jal(stub))
    assert struct.unpack_from('<I', b, off(START_SITE))[0] == jal(0x3054D0), "fight start site"
    struct.pack_into('<I', b, off(START_SITE), jal(TM_START))
    for a1, w1, a2, w2 in (MODE8_SITE, KEYRET_SITE):
        assert struct.unpack_from('<I', b, off(a1))[0] == w1 and struct.unpack_from('<I', b, off(a2))[0] == w2, hex(a1)
        struct.pack_into('<I', b, off(a1), jal(TM_MODE8))
        struct.pack_into('<I', b, off(a2), 0)
    return sum(len(c) for _, c, _ in stubs)


def patch_mode(b, off):
    """The trials mode hooks (main menu, character select init + cursor, order select skip + leaders)."""
    jal = lambda a: 0x0C000000 | (a >> 2)
    stubs = ((TM_MODE, code_mode(), TM_CSI), (TM_CSI, code_csi(), TM_SKIP), (TM_SKIP, code_skip(), TM_POST),
             (TM_POST, code_post(), TM_CUR0), (TM_CUR0, code_cur0(), TM_MOVE), (TM_MOVE, code_move(), TM_END),
             (TM_HIDE, code_hide(), TM_HIDE_END), (TM_GOLD, code_gold(), TM_GOLD_END), (GOLD_TAB, gold_tab(), GOLD_TAB_END),
             (CLR_ALL, code_clr_all(), CLR_ALL_END), (TM_CUR, code_cur(), TM_CUR_END), (TM_RND, code_rnd(), TM_RND_END), (TM_TINT, code_tint(), TM_TINT_END),
             (TE_ANA, code_ana(), TE_ANA_END), (TM_NOINTRO, code_nointro(), TM_NOINTRO_END),
             (TM_FF, code_ff(), TM_FF_END), (TM_ST1, code_st1(), TM_ST1_END), (TE_ICON, code_icon(), TE_ICON_END))
    for a, c, lim in stubs:
        assert a + len(c) <= lim, (hex(a), len(c))
        free = b[off(a):off(lim)]
        assert not any(free) or free == struct.pack('<I', NC.BREAK) * (len(free) // 4), f"region {a:#x} not free"
        b[off(a):off(a) + len(c)] = c
    for s in MENU_SITES:
        assert struct.unpack_from('<I', b, off(s))[0] == jal(DISPATCH), hex(s)
        struct.pack_into('<I', b, off(s), jal(TM_MODE))
    assert struct.unpack_from('<II', b, off(CSI_SITE)) == (0x3C020041, 0xA0405BF8), "char select init site"
    struct.pack_into('<II', b, off(CSI_SITE), jal(TM_CSI), 0)
    assert struct.unpack_from('<I', b, off(SKIP_SITE))[0] == jal(SKIP_FN), "order skip site"
    struct.pack_into('<I', b, off(SKIP_SITE), jal(TM_SKIP))
    assert struct.unpack_from('<I', b, off(POST_SITE))[0] == jal(POST_FN), "auto order site"
    struct.pack_into('<I', b, off(POST_SITE), jal(TM_POST))
    assert struct.unpack_from('<II', b, off(CUR0_SITE)) == (0x96040004, 0xA204000D), "cursor start site"
    struct.pack_into('<II', b, off(CUR0_SITE), jal(TM_CUR0), 0)
    for s in MOVE_SITES:
        assert struct.unpack_from('<I', b, off(s))[0] == jal(MOVE_FN), hex(s)
        struct.pack_into('<I', b, off(s), jal(TM_MOVE))
    assert struct.unpack_from('<II', b, off(HIDE_SITE)) == (0x90630000, 0x30630001), "sprite visible test site"
    struct.pack_into('<II', b, off(HIDE_SITE), jal(TM_HIDE), 0x90630000)
    assert struct.unpack_from('<I', b, off(CUR_SITE))[0] == jal(DRAW_ENTRIES), "cursor draw site"
    struct.pack_into('<I', b, off(CUR_SITE), jal(TM_CUR))
    assert struct.unpack_from('<III', b, off(RND_SITE)) == (0x3222FFFF, 0x30422000, 0x1040002F), "random toggle site"
    struct.pack_into('<II', b, off(RND_SITE), jal(TM_RND), 0x32222000)       # jal TM_RND ; andi v0,s1,0x2000
    w = struct.unpack_from('<I', b, off(RND_BNEL))[0]
    assert w >> 26 == 0x15 and RND_BNEL + 4 + 4 * (w & 0xFFFF) == RND_SITE + 4, f"random bnel {w:#x}"
    struct.pack_into('<I', b, off(RND_BNEL), w - 1)
    assert struct.unpack_from('<II', b, off(SKIPIN_SITE)) == (0x02021025, 0x26310001), "intro skip site"
    struct.pack_into('<I', b, off(SKIPIN_SITE), jal(TM_NOINTRO))
    assert struct.unpack_from('<II', b, off(NOGO_SITE)) == (0x0080802D, 0x92240001), "READY GO site"
    struct.pack_into('<II', b, off(NOGO_SITE), jal(TM_NOGO), 0x0080802D)
    assert struct.unpack_from('<I', b, off(ST1_TAB))[0] == 0x17DF10, "team controller state 1"
    struct.pack_into('<I', b, off(ST1_TAB), TM_ST1)
    assert struct.unpack_from('<II', b, off(FF_SITE)) == (0x27BDFFA0, 0xFFBF0050), "anim start entry"
    struct.pack_into('<II', b, off(FF_SITE), 0x08000000 | (TM_FF >> 2), 0)
    assert struct.unpack_from('<II', b, off(TINT_SITE)) == (jal(QDRAW), 0x0200202D), "queue draw site"
    struct.pack_into('<I', b, off(TINT_SITE), jal(TM_TINT))
    e = off(SE_TAB + 8 * (ALL_SE & 0xFF))
    assert b[e:e + 2] == b'\xff\xff' and not any(b[e + 2:e + 5]), ("ALL_SE slot not free", b[e:e + 8].hex())
    b[e:e + 8] = struct.pack('<HBBBBBB', ALL_CLIP, 0, 0xC8, 0xFF, 0x1F, 0, 0)
    # QUICK RESET ukemi block: the base ISO (Mad Gear builder) may still have the old 6 frames, set ukemi_ps2.UK_QRSUP_FRAMES
    w = struct.unpack_from('<I', b, off(QRSUP_IMM))[0]
    assert w & 0xFFFF0000 == 0x240B0000, f"QUICK RESET ukemi block immediate {w:#x}"
    struct.pack_into('<I', b, off(QRSUP_IMM), 0x240B0000 | UK.UK_QRSUP_FRAMES)
    for a, w_old, w_new in FLIP_FIX:
        assert struct.unpack_from('<I', b, off(a))[0] == w_old, f"flip fix site {a:#x}"
        struct.pack_into('<I', b, off(a), w_new)
    return sum(len(c) for _, c, _ in stubs)


def patch_engine(b, off, chars):
    """b: bytearray of a Mad Gear ELF with patch_orderreset (TR_QT / TR_QR hooks).  chars: {file char name: trials}."""
    jal = lambda a: 0x0C000000 | (a >> 2)
    fr, qr, ga, tab, cm = code_frame(), code_qr(), code_ga(), tdir_table(chars), code_cmd()
    for a, c, lim in ((TE_FRAME, fr, TE_FRAME_END), (TE_QR, qr, TE_QR_END), (TE_GA, ga, TE_END), (TT, tab, TT_END), (TE_CMD, cm, TE_CMD_END)):
        assert a + len(c) <= lim, (hex(a), len(c))
        free = b[off(a):off(lim)]
        assert not any(free) or free == struct.pack('<I', NC.BREAK) * (len(free) // 4), f"region {a:#x} not free"
        b[off(a):off(a) + len(c)] = c
    assert not any(b[off(TS):off(TS) + 0x200]), "state region not zero"
    assert not any(b[off(BUF2):off(BUF2_END)]), "display buffer not zero"
    sites = [i for i in range(off(0x3A2D80), off(0x3B34B0), 4) if struct.unpack_from("<I", b, i)[0] == jal(M.TR_QT)]
    assert len(sites) == 1, sites
    struct.pack_into("<I", b, sites[0], jal(TE_FRAME))
    for s in M.QR_SITES:
        assert struct.unpack_from("<I", b, off(s))[0] == jal(M.TR_QR), hex(s)
        struct.pack_into("<I", b, off(s), jal(TE_QRS if s == QR_SELECT_SITE else TE_QR))
    qs = code_qrs()
    assert not any(b[off(TE_QRS):off(TE_QRS) + 0x80]) or b[off(TE_QRS):off(TE_QRS) + 0x80] == struct.pack('<I', NC.BREAK) * 0x20
    assert len(qs) <= 0x80
    b[off(TE_QRS):off(TE_QRS) + len(qs)] = qs
    for a in CMD_SITES:
        assert struct.unpack_from("<I", b, off(a))[0] == jal(CMD_CONSUME), hex(a)
        struct.pack_into("<I", b, off(a), jal(TE_CMD))
    j = lambda a: 0x08000000 | (a >> 2)
    assert struct.unpack_from("<I", b, off(M.SITE_GA))[0] == j(M.TR_GA), "practice start is not `j TR_GA`"
    struct.pack_into("<I", b, off(M.SITE_GA), j(TE_GA))
    assert TT + len(tab) <= TE_WIN, "trial tables reach TE_WIN"
    for a, c, lim in ((TE_WIN, code_win(), TE_WIN_END), (TE_DKEEP, code_dkeep(), TE_DKEEP_END)):
        assert a + len(c) <= lim, (hex(a), len(c))
        free = b[off(a):off(lim)]
        assert not any(free) or free == struct.pack('<I', NC.BREAK) * (len(free) // 4), f"region {a:#x} not free"
        b[off(a):off(a) + len(c)] = c
    assert struct.unpack_from("<II", b, off(DKEEP_SITE)) == (0xA1408AF0, 0xA1408AFC), "UK_QRX playback stop"
    struct.pack_into("<I", b, off(DKEEP_SITE), 0x08000000 | (TE_DKEEP >> 2))
    cd = clear_data()
    assert CL_DATA + len(cd) <= TT_END
    assert CL_DATA + len(cd) <= CL_BOX
    b[off(CL_DATA):off(CL_DATA) + len(cd)] = cd
    bd = box_data()
    b[off(CL_BOX):off(CL_BOX) + len(bd)] = bd
    gx = code_gfx()
    assert len(gx) <= TE_GFX_END - TE_GFX and b[off(TE_GFX):off(TE_GFX_END)] == struct.pack('<I', NC.BREAK) * 16, "TE_GFX region"
    b[off(TE_GFX):off(TE_GFX) + len(gx)] = gx
    bn = code_ban()
    assert len(bn) <= TE_BAN_END - TE_BAN, len(bn)
    free = b[off(TE_BAN):off(TE_BAN_END)]
    assert not any(free) or free == struct.pack('<I', NC.BREAK) * (len(free) // 4), "TE_BAN region not free"
    b[off(TE_BAN):off(TE_BAN) + len(bn)] = bn
    lk = code_lock()
    assert len(lk) <= TE_LOCK_END - TE_LOCK, len(lk)
    free = b[off(TE_LOCK):off(TE_LOCK_END)]
    assert not any(free) or free == struct.pack('<I', NC.BREAK) * (len(free) // 4), "TE_LOCK region not free"
    b[off(TE_LOCK):off(TE_LOCK) + len(lk)] = lk
    assert struct.unpack_from("<I", b, off(LOCK_SITE[0]))[0] == LOCK_SITE[1], "pad poll tail site"
    struct.pack_into("<I", b, off(LOCK_SITE[0]), jal(TE_LOCK))
    dm = code_demo()
    assert len(dm) <= TE_DEMO_END - TE_DEMO, len(dm)
    free = b[off(TE_DEMO):off(TE_DEMO_END)]
    assert not any(free) or free == struct.pack('<I', NC.BREAK) * (len(free) // 4), "TE_DEMO region not free"
    b[off(TE_DEMO):off(TE_DEMO) + len(dm)] = dm
    assert struct.unpack_from("<I", b, off(CMDK_SITE))[0] == jal(M.CE_CODE), "COMMAND key site is not `jal CE_CODE`"
    struct.pack_into("<I", b, off(CMDK_SITE), jal(TE_DEMO))
    # REPLAY label: the wrapper's glyph path starts right after its 5-word tracker test (checked here)
    assert b[off(RL_BODY) - 4:off(RL_BODY)] == bytes(4) and struct.unpack_from('<I', b, off(RL_BODY))[0] == 0x27BDFFD0, "RL_CODE layout"
    rl = code_rl()
    assert len(rl) <= TE_RL_END - TE_RL, len(rl)
    free = b[off(TE_RL):off(TE_RL_END)]
    assert not any(free) or free == struct.pack('<I', NC.BREAK) * (len(free) // 4), "TE_RL region not free"
    b[off(TE_RL):off(TE_RL) + len(rl)] = rl
    assert struct.unpack_from("<I", b, off(M.RL_SITE[0]))[0] == jal(M.RL_CODE), "REPLAY site is not `jal RL_CODE`"
    struct.pack_into("<I", b, off(M.RL_SITE[0]), jal(TE_RL))
    # QUICK RESET playback stop, ukemi suppress and the LDM leader check (GAUGE >= 3) are in the Mad Gear builder since 2026-12-03: the base ISO must have them
    assert struct.unpack_from("<I", b, off(QRC_SITE[0]))[0] == 0x08000000 | (UK.UK_QRX >> 2), "base ISO lacks the QRC hook (build it with the current builder)"
    assert struct.unpack_from("<I", b, off(LDM_SITE[0]))[0] == 0x08000000 | (UK.UK_LDM >> 2), "base ISO lacks the LDM hook (build it with the current builder)"
    sk = code_stk()
    assert len(sk) <= TE_STK_END - TE_STK, len(sk)
    free = b[off(TE_STK):off(TE_STK_END)]
    assert not any(free) or free == struct.pack('<I', NC.BREAK) * (len(free) // 4), "TE_STK region not free"
    b[off(TE_STK):off(TE_STK) + len(sk)] = sk
    assert struct.unpack_from("<I", b, off(STK_SITE[0]))[0] == STK_SITE[1], "stock cap site"
    struct.pack_into("<I", b, off(STK_SITE[0]), 0x08000000 | (TE_STK >> 2))
    return len(fr), len(tab)


def main():
    args = sys.argv[1:]
    names = None
    if '--char' in args:
        i = args.index('--char')
        names = args[i + 1].split(',')
        del args[i:i + 2]
    if '--record-all' in args:
        global RECORD_ALL
        RECORD_ALL = True
        args.remove('--record-all')
    if '--txt' in args:
        global TXT_DIR
        i = args.index('--txt')
        TXT_DIR = args[i + 1]
        del args[i:i + 2]
    src, dst = args
    chars = load_all(names)
    shutil.copyfile(src, dst)
    try:
        build(dst, chars)
        trials_label.patch_label(dst)       # main menu: NETWORK MATCH -> COMBO TRIALS
    except BaseException:
        os.remove(dst)          # never leave a half-patched ISO behind (an unpatched copy boots into the old NETWORK row)
        raise


def load_all(names=None):
    """{char name: trials}; names None = every trials/<Char>.txt with recordings"""
    if names is None:
        td = os.path.join(REPO, 'trials')
        names = [f[:-4] for f in sorted(os.listdir(td)) if f.endswith('.txt') and (RECORD_ALL or os.path.isdir(os.path.join(td, 'rec', f[:-4])))]
    chars = {}
    for n in names:
        tr = load_trials(n)
        if tr:
            chars[n] = tr
        else:
            print(f"  {n}: no recorded trials, left out")
    return chars


def patch_trials_elf(elf, off, chars):
    """all ELF changes of the trials mode (elf = bytearray of a finished Mad Gear SLPS_256.60), in place"""
    if struct.unpack_from('<I', elf, off(0x3432E8))[0] != 0:
        NC.patch_netcut(elf, off, trap=True)      # free the network library block first (break-filled)
    nf, nt = patch_engine(elf, off, chars)
    nm = patch_mode(elf, off)
    nm += patch_menu(elf, off)
    return nf, nt, nm


def build(dst, chars):
    with open(dst, "r+b") as f:
        lba, size = M.find_elf_in_iso(f)
        f.seek(lba * 2048)
        elf = bytearray(f.read(size))
        off = lambda v: v - M.ELF_BASE + M.ELF_OFF
        nf, nt, nm = patch_trials_elf(elf, off, chars)
        f.seek(lba * 2048)
        f.write(elf)
    trials_gfx.patch_ps(dst, elf, off, FRAME_TAB, CURSOR_UV)     # gold frame: white disc + roster portraits without outline
    trials_gfx.patch_icons(dst)                                  # CLEAR hint button icons (spec 30.4)
    desc = ', '.join(f"{n} {len(t)}" for n, t in chars.items())
    print(f"DONE {dst}: trials {desc}; TE_FRAME {nf:#x} bytes, TT {nt:#x} bytes, mode stubs {nm:#x} bytes")


if __name__ == "__main__":
    main()
