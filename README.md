# LCSC-Bauteile in die KiCad-Library laden

Terminal-Tool: LCSC-ID eingeben, anzeigen was bei EasyEDA verfügbar ist
(Symbol, Footprint, 3D-STEP, Datenblatt), auswählen was geladen wird und in
welche Library es geschrieben wird.

## Installation

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

## Nutzung

```
.venv\Scripts\python lcsc_cli.py
```

Beim ersten Start wird der Pfad zum lokalen Klon der Library abgefragt
(gespeichert in `~/.lcsc_cli.json`). Danach pro Bauteil: ID eingeben,
Verfügbarkeit ansehen, Teile wählen, Symbol-Library (`*.kicad_sym`),
Footprint-Library (`*.pretty`) und 3D-Ordner (`*.3dshapes`) wählen oder neu
anlegen. Bestehende Einträge werden nur nach Rückfrage überschrieben.
Commit und Push erfolgen selbst mit git.

Stapelmodus mit einer Textdatei (eine ID pro Zeile, `#` für Kommentare):

```
.venv\Scripts\python lcsc_cli.py --file lcsc.txt [--overwrite]
```

Optional in `~/.lcsc_cli.json`: `"model_path_prefix": "${MEINE_LIB}"` lässt
die 3D-Pfade in den Footprints relativ zu einer KiCad-Umgebungsvariable
statt absolut schreiben.

Die Library-Auswahl ist ein Tippfeld mit Vorschlagsliste (Pfeiltasten). Erwartetes Layout im Klon: `symbols/*.kicad_sym`, `footprints/*.pretty`, `3dmodels/*.3dshapes`.

## Herkunft

Basiert auf [easyeda2kicad](https://github.com/uPesy/easyeda2kicad.py)
von uPesy (AGPL-3.0).
