"""Local bilingual practice bank. Exact normalized aliases precede conservative rewordings."""
from functools import lru_cache
from pathlib import Path
import re

ROWS = []
DIRECT = {}
PATTERNS = {}
CUES = {}

LEVELS = ['Basic', 'Intermediate', 'Advanced']


def clean(text):
    text = text.casefold().replace("²", "2").replace("’", "'").replace("'", "")
    text = re.sub(r'(?<!\d)\.|\.(?!\d)', ' ', text)
    text = re.sub(r'[^\w.]+', ' ', text).strip()
    for pattern, word in (
        (r'i (?:2|two|to) (?:c|see)', 'i2c'), (r's p i', 'spi'), (r'u a r t|you art', 'uart'),
        (r'a d c', 'adc'), (r'r t o s', 'rtos'), (r'o b c', 'obc'), (r'e p s', 'eps'),
        (r'pull ups?', 'pullup'),
        (r'on board', 'onboard'), (r'real time', 'realtime'), (r'watch dog', 'watchdog'),
        (r'3 point 3', '3.3'),
        (r'volts?', 'v'), (r'bits', 'bit'), (r'interrupts', 'interrupt'),
        (r'(?:versus|vs|v s)', 'vs'), (r'whats', 'what is'), (r'troubleshoot', 'debug'),
        (r'(?:differentiate|distinguish) between', 'difference between'),
        (r'how (?:would|do|can|should) (?:you|we|i)', 'how to'),
    ):
        text = re.sub(r'\b(?:'+pattern+r')\b', word, text)
    return text


def signature(q):
    q = re.sub(r'^(?:(?:so|okay|please|briefly|sir|just|in short|in brief|in simple words|can you|could you|would you|can you please|aap|mujhe) )+', '', q)
    q = re.sub(r' (?:please|in brief|in short|in simple words|briefly|in simple terms|in your own words)$', '', q)
    q = re.sub(r'^(?:explain|describe|tell me about|walk me through|define|what do you mean by|what is meant by|give me an overview of|what is|what are|what do you understand by|what do you know about) (?:me )?', '', q)
    q = re.sub(r' (?:kya hai|kya hota hai|samjhao|ke baare mein batao|ko explain karo|explain karo|batao)$', '', q)
    q = re.sub(r'^how does (.+) work$', r'\1', q)
    q = re.sub(r'^(?:the )?(?:difference between|compare) (.+?) (?:and|with|to) (.+)$', r'\1 vs \2', q)
    q = re.sub(r'^(.+?) aur (.+?) (?:mein|me) kya (?:antar|farak|fark) hai$', r'\1 vs \2', q)
    q = re.sub(r'^(.+?) (?:and|aur) (.+?) difference$', r'\1 vs \2', q)
    q = ' '.join(w for w in q.split() if w not in ('a','an','the'))
    if q.count(' vs ') == 1:
        return ' vs '.join(sorted(q.split(' vs ')))
    return q


def register(alias, idx):
    plain = clean(alias)
    if plain in DIRECT and DIRECT[plain] != idx:
        raise ValueError('Duplicate question '+alias)
    DIRECT[plain] = idx
    sig = signature(plain)
    if sig:
        PATTERNS.setdefault(sig, set()).add(idx)



def load():
    for line in Path(__file__).with_name('practice_bank.txt').read_text(encoding='utf-8-sig').splitlines():
        if not line.strip():
            continue
        if line.startswith('# '):
            section = line[2:]
            continue
        level, questions, points, en, hi = re.split(r'\|(?![=])', line)
        aliases = questions.split(';')
        idx = len(ROWS)
        row = dict(section=section, level=LEVELS[int(level)-1], title=aliases[0],
                   aliases=aliases, cues=points.split(','), answer=en, answer_hinglish=hi)
        ROWS.append(row)
        CUES[en] = CUES[hi] = row['cues']
        for alias in aliases:
            register(alias, idx)


load()


@lru_cache(maxsize=512)
def lookup(text):
    plain = clean(text)
    if plain in DIRECT:
        return ROWS[DIRECT[plain]]
    choices = PATTERNS.get(signature(plain), ())
    return ROWS[next(iter(choices))] if len(choices) == 1 else None


def technical_detail(text):
    # Do not replace an unrecognized technical detail with a generic profile story.
    words = set(clean(text).split())
    return bool(words & {'calculate','compute','why','which','compare','vs','difference',
                         'debug','advantages','disadvantages','limitations','example','examples',
                         'write','code','configure','design','does','happens','derive',
                         'how','when','kaise','kyun','failure','fails','failed','without','except'}
                or any(w[0].isdigit() and w not in {'8051','1t'} for w in words))


# Use related answers as context only. Never auto-select on keyword overlap.
_IGNORE = set('what is how why can could would should did does for and from when the you your with that which have about between tell explain describe use used using choose compare work difference vs will before after this these they both need one more then there during into without where'.split())
def _terms(q):
    return {w for w in q.split() if len(w) >= 3 and w not in _IGNORE and not any(c.isdigit() for c in w[:1])}

_HINTS = [(idx,_terms(phrase)) for phrase,idx in DIRECT.items() if len(_terms(phrase))>=2]


def related_context(question):
    terms = _terms(clean(question))
    if len(terms) < 2:
        return ''
    scores = {}
    for idx, keywords in _HINTS:
        count = len(terms & keywords)
        if count >= 2:
            score = count / len(terms | keywords)
            scores[idx] = max(scores.get(idx,0),score)
    best = sorted(scores, key=scores.get, reverse=True)
    if not best or scores[best[0]] < .45 or (len(best)>1 and scores[best[0]] == scores[best[1]]):
        return ''
    row = ROWS[best[0]]
    return ('Related practice example only. Answer the new question using its actual conditions. '
            'Recalculate any numbers and never assume the example applies. '
            + row['title'] + ' ' + row['answer'])
