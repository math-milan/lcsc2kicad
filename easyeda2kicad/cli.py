"""Interaktives Terminal-Tool: LCSC-ID -> Symbol / Footprint / 3D-Modell / Datenblatt in eine Library."""

from __future__ import annotations

import argparse
import copy
import json
import logging
import os
import re
import sys
import tempfile
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

import requests

warnings.filterwarnings("ignore")

from easyeda2kicad import dedupe
from easyeda2kicad.easyeda.easyeda_api import EasyedaApi, EasyedaApiError
from easyeda2kicad.easyeda.easyeda_importer import (
    Easyeda3dModelImporter,
    EasyedaFootprintImporter,
    EasyedaSymbolImporter,
)
from easyeda2kicad.kicad.export_kicad_footprint import ExporterFootprintKicad
from easyeda2kicad.kicad.export_kicad_symbol import ExporterSymbolKicad
from easyeda2kicad.kicad.parameters_kicad_symbol import KicadVersion

# ----------------------------------------------------------------------------
# Farben (NO_COLOR oder keine Konsole -> keine Farben)
# ----------------------------------------------------------------------------

USE_COLOR = sys.stdout.isatty() and "NO_COLOR" not in os.environ
if USE_COLOR and os.name == "nt":
    os.system("")  # ANSI-Sequenzen in der Windows-Konsole aktivieren

MINT, CYAN, YELLOW, RED, DIM, BOLD = "38;2;152;255;190", "96", "93", "91", "90", "1"


def paint(text: str, *codes: str) -> str:
    if not USE_COLOR:
        return text
    return f"\033[{';'.join(codes)}m{text}\033[0m"


def ok(text: str) -> None:
    print(paint(text, MINT))


def warn(text: str) -> None:
    print(paint(text, YELLOW))


def fail(text: str) -> None:
    print(paint(text, RED))


def heading(text: str) -> None:
    print(paint(text, MINT, BOLD))


CONFIG_PATH = Path.home() / ".lcsc_cli.json"
REPO_URL = "git@github.com:math-milan/KiCadLibary.git"

YES, NO = paint("ja", MINT, BOLD), paint("nein", RED)

SYMBOL_LIB_SKELETON = '(kicad_symbol_lib\n  (version 20211014)\n  (generator "lcsc_cli")\n)\n'

# Auswahl-Schluessel
SYMBOL, FOOTPRINT, STEP, DATASHEET = "symbol", "footprint", "step", "datasheet"
LABELS = {
    SYMBOL: "Symbol (.kicad_sym)",
    FOOTPRINT: "Footprint (.kicad_mod)",
    STEP: "3D-Modell (.step)",
    DATASHEET: "Datenblatt (PDF)",
}


# ----------------------------------------------------------------------------
# Eingabe-Helfer
# ----------------------------------------------------------------------------


def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    answer = input(paint(f"{prompt}{suffix}: ", CYAN)).strip().strip('"')
    return answer or default


def ask_yes_no(prompt: str, default: bool = False) -> bool:
    answer = input(paint(f"{prompt} ({'J/n' if default else 'j/N'}): ", YELLOW)).strip().lower()
    if not answer:
        return default
    return answer in ("j", "ja", "y", "yes")


def parse_numbers(text: str, maximum: int) -> Optional[List[int]]:
    """'1,3' / '1 3' -> [1, 3]; None bei ungueltiger Eingabe."""
    numbers = []
    for part in re.split(r"[,\s]+", text.strip()):
        if not part:
            continue
        if not part.isdigit() or not 1 <= int(part) <= maximum:
            return None
        numbers.append(int(part))
    return numbers


# ----------------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------------


def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(config: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(config, indent=2), encoding="utf-8")


def ensure_repo(config: dict) -> Path:
    """Pfad zum lokalen Klon der Library holen (beim ersten Start abfragen)."""
    while True:
        stored = config.get("repo")
        if stored and Path(stored).is_dir():
            return Path(stored)
        warn("\nPfad zum lokalen Klon der Library nicht gesetzt oder nicht vorhanden.")
        print(paint(f"Klonen mit:  git clone {REPO_URL} <Zielordner>", DIM))
        guess = Path.home() / "Documents" / "KiCadLibary"
        path = ask("Pfad zum lokalen Klon (leer = Abbruch)", str(guess) if guess.is_dir() else "")
        if not path:
            sys.exit(1)
        if Path(path).is_dir():
            config["repo"] = str(Path(path).resolve())
            save_config(config)
        else:
            fail(f"Ordner nicht gefunden: {path}")


# ----------------------------------------------------------------------------
# Daten holen
# ----------------------------------------------------------------------------


@dataclass
class Part:
    lcsc_id: str
    symbol: object = None
    footprint: object = None
    model: object = None  # Ee3dModel mit step
    datasheet_url: str = ""
    error: str = ""

    def available(self) -> List[str]:
        keys = []
        if self.symbol is not None:
            keys.append(SYMBOL)
        if self.footprint is not None:
            keys.append(FOOTPRINT)
        if self.model is not None and self.model.step:
            keys.append(STEP)
        if self.datasheet_url:
            keys.append(DATASHEET)
        return keys


def fetch_part(lcsc_id: str) -> Part:
    part = Part(lcsc_id=lcsc_id)
    try:
        cad_data = EasyedaApi().get_cad_data_of_component(lcsc_id=lcsc_id)
    except EasyedaApiError as err:
        part.error = f"EasyEDA nicht erreichbar: {err}"
        return part
    if not cad_data:
        part.error = "EasyEDA kennt diese ID nicht (keine CAD-Daten)."
        return part

    link = (
        cad_data.get("packageDetail", {})
        .get("dataStr", {})
        .get("head", {})
        .get("c_para", {})
        .get("link", "")
    )
    if isinstance(link, str) and link.startswith(("http://", "https://")):
        part.datasheet_url = link

    try:
        if cad_data.get("dataStr", {}).get("shape"):
            part.symbol = EasyedaSymbolImporter(easyeda_cp_cad_data=cad_data).get_symbol()
    except Exception as err:  # fehlerhafte/unerwartete Daten
        logging.debug("symbol import failed", exc_info=True)
        part.error += f"Symbol nicht lesbar ({err}). "

    try:
        if cad_data.get("packageDetail", {}).get("dataStr", {}).get("shape"):
            part.footprint = EasyedaFootprintImporter(
                easyeda_cp_cad_data=cad_data
            ).get_footprint()
    except Exception as err:
        logging.debug("footprint import failed", exc_info=True)
        part.error += f"Footprint nicht lesbar ({err}). "

    try:
        if part.footprint is not None and part.footprint.model_3d is not None:
            part.model = Easyeda3dModelImporter(
                easyeda_cp_cad_data=cad_data, download_step=True
            ).output
    except Exception as err:
        logging.debug("3d import failed", exc_info=True)
        part.error += f"3D-Modell nicht ladbar ({err}). "

    return part


def print_part(part: Part) -> None:
    heading(f"\n=== {part.lcsc_id} ===")
    if part.error:
        warn(f"Hinweis: {part.error.strip()}")
    sym, fp, model = part.symbol, part.footprint, part.model
    if sym is not None:
        i = sym.info
        details = ", ".join(x for x in (i.package, i.manufacturer) if x)
        print(f"  Symbol     : {YES}   {i.name}" + (f"  ({details})" if details else ""))
    else:
        print(f"  Symbol     : {NO}")
    if fp is not None:
        print(
            f"  Footprint  : {YES}   {fp.info.name}  ({fp.info.fp_type.upper()}, "
            f"{len(fp.pads)} Pads)"
        )
    else:
        print(f"  Footprint  : {NO}")
    if model is not None and model.step:
        print(f"  3D STEP    : {YES}   {model.name}  ({len(model.step) // 1024} kB)")
    else:
        print(f"  3D STEP    : {NO}")
    if part.datasheet_url:
        host = part.datasheet_url.split("/")[2]
        print(f"  Datenblatt : {YES}   Link vorhanden ({host})")
    else:
        print(f"  Datenblatt : {NO}   kein Link")


# ----------------------------------------------------------------------------
# Auswahl
# ----------------------------------------------------------------------------


def choose_parts(available: List[str]) -> List[str]:
    heading("\nWas soll geladen werden?")
    for n, key in enumerate(available, start=1):
        print(f"  {paint(str(n) + ')', CYAN)} {LABELS[key]}")
    print(f"  {paint('a)', CYAN)} alles (Standard)")
    while True:
        answer = input(paint("Auswahl (z. B. 1,3): ", CYAN)).strip().lower()
        if answer in ("", "a"):
            return list(available)
        numbers = parse_numbers(answer, len(available))
        if numbers:
            return [available[n - 1] for n in numbers]
        fail("Ungueltige Eingabe.")


def find_libs(root: Path, suffix: str, want_dir: bool) -> List[Path]:
    found = []
    for path in root.rglob(f"*{suffix}"):
        if ".git" in path.relative_to(root).parts:
            continue
        if path.is_dir() == want_dir:
            found.append(path)
    return sorted(found)


def _pick_name(title: str, names: List[str], default: str) -> str:
    """Eingabefeld mit Vorschlagsliste (Pfeiltasten, Tab/Enter uebernehmen)."""
    if sys.stdin.isatty() and sys.stdout.isatty():
        try:
            from prompt_toolkit import PromptSession
            from prompt_toolkit.completion import FuzzyWordCompleter
            from prompt_toolkit.formatted_text import ANSI
            from prompt_toolkit.styles import Style
        except ImportError:
            pass
        else:
            session = PromptSession(
                style=Style.from_dict(
                    {
                        "completion-menu.completion": "bg:#24352d #c8ffe0",
                        "completion-menu.completion.current": "bg:#98ffbe #0b1f16 bold",
                        "scrollbar.background": "bg:#24352d",
                        "scrollbar.button": "bg:#98ffbe",
                    }
                )
            )
            return session.prompt(
                ANSI(
                    paint(title, MINT, BOLD)
                    + "\n"
                    + paint("(tippen, Pfeiltasten waehlen, Enter bestaetigt; neuer Name = neu anlegen)", DIM)
                    + "\n"
                    + paint("> ", MINT, BOLD)
                ),
                completer=FuzzyWordCompleter(names),
                complete_while_typing=True,
                default=default,
                pre_run=lambda: session.app.current_buffer.start_completion(
                    select_first=False
                ),
            ).strip()
    # Fallback ohne Terminal: nummerierte Liste
    for n, name in enumerate(names, start=1):
        print(f"  {paint(str(n) + ')', CYAN)} {name}")
    answer = input(paint(f"{title} [{default}]: ", CYAN)).strip() or default
    numbers = parse_numbers(answer, len(names)) if answer.isdigit() else None
    return names[numbers[0] - 1] if numbers else answer


def choose_target(
    title: str,
    root: Path,
    subdir: str,
    suffix: str,
    want_dir: bool,
    last: Optional[str],
    create: Callable[[Path], None],
    hint: str = "",
    hint_always: bool = False,
) -> Path:
    base = root / subdir
    search_root = base if base.is_dir() else root
    libs = {lib.name[: -len(suffix)]: lib for lib in find_libs(search_root, suffix, want_dir)}
    default = ""
    if last and Path(last).name.endswith(suffix) and Path(last).name[: -len(suffix)] in libs:
        default = Path(last).name[: -len(suffix)]
    if hint and (hint_always or hint in libs):
        default = hint  # gleiche Kategorie wie zuvor gewaehlt
    print()
    print(paint(f"  {len(libs)} vorhanden in {search_root.relative_to(root) if search_root != root else '.'}", DIM))
    while True:
        name = _pick_name(title, sorted(libs), default)
        if name in libs:
            return libs[name]
        name = re.sub(r'[<>:"/\\|?*\s]', "_", name).strip("_")
        if not name:
            continue
        path = base / f"{name}{suffix}"
        if not ask_yes_no(f"  '{name}' gibt es nicht. Neu anlegen in {base.relative_to(root)}?", True):
            continue
        base.mkdir(parents=True, exist_ok=True)
        create(path)
        ok(f"  angelegt: {path.relative_to(root)}")
        return path


def create_symbol_lib(path: Path) -> None:
    path.write_text(SYMBOL_LIB_SKELETON, encoding="utf-8")


CREATED_DIRS: List[Path] = []


def create_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    CREATED_DIRS.append(path)


# ----------------------------------------------------------------------------
# Symbol-Lib bearbeiten (unabhaengig von der Einrueckung der Datei)
# ----------------------------------------------------------------------------


def _block_end(text: str, start: int) -> int:
    """Index hinter der Klammer, die bei `start` oeffnet (Strings werden beachtet)."""
    depth, in_string, i = 0, False, start
    while i < len(text):
        c = text[i]
        if in_string:
            if c == "\\":
                i += 1
            elif c == '"':
                in_string = False
        elif c == '"':
            in_string = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise ValueError("Unbalanced parentheses in symbol library")


def _find_symbol(text: str, name: str) -> Optional[tuple]:
    """Start/Ende des Symbols `name` auf oberster Ebene der Library."""
    needle = f'(symbol "{name}"'
    depth, in_string, i = 0, False, 0
    while i < len(text):
        c = text[i]
        if in_string:
            if c == "\\":
                i += 1
            elif c == '"':
                in_string = False
        elif c == '"':
            in_string = True
        elif c == "(":
            if depth == 1 and text.startswith(needle, i):
                return i, _block_end(text, i)
            depth += 1
        elif c == ")":
            depth -= 1
        i += 1
    return None


def symbol_in_lib(lib_path: Path, name: str) -> bool:
    return _find_symbol(lib_path.read_text(encoding="utf-8"), name) is not None


def write_symbol(lib_path: Path, name: str, content: str) -> None:
    text = lib_path.read_text(encoding="utf-8")
    block = content.strip()
    existing = _find_symbol(text, name)
    if existing:
        text = text[: existing[0]] + block + text[existing[1] :]
    else:
        end = text.rstrip().rfind(")")
        if end == -1:
            raise ValueError(f"{lib_path} ist keine gueltige Symbol-Library")
        text = text[:end].rstrip() + "\n  " + block + "\n)\n"
    lib_path.write_text(text, encoding="utf-8")


# ----------------------------------------------------------------------------
# Schreiben
# ----------------------------------------------------------------------------


def safe_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip() or "unnamed"


def model_ref_path(config: dict, repo: Path, dir_3d: Path) -> str:
    """Pfad, der im Footprint auf das 3D-Modell zeigt."""
    prefix = config.get("model_path_prefix")
    if prefix:
        return prefix.rstrip("/") + "/" + dir_3d.relative_to(repo).as_posix()
    return dir_3d.resolve().as_posix()


def download_datasheet(url: str, target: Path) -> str:
    """Laedt ein PDF. Gibt eine Fehlermeldung zurueck, '' bei Erfolg."""
    try:
        with requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) lcsc-cli"},
            timeout=30,
            stream=True,
        ) as r:
            r.raise_for_status()
            data = b""
            for chunk in r.iter_content(65536):
                data += chunk
                if len(data) > 50 * 1024 * 1024:
                    return "Datei ist groesser als 50 MB"
    except requests.RequestException as err:
        return f"Download fehlgeschlagen: {err}"
    if not data.lstrip().startswith(b"%PDF"):
        return "Server lieferte kein PDF (Link evtl. geschuetzt oder veraltet)"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return ""


def footprint_text(fp) -> str:
    """Footprint (ohne 3D-Verweis) als Text, nur fuer den Vergleich."""
    clone = copy.deepcopy(fp)
    clone.model_3d = None
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "fp.kicad_mod"
        ExporterFootprintKicad(footprint=clone).export(
            footprint_full_path=str(path), model_3d_path=""
        )
        return path.read_text(encoding="utf-8")


def export_part(
    part: Part,
    selection: List[str],
    repo: Path,
    config: dict,
    targets: tuple,
    overwrite: Optional[bool],
) -> None:
    """Schreibt die gewaehlten Teile. overwrite=None: bei Konflikt nachfragen."""
    sym_lib, fp_lib, dir_3d = targets
    selection = list(selection)
    auto = overwrite is not None
    index = dedupe.Index()

    def allowed(what: str) -> bool:
        if auto:
            return overwrite
        return ask_yes_no(f"  {what} existiert schon - ueberschreiben?")

    def reuse(question: str) -> bool:
        return True if auto else ask_yes_no(question, True)

    fp = part.footprint
    fp_ref_lib = fp_lib.name[: -len(".pretty")] if fp_lib else ""
    fp_ref_name = safe_name(fp.info.name) if fp is not None else None

    # --- Duplikate: Footprint ---------------------------------------------------
    if fp is not None and (FOOTPRINT in selection or SYMBOL in selection):
        keys = dedupe.fingerprint(footprint_text(fp))
        fp_root = repo / "footprints" if (repo / "footprints").is_dir() else repo
        if keys:
            exact, similar = dedupe.find_footprints(fp_root, keys, index)
            if exact:
                found = exact[0]
                where = f"{found.parent.name}/{found.stem}"
                warn(f"  Identischer Footprint existiert schon: {where}")
                if reuse("  Vorhandenen verwenden statt neu zu schreiben?"):
                    fp_ref_lib = found.parent.name[: -len(".pretty")]
                    fp_ref_name = found.stem
                    if FOOTPRINT in selection:
                        selection.remove(FOOTPRINT)
                    if STEP in selection:
                        selection.remove(STEP)
                        print(paint("  3D-Modell nicht zusaetzlich geschrieben (der vorhandene Footprint hat eines).", DIM))
            elif similar:
                names = ", ".join(f"{p.parent.name}/{p.stem}" for p in similar[:3])
                warn(f"  Hinweis: aehnlicher Footprint vorhanden: {names}")

    # --- Duplikate: 3D-Modell ---------------------------------------------------
    step_ref = None  # (Ordner, Name) der verwendeten STEP-Datei
    if STEP in selection and part.model is not None:
        model_root = repo / "3dmodels" if (repo / "3dmodels").is_dir() else repo
        matches = dedupe.find_step(model_root, part.model.step, index)
        if matches:
            found = matches[0]
            warn(f"  Identisches 3D-Modell existiert schon: {found.parent.name}/{found.name}")
            if reuse("  Vorhandenes verwenden statt neu zu schreiben?"):
                step_ref = (found.parent, found.stem)
                selection.remove(STEP)

    # --- Footprint --------------------------------------------------------------
    if FOOTPRINT in selection:
        stem = safe_name(fp.info.name)
        has_model = part.model is not None and (STEP in selection or step_ref is not None)
        if has_model:
            if step_ref:
                model_dir, model_stem = step_ref
            else:
                model_dir, model_stem = dir_3d, safe_name(part.model.name)
            fp.model_3d.name = model_stem
            model_path = model_ref_path(config, repo, model_dir)
        else:
            fp.model_3d = None
            model_path = ""
        target = fp_lib / f"{stem}.kicad_mod"
        if not target.exists() or allowed(f"Footprint '{fp.info.name}'"):
            ExporterFootprintKicad(footprint=fp).export(
                footprint_full_path=str(target), model_3d_path=model_path
            )
            ok(f"  Footprint -> {target}")
        else:
            print(paint("  Footprint uebersprungen", DIM))
        fp_ref_name = stem

    # --- 3D-Modell --------------------------------------------------------------
    if STEP in selection:
        target = dir_3d / f"{safe_name(part.model.name)}.step"
        if not target.exists() or allowed(f"3D-Datei '{target.name}'"):
            target.write_bytes(part.model.step)
            ok(f"  3D STEP   -> {target}")
        else:
            print(paint("  3D STEP   uebersprungen", DIM))

    # --- Symbol -----------------------------------------------------------------
    if SYMBOL in selection:
        symbol = part.symbol
        if fp_ref_name:
            symbol.info.package = fp_ref_name  # Verweis passt zum tatsaechlichen Footprint
        if not symbol_in_lib(sym_lib, symbol.info.name) or allowed(
            f"Symbol '{symbol.info.name}'"
        ):
            content = ExporterSymbolKicad(
                symbol=symbol, kicad_version=KicadVersion.v6
            ).export(footprint_lib_name=fp_ref_lib)
            write_symbol(sym_lib, symbol.info.name, content)
            ok(f"  Symbol    -> {sym_lib}")
        else:
            print(paint("  Symbol    uebersprungen", DIM))

    # --- Datenblatt -------------------------------------------------------------
    if DATASHEET in selection:
        folder = repo / "datasheets"
        existing = list(folder.glob(f"{part.lcsc_id}_*.pdf")) if folder.is_dir() else []
        if existing and not allowed(f"Datenblatt '{existing[0].name}'"):
            print(paint("  Datenblatt uebersprungen", DIM))
        else:
            name = safe_name(part.symbol.info.name) if part.symbol is not None else part.lcsc_id
            target = existing[0] if existing else folder / f"{part.lcsc_id}_{name}.pdf"
            error = download_datasheet(part.datasheet_url, target)
            (fail if error else ok)(f"  Datenblatt FEHLER: {error}" if error else f"  Datenblatt-> {target}")

    index.save()


def select_targets(
    selection: List[str], repo: Path, config: dict
) -> tuple:
    last = config.setdefault("last", {})
    sym_lib = fp_lib = dir_3d = None
    if SYMBOL in selection:
        sym_lib = choose_target(
            "Symbol-Library", repo, "symbols", ".kicad_sym", False, last.get("symbol"), create_symbol_lib
        )
        last["symbol"] = str(sym_lib)
    if SYMBOL in selection or FOOTPRINT in selection:
        fp_lib = choose_target(
            "Footprint-Library" + (" (fuer Referenz im Symbol)" if FOOTPRINT not in selection else ""),
            repo, "footprints", ".pretty", True, last.get("footprint"), create_dir,
            hint=sym_lib.name[: -len(".kicad_sym")] if sym_lib else "",
        )
        last["footprint"] = str(fp_lib)
    if STEP in selection:
        dir_3d = choose_target(
            "3D-Ordner", repo, "3dmodels", ".3dshapes", True, last.get("3d"), create_dir,
            hint=fp_lib.name[: -len(".pretty")] if fp_lib else "", hint_always=True,
        )
        last["3d"] = str(dir_3d)
    save_config(config)
    return sym_lib, fp_lib, dir_3d


def remove_unused_dirs() -> None:
    """Neu angelegte Library-Ordner entfernen, falls nichts hineingeschrieben wurde."""
    for path in CREATED_DIRS:
        try:
            path.rmdir()
        except OSError:
            pass
    CREATED_DIRS.clear()


def import_one(part: Part, selection: List[str], repo: Path, config: dict, targets: tuple, overwrite):
    heading(f"\nSchreibe {part.lcsc_id} ...")
    export_part(part, selection, repo, config, targets, overwrite)


# ----------------------------------------------------------------------------
# Ablaeufe
# ----------------------------------------------------------------------------


def valid_id(text: str) -> bool:
    return bool(re.fullmatch(r"C\d+", text, flags=re.IGNORECASE))


def interactive(repo: Path, config: dict) -> None:
    print(paint(f"Library-Klon: {repo}", DIM))
    print(paint("LCSC-ID eingeben (z. B. C2040), 'q' zum Beenden.", DIM))
    while True:
        lcsc_id = input("\n" + paint("LCSC-ID: ", MINT, BOLD)).strip().upper()
        if lcsc_id in ("Q", "QUIT", "EXIT"):
            break
        if not valid_id(lcsc_id):
            fail("Eine LCSC-ID beginnt mit C und besteht dann aus Ziffern.")
            continue
        print(paint("Lade Daten von EasyEDA ...", DIM))
        part = fetch_part(lcsc_id)
        print_part(part)
        available = part.available()
        if not available:
            warn("\nNichts zum Herunterladen verfuegbar.")
            continue
        selection = choose_parts(available)
        try:
            targets = select_targets(selection, repo, config)
            import_one(part, selection, repo, config, targets, overwrite=None)
        except (OSError, ValueError) as err:
            fail(f"Fehler beim Schreiben: {err}")
            continue
        finally:
            remove_unused_dirs()
        heading("\nFertig. Mit git im Klon pruefen und selbst committen/pushen:")
        print(paint(f"  git -C \"{repo}\" status", CYAN))


def batch(repo: Path, config: dict, file_path: str, overwrite: bool) -> int:
    path = Path(file_path)
    if not path.is_file():
        fail(f"Datei nicht gefunden: {path}")
        return 1
    ids = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            ids.append(line.upper())
    if not ids:
        fail("Keine IDs in der Datei.")
        return 1

    # Ziele einmal fuer alle Bauteile waehlen
    heading(f"{len(ids)} IDs. Ziel-Libraries fuer den ganzen Stapel waehlen:")
    targets = select_targets([SYMBOL, FOOTPRINT, STEP], repo, config)

    done, failed = [], []
    for n, lcsc_id in enumerate(ids, start=1):
        heading(f"\n[{n}/{len(ids)}] {lcsc_id}")
        if not valid_id(lcsc_id):
            fail("  ungueltige ID")
            failed.append(lcsc_id)
            continue
        part = fetch_part(lcsc_id)
        selection = part.available()
        if not selection:
            warn(f"  nichts verfuegbar. {part.error}".rstrip())
            failed.append(lcsc_id)
            continue
        try:
            import_one(part, selection, repo, config, targets, overwrite)
            done.append(lcsc_id)
        except (OSError, ValueError) as err:
            fail(f"  Fehler: {err}")
            failed.append(lcsc_id)
    heading(f"\nErfolgreich: {len(done)}   Fehlgeschlagen: {len(failed)}")
    for lcsc_id in failed:
        fail(f"  {lcsc_id}")
    return 1 if failed else 0


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="LCSC-Bauteile als Symbol, Footprint, 3D-Modell und Datenblatt in die Library laden."
    )
    parser.add_argument("--file", help="Textdatei mit LCSC-IDs (eine pro Zeile) statt Dialog")
    parser.add_argument("--overwrite", action="store_true", help="im Stapelmodus ueberschreiben")
    parser.add_argument("--debug", action="store_true", help="Debug-Ausgaben")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.ERROR, format="[%(levelname)s] %(message)s"
    )

    config = load_config()
    try:
        repo = ensure_repo(config)
        if args.file:
            return batch(repo, config, args.file, args.overwrite)
        interactive(repo, config)
    except (KeyboardInterrupt, EOFError):
        warn("\nAbgebrochen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
