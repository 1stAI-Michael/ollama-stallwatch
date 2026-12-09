#!/usr/bin/env python3
"""fA-2503 — Probe: traegt die Modellspalte den Namen des Modells, das WIRKLICH lief?

Der Fehler, den sie festhaelt (gemessen 30.11.2026 auf ti-30, ollama 0.40.6): die
Meldungen "finished setting up" / "context for request finished" kommen in zwei
Formen. 148-mal mit `runner.name=<name>`, 44-mal nur mit `runner.model=<Blob-Pfad>`
oder ganz ohne Feld. Der Parser kannte nur die erste Form und liess in den anderen
den Namen des VORIGEN Runners stehen — die Spalte trug dann nicht NULL, sondern
einen falschen Namen. Das scheitert nicht, es antwortet nur anders.

Keine Inferenz, kein Docker, kein Zugriff auf den laufenden Dienst: die Probe baut
einen eigenen Manifest-Baum im Temp-Verzeichnis und schiebt Protokollzeilen durch.

KONTROLLFALL
    PROBE_OHNE_BLOB_AUFLOESUNG=1 python3 tests/probe_logparser_modell.py

    schaltet die Blob-Aufloesung ab (= alte Fassung). Dann MUESSEN genau diese
    Faelle ROT werden, sonst prueft die Probe nichts:

        2  Blob-Zeile wird aufgeloest
        3  unbekannter Blob -> NULL
        4  kein Erben nach unbekanntem Blob
        6  Alias-Blob -> erster Name
        7  Blob mit verschiedenen Grundnamen -> NULL
        8  Rueckfall des gemessenen Fehlers (Name A, dann Blob B -> B)
       10  Scheduler-Zeile je Anfrage wird gelesen
       11  gescheiterter Lauf traegt sein eigenes Modell, nicht das vorige
       12  Scheduler-Zeile mit unbekanntem Blob -> NULL

    Gruen bleiben muessen dabei 1, 5 und 9 — sie haengen nicht an der Aufloesung.
    Die Probe endet mit Exit 0, wenn genau diese Aufteilung eintritt.
"""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monitoring" / "collectors"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monitoring"))

from ollama_logs import BlobNamen, ModellSpur  # noqa: E402

OHNE = os.environ.get("PROBE_OHNE_BLOB_AUFLOESUNG") == "1"

BLOB_QWEN = "d4b8b4f4c350f5d322dc8235175eeae02d32c6f3fd70bdb9ea481e3abb7d7fc4"
BLOB_GEMMA = "7462734796d67c4098e2b1f7ba8e4ba51c0b4c1b2a3d4e5f60718293a4b5c6d7"
BLOB_ALIAS = "9999d473417a8e17aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
BLOB_FREMD = "abcabcabcabcabcabcabcabcabcabcabcabcabcabcabcabcabcabcabcabcabca"
BLOB_UNBEKANNT = "0000000000000000000000000000000000000000000000000000000000000000"

MODELL = "application/vnd.ollama.image.model"


def baum_bauen(wurzel):
    """Manifest-Baum wie ollama ihn anlegt: <wurzel>/<ns>/<modell>/<tag>."""
    def schreib(pfad, digest):
        p = wurzel / pfad
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({
            "schemaVersion": 2,
            "layers": [
                {"mediaType": MODELL, "digest": "sha256:" + digest},
                {"mediaType": "application/vnd.ollama.image.license",
                 "digest": "sha256:" + "11" * 32},
            ],
        }))
    schreib("library/qwen3.5/27b", BLOB_QWEN)
    schreib("library/gemma3/27b", BLOB_GEMMA)
    # Alias-Paar: gleiche Gewichte, zwei Etiketten (so steht llama3.2-vision da)
    schreib("library/llama3.2-vision/11b", BLOB_ALIAS)
    schreib("library/llama3.2-vision/latest", BLOB_ALIAS)
    # Derselbe Blob unter zwei VERSCHIEDENEN Grundnamen — darf nicht geraten werden
    schreib("library/modell-a/1b", BLOB_FREMD)
    schreib("library/modell-b/1b", BLOB_FREMD)
    schreib("alibayram/medgemma/27b", "cc" * 32)


# Zeilenformen, verbatim aus dem Protokoll von ti-30 (30.11.2026)
Z_NAME_GEMMA = ('time=2026-11-30T10:22:31.000Z level=DEBUG source=sched.go:808 '
                'msg="context for request finished" '
                'runner.name=registry.ollama.ai/library/gemma3:27b '
                'runner.pid=1074 runner.num_ctx=8192')
Z_BLOB_QWEN = ('time=2026-11-30T11:06:28.049Z level=DEBUG source=sched.go:800 '
               'msg="finished setting up" runner.size="17.0 GiB" runner.vram="17.0 GiB" '
               'runner.parallel=1 runner.model=/root/.ollama/models/blobs/sha256-'
               + BLOB_QWEN)
Z_BLOB_UNBEKANNT = Z_BLOB_QWEN.replace(BLOB_QWEN, BLOB_UNBEKANNT)
Z_BLOB_ALIAS = Z_BLOB_QWEN.replace(BLOB_QWEN, BLOB_ALIAS)
Z_BLOB_FREMD = Z_BLOB_QWEN.replace(BLOB_QWEN, BLOB_FREMD)
# Pro-Anfrage-Zeilen des Schedulers (fallen VOR der GIN-Zeile derselben Anfrage)
Z_SCHED_QWEN = ('time=2026-11-30T11:06:37.756Z level=DEBUG source=sched.go:1429 '
                'msg="evaluating already loaded" '
                'model=/root/.ollama/models/blobs/sha256-' + BLOB_QWEN)
# Fall 11 muss die Groesse UMDREHEN, nicht neutralisieren: der Vorgaenger-Name und
# das Modell der Scheduler-Zeile muessen VERSCHIEDEN sein, sonst ist der Fall auch
# mit der alten Fassung gruen (am 30.11.2026 genau so passiert — der Kontrollfall
# hat es gemeldet). Vorlage ist der gemessene Fall: gemma2 lief, phi3 scheiterte,
# und die DB schrieb gemma2 an den phi3-Fehlschlag.
Z_SCHED_QWEN_LADEN = ('time=2026-11-30T17:10:18.850Z level=DEBUG source=sched.go:348 '
                      'msg="loading first model" '
                      'model=/root/.ollama/models/blobs/sha256-' + BLOB_QWEN)
Z_SCHED_UNBEKANNT = Z_SCHED_QWEN.replace(BLOB_QWEN, BLOB_UNBEKANNT)
Z_NACKT = ('time=2026-11-30T12:39:52.875Z level=DEBUG source=sched.go:808 '
           'msg="context for request finished"')
Z_FREMD = ('time=2026-11-30T11:09:14.605Z level=INFO source=sched.go:602 '
           'msg="llama-server model predicted to exceed available memory, evicting"')


def main():
    wurzel = Path(tempfile.mkdtemp(prefix="probe-fa2503-"))
    try:
        baum_bauen(wurzel)
        faelle = []

        def fall(nr, titel, zeilen, erwartet, kontroll_rot, start=None):
            spur = ModellSpur(BlobNamen(wurzel, aktiv=not OHNE))
            if start:
                spur.zeile(start)
            ergebnis = None
            for z in zeilen:
                ergebnis = spur.zeile(z)
            ist = spur.modell if erwartet != "keine-runner-zeile" else (
                "keine-runner-zeile" if ergebnis is None else "runner-zeile")
            faelle.append((nr, titel, erwartet, ist, ist == erwartet, kontroll_rot))

        fall(1, "Zeile MIT runner.name", [Z_NAME_GEMMA], "gemma3:27b", False)
        fall(2, "Zeile NUR mit runner.model=blob", [Z_BLOB_QWEN], "qwen3.5:27b", True)
        fall(3, "unbekannter Blob -> NULL", [Z_BLOB_UNBEKANNT], None, True,
             start=Z_NAME_GEMMA)
        fall(4, "kein Erben nach unbekanntem Blob", [Z_BLOB_UNBEKANNT, Z_NACKT],
             None, True, start=Z_NAME_GEMMA)
        fall(5, "Runner-Zeile ohne Kennung -> voriger Wert bleibt", [Z_NACKT],
             "gemma3:27b", False, start=Z_NAME_GEMMA)
        fall(6, "Alias-Blob (gleiche Gewichte) -> erster Name",
             [Z_BLOB_ALIAS], "llama3.2-vision:11b", True)
        fall(7, "Blob mit verschiedenen Grundnamen -> NULL", [Z_BLOB_FREMD], None, True,
             start=Z_NAME_GEMMA)
        fall(8, "gemessener Fehler: Name A, dann Blob B -> B", [Z_BLOB_QWEN],
             "qwen3.5:27b", True, start=Z_NAME_GEMMA)
        fall(9, "fremde Zeile ist keine Runner-Zeile", [Z_FREMD],
             "keine-runner-zeile", False)
        fall(10, "Scheduler-Zeile je Anfrage", [Z_SCHED_QWEN], "qwen3.5:27b", True)
        fall(11, "gescheiterter Lauf: eigenes Modell, nicht das vorige",
             [Z_SCHED_QWEN_LADEN], "qwen3.5:27b", True, start=Z_NAME_GEMMA)
        fall(12, "Scheduler-Zeile mit unbekanntem Blob -> NULL",
             [Z_SCHED_UNBEKANNT], None, True, start=Z_NAME_GEMMA)

        breit = max(len(t) for _, t, *_ in faelle)
        for nr, titel, erwartet, ist, ok, _ in faelle:
            print("%s  %d  %-*s  erwartet=%-22s ist=%s"
                  % ("gruen" if ok else "ROT  ", nr, breit, titel,
                     repr(erwartet), repr(ist)))

        gelaufen = len(faelle)
        if gelaufen != 12:
            print("\nFEHLER: %d Faelle gelaufen, 12 erwartet — der Lauf war unvollstaendig"
                  % gelaufen)
            return 2

        rot = {nr for nr, _, _, _, ok, _ in faelle if not ok}
        soll_rot = {nr for nr, _, _, _, _, kr in faelle if kr}

        if not OHNE:
            print("\n%d Faelle, %d rot." % (gelaufen, len(rot)))
            if rot:
                print("Probe ROT: %s" % sorted(rot))
                return 1
            print("Probe gruen. Kontrollfall noch nicht gefahren — ohne ihn gilt das "
                  "Ergebnis nicht:\n  PROBE_OHNE_BLOB_AUFLOESUNG=1 python3 %s"
                  % Path(__file__).name)
            return 0

        print("\nKONTROLLFALL (Aufloesung AUS): rot=%s, erwartet rot=%s"
              % (sorted(rot), sorted(soll_rot)))
        if rot == soll_rot:
            print("Kontrollfall bestanden: genau die Faelle, die an der Aufloesung "
                  "haengen, sind rot. Die Probe prueft also etwas.")
            return 0
        print("Kontrollfall NICHT bestanden — zuviel gruen: %s, zuviel rot: %s"
              % (sorted(soll_rot - rot), sorted(rot - soll_rot)))
        return 1
    finally:
        shutil.rmtree(wurzel, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
