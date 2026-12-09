#!/usr/bin/env python3
"""fA-2505 — Probe: findet der Prozess-Sammler den Runner ueberhaupt?

Der Fehler, den sie festhaelt (gemessen 30.11.2026 auf ti-30): `system_metrics`
enthielt seit dem 05.11.2026 keine Zeile mit `proc_role='runner'` mehr, waehrend ein
Runner lief und die GPU mit 100 % rechnete. Die Rolle `serve` wurde weiter
geschrieben — der Chart war voll, nichts war rot.

Zwei unabhaengige Gruende:
  1  es wurden nur die Kinder des HAUPT-Threads gelesen; Go startet den
     Unterprozess von einem beliebigen Thread aus (gemessen: task 2621, nicht 1960)
  2  der comm-Filter verlangte "ollama"; seit 0.40.6 heisst der Runner
     "llama-server"

Kein Docker, kein /proc des echten Systems: die Probe baut /proc-Baeume im
Temp-Verzeichnis und laesst die Auswahl darauf laufen.

KONTROLLFALL
    PROBE_OHNE_THREAD_SUCHE=1 python3 tests/probe_runner_pids.py

    stellt die alte Suche her (nur Haupt-Thread). Dann MUESSEN diese Faelle ROT
    werden, sonst prueft die Probe nichts:

        2  Kind haengt an einem NEBEN-Thread
        5  zwei Kinder, eines im Neben-Thread

    Gruen bleiben muessen 1, 3, 4 und 6 — sie haengen nicht an der Thread-Suche.
    Der comm-Teil (llama-server wird akzeptiert, bash nicht) laesst sich so NICHT
    gegenpruefen: er steckt in derselben Fassung. Fall 3 und 4 belegen ihn, der
    Schalter dreht ihn nicht um — das ist hier so gewollt und benannt, damit
    niemand aus einem gruenen Kontrollfall schliesst, der comm-Teil sei geprueft.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monitoring" / "collectors"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monitoring"))

from process import runner_pids_fuer, ist_runner  # noqa: E402

OHNE = os.environ.get("PROBE_OHNE_THREAD_SUCHE") == "1"
SERVE = 1960


def baum(wurzel, threads, prozesse):
    """threads: {tid: [Kind-PIDs]} · prozesse: {pid: comm}"""
    for tid, kinder in threads.items():
        d = wurzel / str(SERVE) / "task" / str(tid)
        d.mkdir(parents=True, exist_ok=True)
        (d / "children").write_text(" ".join(str(k) for k in kinder) + "\n")
    for pid, comm in prozesse.items():
        d = wurzel / str(pid)
        d.mkdir(parents=True, exist_ok=True)
        (d / "comm").write_text(comm + "\n")


def main():
    faelle = []

    def fall(nr, titel, threads, prozesse, erwartet, kontroll_rot):
        wurzel = Path(tempfile.mkdtemp(prefix="probe-fa2505-"))
        try:
            baum(wurzel, threads, prozesse)
            pids = runner_pids_fuer(SERVE, proc_root=wurzel,
                                   ueber_alle_threads=not OHNE)
            ist = [p for p in pids if ist_runner(p, proc_root=wurzel)]
            faelle.append((nr, titel, erwartet, ist, ist == erwartet, kontroll_rot))
        finally:
            shutil.rmtree(wurzel, ignore_errors=True)

    fall(1, "Kind am Haupt-Thread, comm=llama-server",
         {SERVE: [21104]}, {21104: "llama-server"}, [21104], False)
    fall(2, "Kind am NEBEN-Thread (der gemessene Fall)",
         {SERVE: [], 2621: [21104]}, {21104: "llama-server"}, [21104], True)
    fall(3, "comm=ollama bleibt erlaubt",
         {SERVE: [999]}, {999: "ollama"}, [999], False)
    fall(4, "comm=bash wird verworfen",
         {SERVE: [888]}, {888: "bash"}, [], False)
    fall(5, "zwei Kinder, eines im Neben-Thread",
         {SERVE: [777], 2621: [21104]},
         {777: "llama-server", 21104: "llama-server"}, [777, 21104], True)
    fall(6, "kein Kind",
         {SERVE: []}, {}, [], False)

    breit = max(len(t) for _, t, *_ in faelle)
    for nr, titel, erwartet, ist, ok, _ in faelle:
        print("%s  %d  %-*s  erwartet=%-14s ist=%s"
              % ("gruen" if ok else "ROT  ", nr, breit, titel, erwartet, ist))

    if len(faelle) != 6:
        print("\nFEHLER: %d Faelle gelaufen, 6 erwartet" % len(faelle))
        return 2

    rot = {nr for nr, _, _, _, ok, _ in faelle if not ok}
    soll_rot = {nr for nr, _, _, _, _, kr in faelle if kr}

    if not OHNE:
        print("\n%d Faelle, %d rot." % (len(faelle), len(rot)))
        if rot:
            print("Probe ROT: %s" % sorted(rot))
            return 1
        print("Probe gruen. Kontrollfall noch nicht gefahren — ohne ihn gilt das "
              "Ergebnis nicht:\n  PROBE_OHNE_THREAD_SUCHE=1 python3 %s"
              % Path(__file__).name)
        return 0

    print("\nKONTROLLFALL (nur Haupt-Thread): rot=%s, erwartet rot=%s"
          % (sorted(rot), sorted(soll_rot)))
    if rot == soll_rot:
        print("Kontrollfall bestanden: genau die Faelle, die an der Thread-Suche "
              "haengen, sind rot.")
        return 0
    print("Kontrollfall NICHT bestanden — zuviel gruen: %s, zuviel rot: %s"
          % (sorted(soll_rot - rot), sorted(rot - soll_rot)))
    return 1


if __name__ == "__main__":
    sys.exit(main())
