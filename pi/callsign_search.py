#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Rufzeichen für die Transkript-Suche: aus Whisper-Salat rekonstruieren und
Query-Varianten erzeugen. Anzeige-Text bleibt unverändert — nur Suchindex/Query.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

# Kompaktes Amateurfunk-Rufzeichen (DE/EU-üblich) + optionaler Zusatz /P /M …
_CALL_RE = re.compile(
    r"\b([A-Za-z]{1,2}\d[A-Za-z]{1,4})(?:/([A-Za-z0-9]{1,3}))?\b"
)
_CALL_TOKEN_RE = re.compile(
    r"^([A-Za-z]{1,2})(\d)([A-Za-z]{0,4})$"
)
_PREFIX_DIGIT_RE = re.compile(r"^([A-Za-z]{1,2})(\d)$")

_ICAO: dict[str, str] = {
    "alpha": "A",
    "alfa": "A",
    "bravo": "B",
    "charlie": "C",
    "delta": "D",
    "echo": "E",
    "foxtrot": "F",
    "fox": "F",
    "golf": "G",
    "hotel": "H",
    "india": "I",
    "juliet": "J",
    "juliett": "J",
    "kilo": "K",
    "lima": "L",
    "mike": "M",
    "november": "N",
    "oscar": "O",
    "oskar": "O",
    "papa": "P",
    "quebec": "Q",
    "québec": "Q",
    "romeo": "R",
    "sierra": "S",
    "siera": "S",
    "tango": "T",
    "uniform": "U",
    "victor": "V",
    "whiskey": "W",
    "whisky": "W",
    "xray": "X",
    "x-ray": "X",
    "yankee": "Y",
    "zulu": "Z",
    "julius": "J",
}

_NUM_WORDS: dict[str, str] = {
    "null": "0",
    "zero": "0",
    "eins": "1",
    "one": "1",
    "zwei": "2",
    "two": "2",
    "zwo": "2",
    "drei": "3",
    "three": "3",
    "vier": "4",
    "four": "4",
    "fuenf": "5",
    "fünf": "5",
    "five": "5",
    "sechs": "6",
    "six": "6",
    "sieben": "7",
    "seven": "7",
    "acht": "8",
    "eight": "8",
    "neun": "9",
    "nine": "9",
}


def _uniq(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for x in items:
        s = (x or "").strip()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def normalize_callsign(raw: str) -> str:
    """Nur Basis-Rufzeichen uppercase, ohne /P."""
    s = re.sub(r"[^A-Za-z0-9]", "", raw or "")
    m = _CALL_TOKEN_RE.match(s)
    if not m:
        return ""
    pref, digit, suf = m.group(1).upper(), m.group(2), m.group(3).upper()
    if not suf:
        return ""
    return f"{pref}{digit}{suf}"


def is_callsign_query_token(token: str) -> bool:
    """Volles Rufzeichen oder Präfix+Ziffer (DL6)."""
    s = re.sub(r"[^A-Za-z0-9]", "", token or "")
    m = _CALL_TOKEN_RE.match(s)
    if m and m.group(3):
        return True
    return bool(_PREFIX_DIGIT_RE.match(s))


def callsign_prefixes(call: str) -> list[str]:
    """DL6FH → DL6, DL (nur von vollem Zeichen)."""
    c = normalize_callsign(call)
    if not c:
        return []
    m = _CALL_TOKEN_RE.match(c)
    if not m:
        return []
    pref, digit, _suf = m.group(1), m.group(2), m.group(3)
    return _uniq([f"{pref}{digit}", pref])


def spaced_callsign(call: str) -> str:
    c = normalize_callsign(call) or re.sub(r"[^A-Za-z0-9]", "", call or "").upper()
    return " ".join(c)


def bunched_callsign(call: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]", "", call or "").upper()
    m = _CALL_TOKEN_RE.match(s)
    if m and m.group(3):
        return f"{m.group(1)} {m.group(2)} {m.group(3)}"
    m2 = _PREFIX_DIGIT_RE.match(s)
    if m2:
        return f"{m2.group(1)} {m2.group(2)}"
    return s


def index_tokens_for_callsign(call: str) -> list[str]:
    c = normalize_callsign(call)
    if not c:
        return []
    return _uniq([c, *callsign_prefixes(c)])


def relay_index_tokens(relay_id: str = "", relay_name: str = "") -> list[str]:
    """Relais-ID/Name → suchbare Rufzeichen-Tokens (Morse-ID-Ersatz)."""
    out: list[str] = []
    rid = re.sub(r"[^A-Za-z0-9]", "", relay_id or "").upper()
    if rid:
        m = _CALL_TOKEN_RE.match(rid)
        if m and m.group(3):
            out.extend(index_tokens_for_callsign(rid))
        else:
            out.append(rid)
            m_pd = re.match(r"^([A-Z]{1,2}\d)", rid)
            if m_pd:
                out.append(m_pd.group(1))
            m_p = re.match(r"^([A-Z]{1,2})", rid)
            if m_p:
                out.append(m_p.group(1))
    name = relay_name or ""
    for m in _CALL_RE.finditer(name):
        out.extend(index_tokens_for_callsign(m.group(1)))
    # Namensworte ohne Rufzeichen (z. B. Kalmit) — als Token behalten
    for w in re.findall(r"[A-Za-zÄÖÜäöüß]{3,}", name):
        if w.upper() in {t.upper() for t in out}:
            continue
        if normalize_callsign(w):
            continue
        out.append(w)
    return _uniq(out)


def _map_word_to_atoms(word: str) -> Optional[list[str]]:
    """Wort → Rufzeichen-Atome (Buchstaben/Ziffern) oder None = Unterbrechung."""
    w = (word or "").strip()
    if not w:
        return None
    low = w.lower().replace(".", "")
    if low in _ICAO:
        return [_ICAO[low]]
    if low in _NUM_WORDS:
        return [_NUM_WORDS[low]]
    # reine Ziffer(n)
    if re.fullmatch(r"\d{1,2}", w):
        return list(w)
    # einzelner Buchstabe
    if re.fullmatch(r"[A-Za-z]", w):
        return [w.upper()]
    # Genau 2 Buchstaben (DL, FH, EQ, …) → Atome; längere Wörter (qso, bitte) unterbrechen
    if re.fullmatch(r"[A-Za-z]{2}", w):
        return [ch.upper() for ch in w]
    # schon kompaktes Teilstück mit Ziffer
    core = re.sub(r"[^A-Za-z0-9]", "", w)
    if _CALL_TOKEN_RE.match(core):
        return list(core.upper())
    if _PREFIX_DIGIT_RE.match(core):
        return list(core.upper())
    return None


def _find_calls_in_atom_string(atoms: str) -> list[str]:
    """Aus Buchstaben/Ziffern-Strom; strengere Filter gegen Fließtext-Zufallstreffer."""
    s = re.sub(r"[^A-Z0-9]", "", (atoms or "").upper())
    found: list[str] = []
    i = 0
    while i < len(s):
        m = re.match(r"[A-Z]{1,2}\d[A-Z]{1,4}", s[i:])
        if m:
            call = m.group(0)
            mm = _CALL_TOKEN_RE.match(call)
            # Atom-Rekonstruktion: 2-Buchstaben-Präfix und mind. 2 Suffix-Buchstaben
            if mm and len(mm.group(1)) >= 2 and len(mm.group(3)) >= 2:
                found.append(call)
            i += len(call)
        else:
            i += 1
    return found


def extract_callsigns_from_text(text: str) -> list[str]:
    """Kompakte Rufzeichen aus Rohtext (Regex + Atom-Rekonstruktion)."""
    found: list[str] = []
    for m in _CALL_RE.finditer(text or ""):
        c = normalize_callsign(m.group(1))
        if c:
            found.append(c)

    atoms: list[str] = []
    for raw in re.findall(r"[A-Za-zÄÖÜäöüß0-9\-]+", text or ""):
        mapped = _map_word_to_atoms(raw)
        if mapped is None:
            if atoms:
                found.extend(_find_calls_in_atom_string("".join(atoms)))
                atoms = []
            continue
        atoms.extend(mapped)
    if atoms:
        found.extend(_find_calls_in_atom_string("".join(atoms)))
    return _uniq(found)


def search_appendix(
    text: str,
    *,
    relay_id: str = "",
    relay_name: str = "",
) -> str:
    """Zusätzliche FTS-Tokens (kompakte Zeichen + Präfixe + Relais)."""
    toks: list[str] = []
    for c in extract_callsigns_from_text(text):
        toks.extend(index_tokens_for_callsign(c))
    toks.extend(relay_index_tokens(relay_id, relay_name))
    return " ".join(_uniq(toks))


def enrich_search_text(
    text: str,
    *,
    relay_id: str = "",
    relay_name: str = "",
) -> str:
    """Rohtext + Appendix für FTS-Dokumente."""
    base = (text or "").strip()
    app = search_appendix(base, relay_id=relay_id, relay_name=relay_name)
    if not app:
        return base
    if not base:
        return app
    return f"{base} {app}"


def _umlaut_variants(token: str) -> list[str]:
    out = [token]
    repls = (
        ("ä", "ae"),
        ("ö", "oe"),
        ("ü", "ue"),
        ("ß", "ss"),
    )
    low = token.lower()
    for a, b in repls:
        if a in low:
            out.append(low.replace(a, b))
        if b in low:
            out.append(low.replace(b, a))
    return _uniq(out)


def query_token_group(token: str) -> str:
    """Eine FTS-OR-Gruppe für ein Query-Token."""
    token = (token or "").replace('"', "").strip()
    if not token:
        return ""
    variants: list[str] = []
    if is_callsign_query_token(token):
        core = re.sub(r"[^A-Za-z0-9]", "", token).upper()
        # volles Zeichen vs. Präfix+Ziffer
        full = normalize_callsign(core)
        if full:
            variants.extend(
                [full, spaced_callsign(full), bunched_callsign(full)]
            )
        elif _PREFIX_DIGIT_RE.match(core):
            variants.extend([core, spaced_callsign(core), bunched_callsign(core)])
        else:
            variants.append(core)
    else:
        variants.extend(_umlaut_variants(token))

    parts: list[str] = []
    for v in _uniq(variants):
        if not v:
            continue
        if len(v) >= 2 and " " not in v:
            parts.append(f'"{v}"*')
            parts.append(f'"{v}"')
        else:
            # Phrase (gespaced)
            parts.append(f'"{v}"')
    return "(" + " OR ".join(parts) + ")" if parts else ""


def fts_match_query(raw: str, *, mode: str = "and") -> str:
    """
    Benutzertext → FTS5-MATCH.
    mode: and | or
    """
    cleaned: list[str] = []
    for ch in raw or "":
        if ch.isalnum() or ch in (" ", "-", "_", ".", "@", "/"):
            cleaned.append(ch)
        elif ch.isspace():
            cleaned.append(" ")
    parts = [p for p in "".join(cleaned).split() if p]
    if not parts:
        return ""
    groups = [query_token_group(p) for p in parts]
    groups = [g for g in groups if g]
    if not groups:
        return ""
    joiner = " OR " if mode == "or" else " AND "
    return joiner.join(groups)


def classify_query(raw: str) -> str:
    """callsign | text — für match_mode-Hinweis."""
    cleaned: list[str] = []
    for ch in raw or "":
        if ch.isalnum() or ch in (" ", "-", "_", ".", "@", "/"):
            cleaned.append(ch)
        elif ch.isspace():
            cleaned.append(" ")
    parts = [p for p in "".join(cleaned).split() if p]
    if parts and all(is_callsign_query_token(p) for p in parts):
        return "callsign"
    return "text"


if __name__ == "__main__":
    samples = [
        "D B 4 E Q qso",
        "hier ist D L sechs F H für qso",
        "Delta Lima sechs Foxtrot Hotel",
        "DB 4 EQ bitte kommen",
        "Musik und Rauschen",
        "DL6FH schon kompakt",
    ]
    for s in samples:
        print(repr(s), "->", extract_callsigns_from_text(s), "|", search_appendix(s, relay_id="db0xk", relay_name="DB0XK Kalmit"))
    print("q DL6FH", fts_match_query("DL6FH"))
    print("q DL6", fts_match_query("DL6"))
