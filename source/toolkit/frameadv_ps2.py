"""KOF XI PS2 (JP): frame advantage display for PRACTICE (2026-11-24).

After every contact (hit, block, throw, trade) both sides' first "free" frame is measured; when both are free, each side shows its own
value under its own HP bar, as an extra line of the DMG/STUN block: "+3" blue, "-3" red, "+0" white (no suffix, ATG 2026-11-24).

The rule was found with a PINE recorder and input probes in PCSX2 (research scripts, not part of this repository):
* FREE = first frame after the contact in which the character is not busy.  That frame is the game's guard-only / buffer frame on
  every side (normals, rolls, hitstun, guard stun, getup; the first landing frame), so the difference gives the wiki convention.
* busy = attack (+0x490 & 3) | hit stop (+0x494 bit 27) | reaction (+0x494 bit 0: hit, throw, knockdown, getup) | guard stun (+0x530 0x400)
  | airborne (pose byte +0x27E == 2) | uninterruptible movement (+0x48C mask BUSY_48C: jump start, jump, backdash, rolls, shift).
* contact = rising edge of reaction or hit stop on either side; a contact within 3 frames of the window start belongs to it (the
  victim's hit stop starts one frame after the attacker's).  Air hits count like any other hit (the victim is busy while airborne,
  through the knockdown and the getup); DROP_AIR = True would hide them.
  A window without result after 600 frames is dropped.

Code at FA_CODE (zero run 0x3A2D72..0x3AB008 of the executable), state at FA_DATA.  The HUD wrapper calls fa_tick(side) once per
side and frame (it works only for side 0, both sides at once).  Frames are counted with an own counter (D_LAST), advanced by every
side-0 call: the HUD task does not run while the game is paused, the global tick 0x9BDA70 does (opening the practice menu during a
knockdown added the whole pause to the getup, up to +140; ATG 2026-11-24) and fa_draw(side, center x, y) after its last line.
"""

FA_CODE = 0x3A8000
FA_DRAW = 0x3A8400
FA_DATA = 0x3A9800            # 0x80 bytes
FA_DATA_SIZE = 0x80

TICK = 0x9BDA70               # global game tick: keeps running in the pause menu, NOT used (see D_LAST)
TEAM0 = 0x9BDB50
TEAM_STRIDE = 0x248
MODE_ADDR = 0x9E9780
PRINTER = 0x1788C0
CTX = 0x9BD538
GLYPHTAB = 0x363930

BUSY_48C = 0x20 | 0x80 | 0x100 | 0x400 | 0x400000 | 0x01000000 | 0x02000000 | 0x10000000 | 0x2000 | 0x4000
TIMEOUT = 600
SAME_CONTACT = 3
DROP_AIR = False             # True: air hits show nothing (first version); ATG 2026-11-24: count them, air hits often knock down

# name-entry glyph indices (NAME_ORDER in the builder)
G_PLUS, G_MINUS, G_F, G_SPACE = 54, 55, 5, 60
ADV, SPACE_ADV = 14, 8
GAP = 5                       # startup ends GAP px left of the centre, the advantage starts GAP px right of it
COL_PLUS = 0xFF50B4FF         # 0xAARRGGBB vertex colour of the printer (white glyphs are tinted): light blue
COL_MINUS = 0xFFFF4040        # red
COL_ZERO = 0xFFFFFFFF         # white

# FA_DATA layout (u32)
D_LAST, D_ACTIVE, D_T0, D_AIR = 0x00, 0x04, 0x08, 0x0C    # D_LAST = own frame counter (HUD task frames)
D_SIDE = 0x10                 # + side * 0x20
S_PREACT, S_PREHS, S_PREAIR, S_FREE, S_VAL, S_VALID, S_BUSY, S_REACT = 0, 4, 8, 0xC, 0x10, 0x14, 0x18, 0x1C
D_HS = 0x50                   # + side * 8: hit stop now, +4 airborne now


def hi_lo(v):
    lo = v & 0xFFFF
    hi = (v >> 16) + (1 if lo & 0x8000 else 0)
    return hi & 0xFFFF, lo


def sx(v):
    return v - 0x10000 if v & 0x8000 else v


def tick_source(practice_flag):
    m_hi, m_lo = hi_lo(MODE_ADDR)
    f_hi, f_lo = hi_lo(practice_flag)
    d_hi, d_lo = hi_lo(FA_DATA)
    t_hi, t_lo = hi_lo(TEAM0)
    b_hi, b_lo = hi_lo(BUSY_48C)
    s = [f"""
    bnez $a0, fa_ret0
    nop
    lui $t0, {m_hi:#x}
    lbu $t1, {sx(m_lo)}($t0)
    addiu $t2, $zero, 8
    bne $t1, $t2, fa_ret0
    nop
    lui $t0, {f_hi:#x}
    lw $t1, {sx(f_lo)}($t0)
    beqz $t1, fa_ret0
    nop
    lui $t8, {d_hi:#x}
    addiu $t8, $t8, {sx(d_lo)}
    lw $t9, {D_LAST}($t8)
    addiu $t9, $t9, 1
    sw $t9, {D_LAST}($t8)
"""]
    # per side state (unrolled)
    for side in (0, 1):
        sd = D_SIDE + side * 0x20
        s.append(f"""
    lui $t0, {t_hi:#x}
    addiu $t0, $t0, {sx(t_lo) + side * TEAM_STRIDE}
    lbu $t1, 3($t0)
    sll $t1, $t1, 2
    addu $t1, $t0, $t1
    lw $t1, 0x78($t1)
    beqz $t1, fa_ret0
    nop
    lw $t1, 0x10($t1)
    beqz $t1, fa_ret0
    nop
    lw $t2, 0x494($t1)
    srl $t3, $t2, 27
    andi $t3, $t3, 1
    sw $t3, {D_HS + side * 8}($t8)
    andi $t4, $t2, 1
    lw $t5, 0x530($t1)
    srl $t5, $t5, 10
    andi $t5, $t5, 1
    or $t4, $t4, $t5
    sw $t4, {sd + S_REACT}($t8)
    lbu $t5, 0x27E($t1)
    andi $t5, $t5, 0xF
    addiu $t6, $zero, 2
    xor $t5, $t5, $t6
    sltiu $t5, $t5, 1
    sw $t5, {D_HS + side * 8 + 4}($t8)
    lw $t6, 0x490($t1)
    andi $t6, $t6, 3
    or $t6, $t6, $t3
    or $t6, $t6, $t4
    or $t6, $t6, $t5
    lw $t7, 0x48C($t1)
    lui $t2, {b_hi:#x}
    ori $t2, $t2, {b_lo:#x}
    and $t7, $t7, $t2
    or $t6, $t6, $t7
    sw $t6, {sd + S_BUSY}($t8)
""")
    # contact detection
    s.append("    addu $t7, $zero, $zero\n")
    for side in (0, 1):
        sd = D_SIDE + side * 0x20
        s.append(f"""
    lw $t1, {sd + S_REACT}($t8)
    lw $t2, {sd + S_PREACT}($t8)
    sltu $t3, $t2, $t1
    or $t7, $t7, $t3
    lw $t1, {D_HS + side * 8}($t8)
    lw $t2, {sd + S_PREHS}($t8)
    sltu $t3, $t2, $t1
    or $t7, $t7, $t3
""")
    s0 = D_SIDE
    s1 = D_SIDE + 0x20
    if DROP_AIR:
        AIR_CODE = f"""
    lw $t1, {s0 + S_REACT}($t8)
    lw $t2, {s0 + S_PREAIR}($t8)
    and $t1, $t1, $t2
    lw $t3, {s1 + S_REACT}($t8)
    lw $t4, {s1 + S_PREAIR}($t8)
    and $t3, $t3, $t4
    or $t1, $t1, $t3
    sw $t1, {D_AIR}($t8)"""
    else:
        AIR_CODE = f"    sw $zero, {D_AIR}($t8)"
    s.append(f"""
    beqz $t7, fa_nocontact
    nop
    lw $t1, {D_ACTIVE}($t8)
    beqz $t1, fa_start
    nop
    lw $t1, {D_T0}($t8)
    subu $t1, $t9, $t1
    sltiu $t1, $t1, {SAME_CONTACT + 1}
    bnez $t1, fa_nocontact
    nop
fa_start:
    addiu $t1, $zero, 1
    sw $t1, {D_ACTIVE}($t8)
    sw $t9, {D_T0}($t8)
    sw $zero, {s0 + S_FREE}($t8)
    sw $zero, {s1 + S_FREE}($t8)
{AIR_CODE}
fa_nocontact:
    lw $t1, {D_ACTIVE}($t8)
    beqz $t1, fa_prev
    nop
""")
    for side in (0, 1):
        sd = D_SIDE + side * 0x20
        s.append(f"""
    lw $t1, {sd + S_FREE}($t8)
    bnez $t1, fa_f{side}
    nop
    lw $t1, {sd + S_BUSY}($t8)
    bnez $t1, fa_f{side}
    nop
    sw $t9, {sd + S_FREE}($t8)
fa_f{side}:
""")
    s.append(f"""
    lw $t1, {s0 + S_FREE}($t8)
    lw $t2, {s1 + S_FREE}($t8)
    beqz $t1, fa_timeout
    nop
    beqz $t2, fa_timeout
    nop
    sw $zero, {D_ACTIVE}($t8)
    lw $t3, {D_AIR}($t8)
    beqz $t3, fa_result
    nop
    sw $zero, {s0 + S_VALID}($t8)
    sw $zero, {s1 + S_VALID}($t8)
    b fa_prev
    nop
fa_result:
    subu $t3, $t2, $t1
    sw $t3, {s0 + S_VAL}($t8)
    subu $t4, $zero, $t3
    sw $t4, {s1 + S_VAL}($t8)
    addiu $t5, $zero, 1
    sw $t5, {s0 + S_VALID}($t8)
    sw $t5, {s1 + S_VALID}($t8)
    b fa_prev
    nop
fa_timeout:
    lw $t1, {D_T0}($t8)
    subu $t1, $t9, $t1
    sltiu $t1, $t1, {TIMEOUT + 1}
    bnez $t1, fa_prev
    nop
    sw $zero, {D_ACTIVE}($t8)
fa_prev:
""")
    for side in (0, 1):
        sd = D_SIDE + side * 0x20
        s.append(f"""
    lw $t1, {sd + S_REACT}($t8)
    sw $t1, {sd + S_PREACT}($t8)
    lw $t1, {D_HS + side * 8}($t8)
    sw $t1, {sd + S_PREHS}($t8)
    lw $t1, {D_HS + side * 8 + 4}($t8)
    sw $t1, {sd + S_PREAIR}($t8)
""")
    s.append(f"""
    j {SU_CODE:#x}
    nop
fa_ret0:
    jr $ra
    nop
""")
    return "".join(s)


# ---------------------------------------------------------------------------------------------------------------------------
# Startup display (2026-11-27, found with PINE recordings of Oswald and Kyo, all values equal to the wiki S column):
# * a move starts when the attack bits +0x490 & 3 rise, or when the action changes during an attack whose active frame was already
#   seen AND a button was pressed AFTER that active frame (cancel / chain / follow-up input; 214A(1) > 214A(2), throw 97 > 177,
#   super 218 > 216 > 220 and Clark's command grab slam run on by themselves and are not new moves; the wiki counts 214A(2)
#   "after the first hit").  test1 cleared the press only at the move start: the throw / super input itself or a held button
#   then made the automatic follow-up action a new move (ATG 2026-11-27: throws and 2363214A showed their value for one frame,
#   then 0; Clark's slam showed 1).
# * the counter advances on every frame of the move except hit stop (+0x494 bit 27) and the own super freeze (team +0x10 bit
#   0x40000, set on F1-F27 of the 28F freeze; the wiki counts F1 and the frames after the freeze).
# * startup = counter on the first frame with an attack box (same box rule as GA_LA: ids 0x20-0x60, 0x6E-0x7F in slots 0-3 of
#   +0x314 masked by +0x39E), or on the first new attack box of one of the side's projectiles (team +0x100 list, obj +0x10 has
#   the same box layout), or on the throw box (slot 4, +0x39E bit 0x10) that throws and command grabs have on the frame they
#   connect (normal throw 1, Kyo LDM 1 on F28 of the freeze).  test1 also had a fallback "opponent reaction rises -> counter - 1";
#   removed, it produced the 0 values together with the press bug.
# * the throw box on counter 1 counts only if the throw follows on the next frame (attacker action changes or +0x494 bit 24):
#   4 / 6 + C / D show it for one frame as a throw check although nothing is thrown (Ash showed 1F, ATG 2026-12-04).
# * a move that ends without an active frame keeps counting while the side has a projectile object (Oswald 623P cards hit after
#   he recovered; ATG 2026-11-27), until its box appears, a new move starts, the side is hit or PROJ_WAIT frames pass.
# * nothing is measured while the side itself is in a reaction (hit, thrown).
SU_CODE = 0x3B2800            # zero run 0x3B27AC..0x3B2E00 (UKEMI data starts at 0x3B2E00)
SU_DATA = 0x3ACE00
SU_STRIDE = 0x30
SU_DATA_SIZE = 2 * SU_STRIDE
SU_END = 0x3B2E00             # code limit (SU_DATA moved to 0x3ACE00 when the code outgrew it, 2026-12-04)
PAD_EDGE = 0x9BEA24           # + port * 0xC: pressed edge; the code reads the HELD word at -4 (0x8000 Square .. 0x0100 L2: all
                              # buttons = 0xFF00) and builds its own one-frame edge with U_HELD
PROJ_LIST = 0x100             # team + 0x100: projectile objects (8 slots used)
PROJ_SLOTS = 8
U_ON, U_CNT, U_SEEN, U_VAL, U_VALID, U_P490, U_PACT, U_PRESS, U_HELD, U_PPREV, U_ANYP, U_THR = range(0, 0x30, 4)
PROJ_WAIT = 300               # a move that ends before its active frame keeps counting while one of its projectile objects exists
                              # (Oswald 623P: he recovers before the cards hit, wiki 58/63), up to PROJ_WAIT frames


def su_source():
    m_hi, m_lo = hi_lo(MODE_ADDR)
    d_hi, d_lo = hi_lo(SU_DATA)
    t_hi, t_lo = hi_lo(TEAM0)
    s = [f"""
    daddu $v1, $ra, $zero
    lui $t8, {d_hi:#x}
    addiu $t8, $t8, {sx(d_lo)}
"""]
    for side in (0, 1):
        s.append(f"""
    lui $t0, {t_hi:#x}
    addiu $t0, $t0, {sx(t_lo) + side * TEAM_STRIDE}
    lbu $t1, 3($t0)
    sll $t1, $t1, 2
    addu $t1, $t0, $t1
    lw $t1, 0x78($t1)
    beqz $t1, su_ret
    nop
    lw $a{side}, 0x10($t1)
    beqz $a{side}, su_ret
    nop
""")
    for side in (0, 1):
        c, o = f"$a{side}", f"$a{1 - side}"
        sd = side * SU_STRIDE
        e_hi, e_lo = hi_lo(PAD_EDGE + side * 0xC)
        s.append(f"""
    lui $t9, {t_hi:#x}
    addiu $t9, $t9, {sx(t_lo) + side * TEAM_STRIDE}
    lw $t1, 0x490({c})
    andi $t1, $t1, 3
    lhu $t2, 0xEC({c})
    lw $t3, 0x494({c})
    lui $t4, {e_hi:#x}
    lw $t4, {sx(e_lo) - 4}($t4)
    andi $t4, $t4, 0xFF00
    lw $t5, {sd + U_HELD}($t8)
    sw $t4, {sd + U_HELD}($t8)
    nor $t5, $t5, $zero
    and $t4, $t4, $t5
    beqz $t4, su_np{side}
    nop
    addiu $t4, $zero, 1
    sw $t4, {sd + U_PRESS}($t8)
su_np{side}:
    addu $a3, $zero, $zero
    sw $zero, {sd + U_ANYP}($t8)
    addiu $t0, $t9, {PROJ_LIST}
    addiu $t5, $zero, {PROJ_SLOTS}
su_pl{side}:
    lw $a2, 0($t0)
    lui $t7, 0x10
    sltu $t6, $a2, $t7
    bnez $t6, su_pn{side}
    lui $t7, 0x200
    sltu $t6, $a2, $t7
    beqz $t6, su_pn{side}
    nop
    lw $a2, 0x10($a2)
    lui $t7, 0x10
    sltu $t6, $a2, $t7
    bnez $t6, su_pn{side}
    lui $t7, 0x200
    sltu $t6, $a2, $t7
    beqz $t6, su_pn{side}
    addiu $t6, $zero, 1
    sw $t6, {sd + U_ANYP}($t8)
    bal su_box
    nop
    or $a3, $a3, $v0
su_pn{side}:
    addiu $t5, $t5, -1
    bnez $t5, su_pl{side}
    addiu $t0, $t0, 4
    beqz $t1, su_nonew{side}
    nop
    lw $t5, {sd + U_P490}($t8)
    beqz $t5, su_new{side}
    nop
    lw $t5, {sd + U_PACT}($t8)
    beq $t5, $t2, su_nonew{side}
    nop
    lw $t5, {sd + U_SEEN}($t8)
    beqz $t5, su_nonew{side}
    nop
    lw $t5, {sd + U_PRESS}($t8)
    beqz $t5, su_nonew{side}
    nop
su_new{side}:
    addiu $t5, $zero, 1
    sw $t5, {sd + U_ON}($t8)
    sw $zero, {sd + U_CNT}($t8)
    sw $zero, {sd + U_SEEN}($t8)
    sw $zero, {sd + U_PRESS}($t8)
    sw $zero, {sd + U_THR}($t8)
su_nonew{side}:
    lw $t5, {sd + U_ON}($t8)
    beqz $t5, su_end{side}
    nop
    andi $t6, $t3, 1
    bnez $t6, su_off{side}
    nop
    srl $t6, $t3, 27
    andi $t6, $t6, 1
    bnez $t6, su_nocnt{side}
    nop
    lw $t6, 0x10($t9)
    lui $t7, 4
    and $t6, $t6, $t7
    bnez $t6, su_nocnt{side}
    nop
    lw $t6, {sd + U_CNT}($t8)
    addiu $t6, $t6, 1
    sw $t6, {sd + U_CNT}($t8)
su_nocnt{side}:
    lw $t6, {sd + U_SEEN}($t8)
    bnez $t6, su_chk{side}
    nop
    lw $t6, {sd + U_THR}($t8)
    beqz $t6, su_nothr{side}
    nop
    sw $zero, {sd + U_THR}($t8)
    srl $t6, $t3, 24
    andi $t6, $t6, 1
    bnez $t6, su_thit{side}
    nop
    lw $t6, {sd + U_PACT}($t8)
    nop
    beq $t6, $t2, su_nothr{side}
    nop
su_thit{side}:
    addiu $t7, $zero, 1
    sw $t7, {sd + U_VAL}($t8)
    sw $t7, {sd + U_VALID}($t8)
    sw $t7, {sd + U_SEEN}($t8)
    sw $zero, {sd + U_PRESS}($t8)
    b su_chk{side}
    nop
su_nothr{side}:
    daddu $a2, {c}, $zero
    bal su_box
    nop
    beqz $v0, su_nobox{side}
    nop
    sltiu $t6, $v0, 2
    bnez $t6, su_lat{side}
    nop
    lw $t6, {sd + U_CNT}($t8)
    addiu $t7, $zero, 1
    bne $t6, $t7, su_lat{side}
    nop
    sw $t7, {sd + U_THR}($t8)
    b su_chk{side}
    nop
su_nobox{side}:
    lw $t6, {sd + U_PPREV}($t8)
    sltu $t6, $t6, $a3
    beqz $t6, su_chk{side}
    nop
su_lat{side}:
    lw $t6, {sd + U_CNT}($t8)
    sw $t6, {sd + U_VAL}($t8)
    addiu $t7, $zero, 1
    sw $t7, {sd + U_VALID}($t8)
    sw $t7, {sd + U_SEEN}($t8)
    sw $zero, {sd + U_PRESS}($t8)
su_chk{side}:
    bnez $t1, su_end{side}
    nop
    lw $t6, {sd + U_SEEN}($t8)
    bnez $t6, su_off{side}
    nop
    lw $t6, {sd + U_ANYP}($t8)
    beqz $t6, su_off{side}
    nop
    lw $t6, {sd + U_CNT}($t8)
    sltiu $t6, $t6, {PROJ_WAIT}
    bnez $t6, su_end{side}
    nop
su_off{side}:
    sw $zero, {sd + U_ON}($t8)
su_end{side}:
    sw $t1, {sd + U_P490}($t8)
    sw $t2, {sd + U_PACT}($t8)
    sw $a3, {sd + U_PPREV}($t8)
""")
    s.append("""
su_ret:
    jr $v1
    nop
su_box:
    lbu $t4, 0x39E($a2)
""")
    for k in range(4):
        s.append(f"""
    andi $t7, $t4, {1 << k}
    beqz $t7, su_bn{k}
    lbu $t7, {0x314 + k * 10 + 4}($a2)
    addiu $t6, $t7, -0x20
    sltiu $t6, $t6, 0x41
    bnez $t6, su_byes
    addiu $t6, $t7, -0x6E
    sltiu $t6, $t6, 0x12
    bnez $t6, su_byes
    nop
su_bn{k}:
""")
    # slot 4 = throw box (normal throw id 2 on throw F1, Kyo LDM id 5 on F28 of the freeze; only present when the grab connects)
    s.append("""
    andi $t7, $t4, 0x10
    bnez $t7, su_bthr
    nop
    jr $ra
    addu $v0, $zero, $zero
su_byes:
    jr $ra
    addiu $v0, $zero, 1
su_bthr:
    jr $ra
    addiu $v0, $zero, 2
""")
    return "".join(s)


def draw_source():
    """fa_draw(a0 = side, a1 = center x, a2 y): startup 'NF' in white, right-aligned left of center x (SU_DATA), then the frame
    advantage '+N' / '-N' / '+0' with colour, left-aligned right of center x (FA_DATA).  Each part only while it has a result."""
    d_hi, d_lo = hi_lo(FA_DATA)
    u_hi, u_lo = hi_lo(SU_DATA)
    g_hi, g_lo = hi_lo(GLYPHTAB)
    c_hi, c_lo = hi_lo(CTX)
    p_hi, p_lo = hi_lo(COL_PLUS)
    n_hi, n_lo = hi_lo(COL_MINUS)

    def number(tag):
        """$t6 = value >= 0: appends up to 3 digits at $t5 (clamped to 999)."""
        def digit(reg, t):
            return f"""
    addiu $t4, $zero, 35
    beqz {reg}, dz{t}
    nop
    addiu $t4, {reg}, 25
dz{t}:
    sb $t4, 0($t5)
    addiu $t5, $t5, 1
"""
        return f"""
    sltiu $t4, $t6, 1000
    bnez $t4, fo{tag}
    nop
    addiu $t6, $zero, 999
fo{tag}:
    addu $t7, $zero, $zero
fh{tag}:
    sltiu $t4, $t6, 100
    bnez $t4, fhd{tag}
    nop
    addiu $t6, $t6, -100
    addiu $t7, $t7, 1
    b fh{tag}
    nop
fhd{tag}:
    addu $t9, $zero, $zero
ft{tag}:
    sltiu $t4, $t6, 10
    bnez $t4, ftd{tag}
    nop
    addiu $t6, $t6, -10
    addiu $t9, $t9, 1
    b ft{tag}
    nop
ftd{tag}:
    beqz $t7, fnh{tag}
    nop
{digit('$t7', 'h' + tag)}
    b fdt{tag}
    nop
fnh{tag}:
    beqz $t9, fdo{tag}
    nop
fdt{tag}:
{digit('$t9', 't' + tag)}
fdo{tag}:
{digit('$t6', 'o' + tag)}
    addiu $t4, $zero, 255
    sb $t4, 0($t5)
"""
    return f"""
    addiu $sp, $sp, -0x70
    sd $ra, 0x68($sp)
    sd $s0, 0x60($sp)
    sd $s1, 0x58($sp)
    sd $s2, 0x50($sp)
    sd $s3, 0x48($sp)
    sd $s4, 0x40($sp)
    sd $s5, 0x38($sp)
    daddu $s4, $a1, $zero
    daddu $s2, $a2, $zero
    daddu $s5, $a0, $zero
    lui $t8, {u_hi:#x}
    addiu $t8, $t8, {sx(u_lo)}
    addiu $t0, $zero, {SU_STRIDE}
    mult $t0, $a0
    mflo $t0
    addu $t8, $t8, $t0
    lw $t0, {U_VALID}($t8)
    beqz $t0, fd_fa
    nop
    lw $t6, {U_VAL}($t8)
    bgez $t6, fd_su_pos
    nop
    addu $t6, $zero, $zero
fd_su_pos:
    addiu $t5, $sp, 0
{number('s')}
    addiu $t4, $zero, {G_F}
    sb $t4, 0($t5)
    addiu $t4, $zero, 255
    sb $t4, 1($t5)
    addiu $t5, $t5, 1
    addiu $t0, $sp, 0
    subu $t0, $t5, $t0
    addiu $t1, $zero, {ADV}
    mult $t0, $t1
    mflo $t0
    subu $s1, $s4, $t0
    addiu $s1, $s1, -{GAP}
    addiu $s3, $zero, -1
    bal fd_put
    nop
fd_fa:
    lui $t8, {d_hi:#x}
    addiu $t8, $t8, {sx(d_lo)}
    sll $t0, $s5, 5
    addu $t8, $t8, $t0
    lw $t0, {D_SIDE + S_VALID}($t8)
    beqz $t0, fd_end
    nop
    lw $t6, {D_SIDE + S_VAL}($t8)
    addiu $s3, $zero, -1
    addiu $t5, $sp, 0
    beqz $t6, fd_zero
    nop
    bgtz $t6, fd_pos
    nop
    lui $s3, {n_hi:#x}
    ori $s3, $s3, {n_lo:#x}
    addiu $t4, $zero, {G_MINUS}
    sb $t4, 0($t5)
    addiu $t5, $t5, 1
    subu $t6, $zero, $t6
    b fd_abs
    nop
fd_zero:
    addiu $t4, $zero, {G_PLUS}
    sb $t4, 0($t5)
    addiu $t5, $t5, 1
    b fd_abs
    nop
fd_pos:
    lui $s3, {p_hi:#x}
    ori $s3, $s3, {p_lo:#x}
    addiu $t4, $zero, {G_PLUS}
    sb $t4, 0($t5)
    addiu $t5, $t5, 1
fd_abs:
{number('a')}
    addiu $s1, $s4, {GAP}
    bal fd_put
    nop
fd_end:
    ld $ra, 0x68($sp)
    ld $s0, 0x60($sp)
    ld $s1, 0x58($sp)
    ld $s2, 0x50($sp)
    ld $s3, 0x48($sp)
    ld $s4, 0x40($sp)
    ld $s5, 0x38($sp)
    jr $ra
    addiu $sp, $sp, 0x70

# fd_put: draws the glyph string at 0($sp) (255-terminated) from x = $s1, y = $s2, colour $s3; keeps its return address at 0x30($sp)
fd_put:
    sd $ra, 0x30($sp)
    addiu $s0, $sp, 0
fd_dl:
    lbu $t4, 0($s0)
    addiu $t2, $zero, 255
    beq $t4, $t2, fd_pr
    nop
    sll $t4, $t4, 3
    lui $t0, {g_hi:#x}
    addiu $t0, $t0, {sx(g_lo)}
    addu $a0, $t0, $t4
    lui $a1, {c_hi:#x}
    addiu $a1, $a1, {sx(c_lo)}
    daddu $a2, $zero, $zero
    addiu $a3, $zero, 1
    daddu $t0, $s3, $zero
    daddu $t1, $zero, $zero
    mtc1 $s1, $f0
    cvt.s.w $f12, $f0
    mtc1 $s2, $f1
    cvt.s.w $f13, $f1
    lui $t2, 0x4188
    mtc1 $t2, $f14
    lui $t2, 0x4400
    mtc1 $t2, $f15
    jal {PRINTER:#x}
    nop
    addiu $s1, $s1, {ADV}
    addiu $s0, $s0, 1
    b fd_dl
    nop
fd_pr:
    ld $ra, 0x30($sp)
    jr $ra
    nop
"""
