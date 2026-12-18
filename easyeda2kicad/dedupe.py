"""Erkennung doppelter Footprints und 3D-Modelle anhand des Inhalts (nicht des Namens)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import List, Optional, Tuple

CACHE_PATH = Path.home() / ".lcsc_cli_cache.json"

_NUM = r"[-+\d.eE]+"
PAD_RE = re.compile(
    rf'\(pad\s+("[^"]*"|\S+)\s+(\w+)\s+(\w+)\s*'
    rf"\(at\s+({_NUM})\s+({_NUM})(?:\s+({_NUM}))?\)\s*"
    rf"\(size\s+({_NUM})\s+({_NUM})\)"
)


def _digest(obj) -> str:
    return hashlib.sha1(json.dumps(obj).encode("utf-8")).hexdigest()


def fingerprint(kicad_mod_text: str) -> Optional[Tuple[str, str]]:
    """(exakt, aehnlich) aus der Pad-Geometrie; unabhaengig von Name und Ursprung.

    exakt:    Padnummer, Typ, Form, Position und Groesse (0,01 mm)
    aehnlich: nur Typ, Position und Groesse, auf 0,1 mm gerundet
    """
    pads = []
    for num, typ, shape, x, y, rot, w, h in PAD_RE.findall(kicad_mod_text):
        try:
            x, y, w, h = float(x), float(y), float(w), float(h)
            angle = float(rot) if rot else 0.0
        except ValueError:
            continue
        if round(angle) % 180 == 90:  # um 90 Grad gedrehtes Pad: Breite/Hoehe tauschen
            w, h = h, w
        pads.append((num.strip('"'), typ, shape, x, y, w, h))
    if not pads:
        return None
    cx = sum(p[3] for p in pads) / len(pads)
    cy = sum(p[4] for p in pads) / len(pads)
    exact = sorted((n, t, s, round(x - cx, 2), round(y - cy, 2), round(w, 2), round(h, 2))
                   for n, t, s, x, y, w, h in pads)
    loose = sorted((t, round(x - cx, 1), round(y - cy, 1), round(w, 1), round(h, 1))
                   for n, t, s, x, y, w, h in pads)
    return _digest(exact), _digest(loose)


class Index:
    """Cache fuer Fingerabdruecke und Datei-Hashes (nur neue/geaenderte Dateien werden gelesen)."""

    def __init__(self) -> None:
        try:
            self.data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault("fp", {})
        self.data.setdefault("hash", {})
        self.dirty = False

    def save(self) -> None:
        if self.dirty:
            try:
                CACHE_PATH.write_text(json.dumps(self.data), encoding="utf-8")
            except OSError:
                pass

    @staticmethod
    def _stamp(path: Path) -> List[int]:
        st = path.stat()
        return [st.st_mtime_ns, st.st_size]

    def footprint_keys(self, path: Path) -> Optional[Tuple[str, str]]:
        key, stamp = str(path), self._stamp(path)
        cached = self.data["fp"].get(key)
        if cached and cached[0] == stamp:
            return (cached[1], cached[2]) if cached[1] else None
        try:
            keys = fingerprint(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return None
        self.data["fp"][key] = [stamp, keys[0] if keys else "", keys[1] if keys else ""]
        self.dirty = True
        return keys

    def file_hash(self, path: Path) -> Optional[str]:
        key, stamp = str(path), self._stamp(path)
        cached = self.data["hash"].get(key)
        if cached and cached[0] == stamp:
            return cached[1]
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            return None
        self.data["hash"][key] = [stamp, digest]
        self.dirty = True
        return digest


def _files(root: Path, pattern: str):
    for path in root.rglob(pattern):
        if ".git" not in path.relative_to(root).parts and path.is_file():
            yield path


def find_footprints(
    root: Path, keys: Tuple[str, str], index: Index
) -> Tuple[List[Path], List[Path]]:
    """Liefert (identische, aehnliche) vorhandene Footprints."""
    exact, similar = [], []
    for path in sorted(_files(root, "*.kicad_mod")):
        found = index.footprint_keys(path)
        if not found:
            continue
        if found[0] == keys[0]:
            exact.append(path)
        elif found[1] == keys[1]:
            similar.append(path)
    return exact, similar


def find_step(root: Path, data: bytes, index: Index) -> List[Path]:
    """Vorhandene .step-Dateien mit identischem Inhalt."""
    digest = hashlib.sha256(data).hexdigest()
    matches = []
    for path in sorted(_files(root, "*.step")):
        if path.stat().st_size == len(data) and index.file_hash(path) == digest:
            matches.append(path)
    return matches
