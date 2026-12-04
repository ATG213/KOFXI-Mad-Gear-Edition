"""Parser for the trials text files (trials/<Char>.txt), format: docs/ps2-trials-mode.md section 3.

  python -I trials_parse.py ..\\..\\trials\\Oswald.txt            summary per trial (what the parser understood)
  python -I trials_parse.py ..\\..\\trials\\Oswald.txt --json OUT  full structure as JSON

File:
  <char>, <char>, <char>         team in order (first line), first = point at the start; "L " before a name marks the leader
  <line without ':'>             group header (e.g. "Advanced")
  name: <title>                  starts a trial
  id: <1-64>                     fixed trial id (cleared trials are saved by id: keep it when the trial is edited or moved,
                                 a new id makes it count as a new trial; never reuse an id)
  retired: <id>, <id>            ids of deleted trials (the build refuses to reuse them)
  VS <dummy>[, start <Char>][, standing|crouching|jumping up|fjump1-3|...][, guarding|s-shift on|...][, s-kick|...][, counter on]
     [, mid|corner|<char> cornered|Player <x>x <Dummy> <x>x]   (dummy settings: STANCE / GUARD / ATTACK tables)
  steps: <notation>

Step tokens (in order):
  move     {'n': notation shown, 'jump': bool, 'close': bool, 'miss': bool, 'hits': [n, ...], 'charge': '[4]' or '',
            'followup': True when it follows the previous move with '-' (236A-6D)}
  link / cancel           ',' / '>'
  shift    {'v': 'A+C' | 'B+D'}
  dc       dream cancel ('DC')
  hint     words shown only (walk, walk back, run, delay, Crossup, mash P (takes the button), ...)
  comment  free text in parentheses that is no modifier ('(dream cancel)')
Checked by the engine: move (hit, or start without hit for miss), shift. Hints, comments, separators are display only.
Move and shift tokens carry 's' / 'e': their span in the steps text (the display colours the glyphs of a done step).
"""
import argparse
import json
import re
import sys

MAX_ID = 64                 # 8 bytes of cleared bits per char in the save (docs/ps2-trials-mode.md section 29)

MOVE_RE = re.compile(r"""
    (?P<charge>\[[1-9]\],?)?          # [4], charge (part of the motion)
    (?P<jump>j\.)?
    (?P<motion>(?:[1-9]|\[[1-9]\])*)   # [6] inside a motion = that direction held (4123[6]P, 2[8]D, 236321[4]E)
    (?P<btn>[ABCDEPK]+(?:\+[ABCDE])*)   # P = A or C, K = B or D (either button counts); C+E = buttons together
    (?![A-Za-z])
""", re.X)
MOTION_RE = re.compile(r"(?P<jump>j\.)?(?P<motion>(?:[1-9]|\[[1-9]\])+)(?![A-Za-z0-9\[])")   # motion without a button (spec 26)
MOD_RE = re.compile(r"\((\d+|c|f|miss|whiff)\)")     # (whiff) = (miss)
SHIFT_RE = re.compile(r"(A\+C|B\+D)(?![A-Za-z])")
WORD_RE = re.compile(r"[A-Za-z']+")
POS_XY_RE = re.compile(r"(?:player|p1|1p)\s+(\d+)x\s+(\S+)\s+(\d+)x", re.I)   # "Player 1299x Kyo 1476x", "P1 1348x P2 1504x", "1P .. 2P .."


# practice dummy settings (menu values, spec 26)
STANCE = {'standing': 'standing', 'stand': 'standing', 'crouching': 'crouching', 'crouch': 'crouching',
          'jumping': 'jumping', 'jumping up': 'jumping', 'jump': 'jumping', 'bjump': 'bjump', 'run': 'run', 'bstep': 'bstep'}
GUARD = {'guarding': 1, 'guard': 1, 'guard on': 1, '1hit-guard': 2, 'crash': 3, 'f-gc': 5, 'b-gc': 6, 's-shift': 7, 's-shift on': 7,
         'recovery': 8}
ATTACK = {'l-punch': 1, 's-punch': 2, 'l-kick': 3, 's-kick': 4, 'throw': 5, 'n-shift': 6}


class ParseError(Exception):
    pass


def tokenize(steps):
    toks = []
    follow = None               # position of a pending '-' (follow-up)
    i, n = 0, len(steps)
    while i < n:
        c = steps[i]
        if c.isspace():
            i += 1
            continue
        if c in ",>":
            toks.append({'t': 'link' if c == ',' else 'cancel'})
            i += 1
            continue
        if c == '-' and toks:
            nxt = steps[i + 1:].lstrip()[:1]
            if toks[-1]['t'] in ('move', 'motion') or not (steps[i - 1].isalpha() and nxt.isalpha()):
                follow = i              # follow-up: the next move (hints may come between: 214B-delay 6B, >delay -6D)
            else:
                toks[-1]['v'] += '-'    # a dash inside a hint word
            i += 1
            continue
        m = SHIFT_RE.match(steps, i)
        if m:
            toks.append({'t': 'shift', 'v': m.group(1), 's': i, 'e': m.end()})
            i = m.end()
            continue
        if c == '(':
            j = steps.find(')', i)
            if j < 0:
                raise ParseError(f"unclosed '(' at {steps[i:i + 12]!r}")
            toks.append({'t': 'comment', 'v': steps[i + 1:j].strip()})
            i = j + 1
            continue
        m = re.compile(r"GCE(?![A-Za-z])").match(steps, i)
        if m:                                     # guard cancel blowback (E while blocking): a move the engine checks (Kim trial 8)
            toks.append({'t': 'move', 'n': 'GCE', 'jump': False, 'close': False, 'miss': False, 'hits': [], 'charge': '',
                         'followup': False, 's': i, 'e': m.end()})
            i = m.end()
            continue
        if steps.startswith('DC', i) and not steps[i + 2:i + 3].isalpha():
            toks.append({'t': 'dc'})
            i += 2
            continue
        m = MOVE_RE.match(steps, i)
        if m and (m.group('motion') or m.group('jump') or m.group('charge') or i == 0 or not steps[i - 1].isalpha()):
            mv = move_token(m)
            mv['s'] = follow if follow is not None else i
            if follow is not None:
                mv['followup'] = True
                follow = None
            i = modifiers(steps, m.end(), mv)
            mv['e'] = i
            if not m.group('motion') and not m.group('jump') and not m.group('charge'):
                attach_motion(toks, mv)
            toks.append(mv)
            continue
        m = MOTION_RE.match(steps, i)
        if m:
            toks.append({'t': 'motion', 'v': m.group(0), 'jump': bool(m.group('jump')), 's': i, 'e': m.end(),
                         'followup': follow is not None})
            follow = None
            i = m.end()
            continue
        m = WORD_RE.match(steps, i)
        if m:
            w = m.group(0)
            i0, i = i, m.end()
            if w.lower() == 'mash':               # "mash P": the button belongs to the hint (display only, not a move)
                mb = re.compile(r"\s*([ABCDPK]+)(?![A-Za-z])").match(steps, i)
                if mb:
                    w += ' ' + mb.group(1)
                    i = mb.end()
            if w.lower().startswith('mash '):
                toks.append({'t': 'hint', 'v': w, 's': i0, 'e': i})   # span: the display colours it with its move
            elif toks and toks[-1]['t'] == 'hint' and 's' not in toks[-1]:
                toks[-1]['v'] += ' ' + w          # "walk back"
            else:
                toks.append({'t': 'hint', 'v': w})
            continue
        raise ParseError(f"cannot read {steps[i:i + 12]!r}")
    if follow is not None:
        raise ParseError("'-' without a follow-up move at the end")
    return toks


def attach_motion(toks, mv):
    """A bare button after motions without a button (41236,41236 delay E; 236321[4],E): the motions are part of this move.  Its name
    gets the last motion (41236E: what the input check looks for before the button), its span starts at the first motion."""
    k = len(toks)
    while k and (toks[k - 1]['t'] in ('motion', 'link', 'cancel', 'comment') or toks[k - 1]['t'] == 'hint' and 's' not in toks[k - 1]):
        k -= 1
    mot = [t for t in toks[k:] if t['t'] == 'motion']
    if not mot:
        return
    last = mot[-1]
    mv['n'] = ('j.' if last['jump'] else '') + re.sub(r'[\[\]]', '', last['v'].removeprefix('j.')) + mv['n'][1:]
    mv['jump'] = last['jump']
    mv['s'] = mot[0]['s']
    mv['followup'] = mv['followup'] or mot[0]['followup']
    for t in mot:
        t['part'] = True        # display only, coloured with the move


def move_token(m):
    motion = re.sub(r'[\[\]]', '', m.group('motion') or '')     # held direction marks only matter for the display
    shown = ('j.' if m.group('jump') else '') + (motion if motion not in ('', '5') or not m.group('jump') else '') + m.group('btn')
    if not motion and not m.group('jump'):
        shown = '5' + m.group('btn')            # bare "D" = 5D
    return {'t': 'move', 'n': shown, 'jump': bool(m.group('jump')), 'close': False, 'miss': False, 'hits': [],
            'charge': (m.group('charge') or '').rstrip(','), 'followup': False}


def modifiers(s, i, mv):
    while True:
        m = MOD_RE.match(s, i)
        if not m:
            return i
        v = m.group(1)
        if v == 'c':
            mv['close'] = True
        elif v == 'f':
            mv['far'] = True
        elif v in ('miss', 'whiff'):
            mv['miss'] = True
        else:
            mv['hits'].append(int(v))
        i = m.end()


def parse_vs(rest):
    # "P1 376x, P2 668x" (comma between the two positions) is joined back into one position part
    rest = re.sub(r"(\d+x)\s*,\s*(?=\S+\s+\d+x)", r"\1 ", rest)
    parts = [p.strip() for p in rest.split(',')]
    vs = {'dummy': parts[0], 'stance': 'standing', 'pos': 'mid', 'x': None}
    for p in parts[1:]:
        pl = p.lower()
        if pl in STANCE:
            vs['stance'] = STANCE[pl]           # practice ACTION (JUMP = straight up, FJUMP1-3 = jump every 128 frames)
        elif re.fullmatch(r"f-?jump-?[123]", pl):
            vs['stance'] = 'fjump' + pl[-1]     # "fjump1", "f-jump1", "fjump-1"
        elif pl in ('counter on', 'counter hit', 'counter'):
            vs['counter'] = True                # practice COUNTER ON (every hit is a counter hit)
        elif pl in GUARD:
            vs['guard'] = GUARD[pl]             # practice GUARD value
        elif pl.removeprefix('attack ') in ATTACK:
            vs['attack'] = ATTACK[pl.removeprefix('attack ')]   # practice ATTACK value (the dummy attacks)
        elif pl in ('mid', 'corner'):
            vs['pos'] = pl
        elif pl.endswith(' cornered'):
            vs['pos'] = 'player cornered'
        elif pl.startswith('start '):
            vs['start'] = p[6:].strip()         # start character (spec 24.8, not built yet: the build warns and ignores it)
        elif POS_XY_RE.match(p):
            m = POS_XY_RE.match(p)
            vs['pos'] = 'xy'
            vs['x'] = [int(m.group(1)), int(m.group(3))]
        else:
            raise ParseError(f"unknown VS part {p!r}")
    return vs


def parse(text):
    out = {'team': [], 'leader': None, 'trials': [], 'retired': []}
    group = None
    cur = None
    for ln, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or 'http://' in line or 'https://' in line or line.startswith(('#', '//')):
            continue            # empty, notes with links, comments
        try:
            low = line.lower()
            if not out['team'] and ',' in line and ':' not in line and not low.startswith('vs '):
                for k, name in enumerate(p.strip() for p in line.split(',')):
                    if re.match(r"L\s", name):
                        name = name[1:].strip()
                        out['leader'] = k
                    out['team'].append(name)
                if len(out['team']) != 3:
                    raise ParseError(f"team needs 3 names: {line!r}")
            elif low.startswith('name:'):
                cur = {'name': line[5:].strip(), 'group': group, 'vs': None, 'steps': None, 'line': ln}
                out['trials'].append(cur)
            elif low.startswith('id:'):
                if cur is None:
                    raise ParseError("id: before name:")
                if not re.fullmatch(r"\d+", line[3:].strip()) or not 1 <= int(line[3:]) <= MAX_ID:
                    raise ParseError(f"id must be 1-{MAX_ID}: {line!r}")
                cur['id'] = int(line[3:])
            elif low.startswith('retired:'):
                out['retired'] += [int(x) for x in re.findall(r"\d+", line[8:])]
            elif low.startswith('vs '):
                if cur is None:
                    raise ParseError("VS before name:")
                cur['vs'] = parse_vs(line[3:])
            elif low.startswith('steps:'):
                if cur is None:
                    raise ParseError("steps: before name:")
                cur['src'] = line[6:].strip()
                cur['steps'] = tokenize(cur['src'])
            elif ':' not in line:
                group = line
                cur = None
            else:
                raise ParseError(f"unknown line {line!r}")
        except ParseError as e:
            raise ParseError(f"line {ln}: {e}") from None
    seen = {}
    for t in out['trials']:
        if t['vs'] is None or t['steps'] is None:
            raise ParseError(f"trial {t['name']!r} (line {t['line']}): missing VS or steps")
        i = t.get('id')
        if i is None:
            raise ParseError(f"trial {t['name']!r} (line {t['line']}): missing id:")
        if i in seen:
            raise ParseError(f"trial {t['name']!r} (line {t['line']}): id {i} also used by {seen[i]!r}")
        if i in out['retired']:
            raise ParseError(f"trial {t['name']!r} (line {t['line']}): id {i} is retired (ids are never reused)")
        seen[i] = t['name']
    return out


def show_tok(t):
    if t['t'] == 'move':
        s = t['n']
        if t['close']:
            s += '(c)'
        if t.get('far'):
            s += '(f)'
        s += ''.join(f'({h})' for h in t['hits'])
        if t['miss']:
            s += '(miss)'
        if t['charge']:
            s = t['charge'] + s
        return ('-' if t['followup'] else '') + s
    return {'link': ',', 'cancel': '>', 'dc': 'DC'}.get(t['t']) or (f"[{t['v']}]" if t['t'] == 'shift' else
                                                                  f"<{t['v']}>" if t['t'] == 'hint' else f"({t['v']})")


def checked(steps):
    """The steps the engine checks: moves (hit, or miss = start without hit) and shifts."""
    return [t for t in steps if t['t'] in ('move', 'shift')]


def summary(d, out=print):
    lead = d['team'][d['leader']] if d['leader'] is not None else '?'
    out(f"team: {' > '.join(d['team'])}   leader: {lead}")
    for t in d['trials']:
        vs = t['vs']
        pos = vs['pos'] if vs['pos'] != 'xy' else f"x {vs['x'][0]} / {vs['x'][1]}"
        out(f"\n[{t['group'] or '-'}] {t['name']}   vs {vs['dummy']}, {vs['stance']}, {pos}")
        out('  tokens : ' + ' '.join(show_tok(x) for x in t['steps']))
        ch = checked(t['steps'])
        out(f'  checked: {len(ch)} steps: ' + ' | '.join(show_tok(x) for x in ch))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('file')
    ap.add_argument('--json')
    a = ap.parse_args()
    d = parse(open(a.file, encoding='utf-8').read())
    summary(d)
    if a.json:
        json.dump(d, open(a.json, 'w', encoding='utf-8'), indent=1)


if __name__ == '__main__':
    try:
        main()
    except ParseError as e:
        sys.exit(f"ERROR {e}")
