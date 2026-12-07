#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Nachkorrektur von Whisper-Text für Amateurfunk:
ASR-Ersetzungen + Phonetik-Ketten → kompakte Rufzeichen im Anzeigetext.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from callsign_search import (
    _CALL_TOKEN_RE,
    _find_calls_in_atom_string,
    _ICAO,
    _map_word_to_atoms,
    _NUM_WORDS,
    normalize_callsign,
)
from ham_prompt import load_ham_vocab

# Suffix nach Rufzeichen (Mobil → /M)
_MOBILE_WORDS = {
    "mobil",
    "mobile",
    "mobiel",
    "portabel",
    "portable",
}
_STROKE_WORDS = {"stroke", "strich", "slash"}


def _merge_vocab_maps() -> None:
    """DE-Varianten aus ham_vocab in callsign_search-Maps (einmalig erweitern)."""
    v = load_ham_vocab()
    icao = v.get("icao") if isinstance(v.get("icao"), dict) else {}
    for k, val in icao.items():
        key = str(k).strip().lower()
        letter = str(val).strip().upper()
        if key and len(letter) == 1 and letter.isalpha():
            _ICAO.setdefault(key, letter)
    nums = v.get("numbers") if isinstance(v.get("numbers"), dict) else {}
    for k, val in nums.items():
        key = str(k).strip().lower()
        digit = str(val).strip()
        if key and digit.isdigit():
            _NUM_WORDS.setdefault(key, digit)


_merge_vocab_maps()


def _apply_asr_replacements(text: str) -> str:
    v = load_ham_vocab()
    reps = v.get("asr_replacements") or []
    if not isinstance(reps, list):
        return text
    out = text
    # längere Patterns zuerst
    items: list[tuple[str, str]] = []
    for row in reps:
        if not isinstance(row, dict):
            continue
        src = str(row.get("from") or "")
        dst = str(row.get("to") or "")
        if src:
            items.append((src, dst))
    items.sort(key=lambda x: len(x[0]), reverse=True)
    for src, dst in items:
        if not src:
            continue
        # case-insensitive, Wortgrenzen wo sinnvoll
        if re.fullmatch(r"[A-Za-zÄÖÜäöüß0-9\.]+", src):
            pat = re.compile(rf"(?i)\b{re.escape(src)}\b")
            out = pat.sub(dst, out)
        else:
            pat = re.compile(re.escape(src), re.IGNORECASE)
            out = pat.sub(dst, out)
    return out


def _token_span_to_call(
    words: list[str], start: int, end: int
) -> Optional[tuple[str, int]]:
    """
    Wörter words[start:end] → Rufzeichen (+ optional /M wenn danach Mobil).
    end ist exklusiv. Gibt (call, consume_until) oder None.
    """
    atoms: list[str] = []
    for i in range(start, end):
        mapped = _map_word_to_atoms(words[i])
        if mapped is None:
            return None
        atoms.extend(mapped)
    atom_s = "".join(atoms)
    found = _find_calls_in_atom_string(atom_s)
    if not found:
        # lockerer: auch 1-Buchstaben-Suffix / 1-Präfix wenn komplette Atomkette matcht
        m = re.fullmatch(r"([A-Z]{1,2})(\d)([A-Z]{1,4})", atom_s)
        if not m:
            return None
        call = normalize_callsign(m.group(0))
        if not call:
            return None
        found = [call]
    # längstes Rufzeichen bevorzugen, das die ganze Kette erklärt
    call = max(found, key=len)
    if normalize_callsign(call) != call and not _CALL_TOKEN_RE.match(call):
        return None
    # Kette sollte weitgehend das Rufzeichen sein (keine riesigen Reste)
    if len(atom_s) > len(call) + 2:
        # Rest nach Call noch Atome → nur nehmen wenn Prefix exakt
        if not atom_s.startswith(call):
            return None
    consume = end
    # optional Stroke + Mobil / nur Mobil
    j = end
    if j < len(words) and words[j].lower().rstrip(".,;:") in _STROKE_WORDS:
        j += 1
    if j < len(words) and words[j].lower().rstrip(".,;:") in _MOBILE_WORDS:
        call = f"{call}/M"
        consume = j + 1
    elif end < len(words) and words[end].lower().rstrip(".,;:") in _MOBILE_WORDS:
        call = f"{call}/M"
        consume = end + 1
    return call, consume


def _rewrite_phonetic_runs(text: str) -> str:
    """Ersetzt Folgen aus ICAO/Zahlen durch kompakte Rufzeichen."""
    if not (text or "").strip():
        return text or ""

    # Token mit Original-Trennern erhalten
    parts = re.split(r"(\s+)", text)
    # Indizes der Wort-Tokens (nicht Whitespace)
    word_idxs = [i for i, p in enumerate(parts) if p and not p.isspace()]
    if not word_idxs:
        return text

    words = [parts[i] for i in word_idxs]
    # Arbeitskopie der Wörter (ohne Trailing-Punct für Mapping, Punct merken)
    clean: list[str] = []
    punct: list[str] = []
    for w in words:
        m = re.match(r"^(.*?)([.,;:!?]+)?$", w)
        if m:
            clean.append(m.group(1))
            punct.append(m.group(2) or "")
        else:
            clean.append(w)
            punct.append("")

    out_words: list[Optional[str]] = [None] * len(clean)
    i = 0
    while i < len(clean):
        # Suche längste passende Phonetik-Kette ab i (mind. 3 Tokens: Pref+Ziff+Suf)
        best: Optional[tuple[str, int]] = None
        max_j = min(len(clean), i + 12)
        for j in range(i + 3, max_j + 1):
            # Abbruch wenn Zwischentoken kein Atom
            ok = True
            for k in range(i, j):
                if _map_word_to_atoms(clean[k]) is None:
                    ok = False
                    break
            if not ok:
                break
            hit = _token_span_to_call(clean, i, j)
            if hit:
                best = hit
        if best:
            call, consume = best
            # Punct vom letzten verbrauchten Token anhängen
            last_p = ""
            for k in range(i, consume):
                if punct[k]:
                    last_p = punct[k]
            out_words[i] = call + last_p
            for k in range(i + 1, consume):
                out_words[k] = ""  # entfernen
            i = consume
            continue
        out_words[i] = clean[i] + punct[i]
        i += 1

    # zurück in parts schreiben
    wi = 0
    new_parts: list[str] = []
    for p in parts:
        if p and not p.isspace():
            val = out_words[wi] if wi < len(out_words) else p
            wi += 1
            if val is None or val == "":
                # skip word; auch folgendes doppeltes Space reduzieren später
                continue
            new_parts.append(val)
        else:
            new_parts.append(p)

    out = "".join(new_parts)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r" +([.,;:!?])", r"\1", out)
    return out.strip() if text.strip() == text.strip() else out


def _norm_words(s: str) -> str:
    return " ".join(re.findall(r"[\wäöüß/]+", s.lower()))


def strip_prompt_leaks(text: str) -> str:
    """
    Whisper gibt bei Stille/kurzen Stellen den initial_prompt wörtlich aus.
    Sätze mit bekannten Prompt-Formulierungen bzw. reine Prompt-Echos entfernen.
    """
    if not text or not text.strip():
        return text
    v = load_ham_vocab()
    phrases = [str(p).strip().lower() for p in (v.get("prompt_leak_phrases") or []) if str(p).strip()]
    halluc = []
    for p in v.get("hallucination_patterns") or []:
        try:
            halluc.append(re.compile(str(p), re.I))
        except re.error:
            continue
    prompts: list[str] = []
    try:
        from ham_prompt import build_ham_prompt

        prompts.append(_norm_words(build_ham_prompt()))
    except Exception:
        pass
    prompts.extend(_norm_words(str(p)) for p in (v.get("legacy_prompts") or []) if str(p).strip())
    text = _SOUND_TAG_RE.sub(" ", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    guard = "\u0000"
    protected = re.sub(r"\b(z|d|u)\.\s*(B|h|a)\.", lambda m: m.group(0).replace(".", guard), text.strip(), flags=re.I)
    sentences = re.split(r"(?<=[.!?…])\s+", protected)
    kept: list[str] = []
    for sent in sentences:
        sent = sent.replace(guard, ".")
        low = sent.lower()
        if any(p in low for p in phrases):
            continue
        if any(rx.search(sent) for rx in halluc):
            continue
        n = _norm_words(sent)
        if len(n) >= 20 and any(n in p for p in prompts if p):
            continue
        kept.append(sent)
    return " ".join(kept).strip()


_SOUND_TAG_RE = re.compile(r"\*[^*\n]{2,40}\*|\[[A-ZÄÖÜa-zäöüß ]{3,30}\]|\((?:Musik|Gelächter|Applaus|Lachen)[^)]{0,30}\)")
_MAX_REPEAT = 2


def collapse_repeats(text: str) -> str:
    """Whisper-Schleifen eindampfen: gleicher Satz/Phrase >2× direkt hintereinander → 1×."""
    if not text or not text.strip():
        return text
    out = text
    # Phrase (1–6 Wörter) ≥4× hintereinander, z. B. „hau, hau, hau, hau“ / „KSW, KSW, …“
    out = re.sub(
        r"\b([\wäöüÄÖÜß-]+(?:[ ,]+[\wäöüÄÖÜß-]+){0,5}?)(?:[,;]?\s+\1\b){3,}",
        r"\1",
        out,
        flags=re.I,
    )
    sentences = re.split(r"(?<=[.!?…])\s+", out.strip())
    kept: list[str] = []
    run_key = None
    run_len = 0
    for sent in sentences:
        key = _norm_words(sent)
        if key and key == run_key:
            run_len += 1
        else:
            run_key, run_len = key, 1
        if run_len == _MAX_REPEAT + 1:
            # dritte Wiederholung erreicht → auf eine Kopie zurück
            del kept[-(_MAX_REPEAT - 1):]
            continue
        if run_len > _MAX_REPEAT:
            continue
        kept.append(sent)
    res = " ".join(kept).strip()
    if _norm_words(res) == _norm_words(text):
        return text
    return res


def collapse_segment_repeats(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Gleiche Segmente >2× hintereinander → ein Segment über die ganze Dauer."""
    out: list[dict[str, Any]] = []
    run: list[dict[str, Any]] = []

    def flush() -> None:
        if len(run) > _MAX_REPEAT:
            first = dict(run[0])
            try:
                first["end_s"] = max(float(s.get("end_s") or 0) for s in run)
            except (TypeError, ValueError):
                pass
            out.append(first)
        else:
            out.extend(run)
        run.clear()

    for seg in segments:
        if run and _norm_words(str(seg.get("text") or "")) != _norm_words(str(run[0].get("text") or "")):
            flush()
        run.append(seg)
    flush()
    return out


def clean_transcript_result(
    text: str,
    segments: list[dict[str, Any]] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Nur Prompt-Echos/Halluzinationen entfernen (ohne sonstiges Polish) – für Ingest am Pi."""
    segs: list[dict[str, Any]] = []
    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        t = collapse_repeats(strip_prompt_leaks(str(seg.get("text") or "")))
        if not t.strip():
            continue
        s = dict(seg)
        s["text"] = t
        segs.append(s)
    segs = collapse_segment_repeats(segs)
    cleaned = collapse_repeats(strip_prompt_leaks(text or ""))
    if segments and (
        len(segs) != len(segments)
        or any(str(a.get("text") or "") != str(b.get("text") or "") for a, b in zip(segs, segments))
    ):
        cleaned = collapse_repeats(" ".join(str(s["text"]).strip() for s in segs))
    return cleaned, segs


def has_prompt_leaks(text: str, segments: list[dict[str, Any]] | None = None) -> bool:
    """True, wenn Text/Segmente Prompt-Echos oder Untertitel-Halluzinationen enthalten."""
    segs = [s for s in (segments or []) if isinstance(s, dict)]
    cleaned, kept = clean_transcript_result(text or "", segs)
    if len(kept) != len(segs):
        return True
    if any(_norm_words(str(a.get("text") or "")) != _norm_words(str(b.get("text") or "")) for a, b in zip(segs, kept)):
        return True
    return _norm_words(cleaned) != _norm_words(text or "")


def polish_transcript_text(text: str) -> str:
    """Prompt-Echo entfernen, ASR-Replace + Phonetik→Rufzeichen."""
    if not text:
        return text
    t = collapse_repeats(strip_prompt_leaks(text))
    if not t:
        return ""
    t = _apply_asr_replacements(t)
    t = _rewrite_phonetic_runs(t)
    return t


def polish_segments(segments: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not segments:
        return []
    out: list[dict[str, Any]] = []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        s = dict(seg)
        if "text" in s:
            s["text"] = polish_transcript_text(str(s.get("text") or ""))
            if not str(s["text"]).strip():
                continue
        out.append(s)
    return out


def polish_transcript_result(
    text: str,
    segments: list[dict[str, Any]] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Text + Segmente gemeinsam nachpolieren."""
    segs = collapse_segment_repeats(polish_segments(segments))
    polished = polish_transcript_text(text or "")
    # Wenn Segmente den ganzen Text bilden, optional Gesamttext aus Segmenten
    if segs and not polished and text:
        polished = polish_transcript_text(text)
    elif segs and polished:
        # Segmente sind führend für Timing; Text-Feld konsistent halten
        joined = " ".join(
            str(s.get("text") or "").strip() for s in segs if str(s.get("text") or "").strip()
        )
        if joined and abs(len(joined) - len(polished)) < max(40, len(polished) // 5):
            # leichte Abweichung ok – Gesamttext aus Polish des Joins
            polished = polish_transcript_text(joined) if not polished else polished
    return polished, segs
