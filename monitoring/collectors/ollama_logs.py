#!/usr/bin/env python3
"""Ollama log parser — follows docker logs, extracts request metadata."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from db import CONFIG, connect

CONTAINER = CONFIG["ollama"]["container_name"]
COMPOSE_FILE = CONFIG["ollama"]["compose_file"]

GIN_PATTERN = re.compile(
    r'\[GIN\]\s+(\d{4}/\d{2}/\d{2})\s+-\s+(\d{2}:\d{2}:\d{2})\s+\|\s+(\d+)\s+\|'
    r'\s+([^\|]+?)\s+\|\s+([^\|]+?)\s+\|\s+(\w+)\s+"([^"]+)"'
)
RUNNER_PATTERN = re.compile(
    r'msg="(?:finished setting up|context for request finished)"\s+'
    r'runner\.name=registry\.ollama\.ai/(?:library/)?([^\s]+)'
)
# fA-2503: 0.40.6 schreibt dieselben beiden Meldungen in ZWEI Formen. Gezaehlt am
# 30.11.2026 im laufenden Protokoll (20.000 Zeilen): 148-mal mit runner.name=<name>,
# 44-mal ohne — dann steht dort nur runner.model=<Blob-Pfad>, oder gar kein Feld.
# In diesen 44 Faellen blieb der Name des VORIGEN Runners stehen und wurde der
# naechsten GIN-Zeile angeheftet: die Modellspalte trug nicht NULL, sondern einen
# FALSCHEN Namen (gemessen 30.11.: Zeile 11:06:37 trug gemma3:27b, gelaufen ist
# qwen3.5:27b). Es scheitert nicht, es antwortet nur anders — darum der Blob als
# zweite Quelle und kein Erben mehr, wo ein Runner benannt aber unbestimmbar ist.
RUNNER_ZEILE_PATTERN = re.compile(
    r'msg="(?:finished setting up|context for request finished)"'
)
RUNNER_BLOB_PATTERN = re.compile(
    r'runner\.model=\S*?blobs/sha256-([0-9a-f]{12,64})'
)
# Die bessere Quelle, gemessen 30.11.2026: diese beiden Meldungen des Schedulers
# fallen JE ANFRAGE und vor deren GIN-Zeile — 138 Stueck gegen 139 GIN-Zeilen mit
# Inferenz im selben Protokollauszug. Sie tragen den Blob auch dann, wenn der Lauf
# gleich danach scheitert ("Load failed"), und genau dort hat die alte Fassung den
# Namen des vorigen Modells angeheftet (gemessen: ein phi3-Fehlschlag stand als
# gemma2:2b in der DB). Die Runner-Zeilen unten bleiben als zweite Quelle, damit
# Hosts ohne models_dir sich genau wie vorher verhalten.
SCHED_MODELL_PATTERN = re.compile(
    r'msg="(?:loading first model|evaluating already loaded)"\s+'
    r'model=\S*?blobs/sha256-([0-9a-f]{12,64})'
)
MODELL_MEDIATYPE = "application/vnd.ollama.image.model"


class BlobNamen:
    """Loest einen Modell-Blob in einen Modellnamen auf (Manifest-Baum von ollama).

    `aktiv=False` schaltet die Aufloesung ab und stellt das alte Verhalten her —
    das ist der Kontrollfall der Probe (PROBE_OHNE_BLOB_AUFLOESUNG=1).
    """

    NEULESE_ABSTAND_S = 60

    def __init__(self, wurzel, aktiv=True):
        self.wurzel = Path(wurzel) if wurzel else None
        self.aktiv = aktiv
        self.index = {}
        self.gelesen = 0.0
        if self.aktiv:
            self.neu_lesen()

    def neu_lesen(self):
        self.gelesen = time.monotonic()
        self.index = {}
        if not self.wurzel or not self.wurzel.is_dir():
            return
        for datei in self.wurzel.rglob("*"):
            if not datei.is_file():
                continue
            teile = datei.relative_to(self.wurzel).parts
            if len(teile) < 2:
                continue
            # Der Baum ist <wurzel>/<registry>/<ns>/<modell>/<tag>; die Wurzel aus
            # der Konfiguration kann vor oder hinter dem Registry-Namen liegen.
            if len(teile) >= 3 and "." in teile[0]:
                teile = teile[1:]
            if teile[0] == "library" and len(teile) >= 3:
                teile = teile[1:]
            name = "/".join(teile[:-1]) + ":" + teile[-1]
            try:
                manifest = json.loads(datei.read_text())
            except (OSError, ValueError):
                continue
            for schicht in manifest.get("layers", []):
                if schicht.get("mediaType") != MODELL_MEDIATYPE:
                    continue
                digest = str(schicht.get("digest", "")).split(":")[-1]
                if digest:
                    self.index.setdefault(digest, set()).add(name)

    def name(self, digest):
        """Modellname oder None. None heisst 'nicht bestimmbar', nicht 'wie vorher'."""
        if not self.aktiv:
            return None
        treffer = self._suche(digest)
        if treffer is None and time.monotonic() - self.gelesen > self.NEULESE_ABSTAND_S:
            self.neu_lesen()
            treffer = self._suche(digest)
        if not treffer:
            return None
        namen = sorted(treffer)
        if len(namen) == 1:
            return namen[0]
        # Mehrere Namen auf demselben Blob sind Alias-Paare (gemessen 30.11.2026:
        # llama3.2-vision 11b/latest, llama3.1 8b/8b-custom) — gleiche Gewichte,
        # anderes Etikett. Dann ist nur die Marke unsicher, nicht das Modell, also
        # die erste nach Sortierung. Verschiedene Grundnamen auf einem Blob waeren
        # etwas anderes und bleiben NULL.
        grund = {n.split(":")[0] for n in namen}
        return namen[0] if len(grund) == 1 else None

    def _suche(self, digest):
        if digest in self.index:
            return self.index[digest]
        for bekannt, namen in self.index.items():
            if bekannt.startswith(digest) or digest.startswith(bekannt):
                return namen
        return None


class ModellSpur:
    """Haelt fest, welches Modell der laufende Runner traegt."""

    def __init__(self, namen):
        self.namen = namen
        self.modell = None

    def zeile(self, line):
        """None = keine Runner-Zeile; sonst (True, name_oder_None) = abgearbeitet.

        Grenze, die bleibt: laufen zwei Anfragen auf ZWEI verschiedene Modelle
        gleichzeitig, kann die Zuordnung "letzte Scheduler-Zeile gilt" daneben
        liegen — die GIN-Zeile selbst nennt kein Modell, also ist das aus dem
        Protokoll nicht aufloesbar.

        Eine Runner-Zeile OHNE jede Kennung (kein runner.name, kein runner.model)
        kuendigt keinen neuen Runner an — dort bleibt der bisherige Wert stehen.
        Geerbt wird also nur, wo nichts Neues gemeldet wurde; sobald eine Zeile
        einen Runner benennt und er nicht bestimmbar ist, wird NULL geschrieben.
        """
        if self.namen.aktiv:
            geplant = SCHED_MODELL_PATTERN.search(line)
            if geplant:
                self.modell = self.namen.name(geplant.group(1))
                return (True, self.modell)
        if not RUNNER_ZEILE_PATTERN.search(line):
            return None
        treffer = RUNNER_PATTERN.search(line)
        if treffer:
            self.modell = treffer.group(1)
            return (True, self.modell)
        blob = RUNNER_BLOB_PATTERN.search(line)
        if blob:
            if self.namen.aktiv:
                self.modell = self.namen.name(blob.group(1))
            return (True, self.modell)
        return (True, self.modell)


def modellspur_bauen():
    """ModellSpur mit dem Manifest-Baum dieses Hosts; Schalter fuer den Kontrollfall."""
    aktiv = os.environ.get("PROBE_OHNE_BLOB_AUFLOESUNG") != "1"
    wurzel = CONFIG["ollama"].get("models_dir")
    return ModellSpur(BlobNamen(wurzel, aktiv=aktiv))
# Token-count source: 'loading cache slot' emits prompt=N in *tokens*
# (cache.go in Ollama). The earlier 'completion request' line also has
# prompt=N, but there it is len(req.Prompt) — bytes/chars, not tokens
# (~3-4x the token count for typical text). Use cache.go for charts.
#
# ZWEI Fassungen, weil Ollama die Zeile zwischen 0.19.0 und 0.40.x umbenannt hat
# (gemessen 20.10.2026 im Schatten-Behaelter, fA-1579 Stufe 1c):
#
#   0.19.0   msg="loading cache slot" id=0 cache=0 prompt=19 used=0 remaining=19
#   0.40.6   slot operator(): id 0 | task 0 | new prompt, n_ctx_slot = 8192,
#                             n_keep = 4, task.n_tokens = 19
#
# Der Collector waere nach einem Update NICHT gescheitert: er haette weiter Zeilen
# geschrieben, nur ohne prompt_tokens — der Token-Chart waere leer geblieben und
# niemand haette einen Fehler gesehen. Darum beide Muster, nicht eines ersetzt: die
# Produktion faehrt bis zum Umstieg 0.19.0, danach 0.40.x, und derselbe Collector
# muss beides lesen.
#
# Warum task.n_tokens und nicht "prompt eval time = ... / N tokens": task.n_tokens ist
# die GANZE Prompt-Laenge, genau wie das alte prompt=N. Die print_timing-Zeile nennt nur
# die neu berechneten Token (bei Prefix-Treffern weniger) — damit waere der Chart nach
# dem Update nicht mehr mit dem davor vergleichbar.
#
# NICHT nehmen: msg="llama-server completion request" ... prompt_len=99. Das ist auch in
# 0.40.6 die Zeichenlaenge, nicht die Tokenzahl (gemessen: prompt_len=99 bei 19 Token).
PROMPT_TOKENS_PATTERN = re.compile(
    r'msg="loading cache slot".*?prompt=(\d+)'                    # 0.19.0
    r'|new prompt,.*?task\.n_tokens\s*=\s*(\d+)'                 # 0.40.x
)


def parse_duration(dur_str):
    """Parse Go's time.Duration string (e.g. '1h2m3s', '4.999605ms', '8.005s').

    Each unit is matched with a strict suffix to avoid e.g. '999605m' being
    pulled out of '4.999605ms'. Hours/minutes/seconds are word-boundary'd
    so they don't bleed into ms/us/ns.
    """
    dur_str = dur_str.strip()
    total_ms = 0.0
    h = re.search(r'(\d+(?:\.\d+)?)h', dur_str)
    if h:
        total_ms += float(h.group(1)) * 3_600_000
    m = re.search(r'(\d+(?:\.\d+)?)m(?![sn])', dur_str)  # m not followed by s/n
    if m:
        total_ms += float(m.group(1)) * 60_000
    s = re.search(r'(\d+(?:\.\d+)?)s$', dur_str)        # s only at end of string
    if not s:
        s = re.search(r'(?<![mun\xb5])(\d+(?:\.\d+)?)s', dur_str)  # s not preceded by m/u/n/µ
    if s:
        total_ms += float(s.group(1)) * 1000
    ms = re.search(r'(\d+(?:\.\d+)?)ms', dur_str)
    if ms:
        total_ms += float(ms.group(1))
    us = re.search(r'(\d+(?:\.\d+)?)[uµ]s', dur_str)
    if us:
        total_ms += float(us.group(1)) / 1000
    ns = re.search(r'(\d+(?:\.\d+)?)ns', dur_str)
    if ns:
        total_ms += float(ns.group(1)) / 1_000_000
    return round(total_ms, 3)


def main():
    if shutil.which("docker") is None:
        print("ollama_logs: docker not found, exiting cleanly", file=sys.stderr)
        return 0

    # Skip if container does not exist (portable across hosts without Ollama)
    # Zeitgrenze (fA-1923): haengt der docker-Daemon hier, kommt der Parser nie
    # bis zum Folgen der Protokolle — die Unit bleibt "active" und der
    # Anfrage-Chart bleibt leer, ohne dass etwas rot wird.
    try:
        chk = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", CONTAINER],
            capture_output=True, text=True, timeout=10
        )
    except subprocess.TimeoutExpired:
        print("ollama_logs: docker inspect ueber 10s - Abbruch, Restart greift",
              file=sys.stderr)
        return 1
    if chk.returncode != 0:
        print(f"ollama_logs: container '{CONTAINER}' not present, exiting cleanly", file=sys.stderr)
        return 0

    conn = connect()
    running = True
    spur = modellspur_bauen()
    current_prompt_tokens = None
    last_request_rowid = None

    def shutdown(signum, frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    print(f"ollama_logs: following {CONTAINER}", file=sys.stderr)

    proc = subprocess.Popen(
        ["docker", "compose", "-f", COMPOSE_FILE, "logs", "--follow",
         "--since", "1s", "--no-color", CONTAINER],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1
    )

    try:
        for line in proc.stdout:
            if not running:
                break

            runner_treffer = spur.zeile(line)
            if runner_treffer is not None:
                # Nachtrag nur mit einem bestimmten Namen: eine Zeile, die als NULL
                # steht, ist eine fehlende Messung — ein geratener Name waere eine
                # zweite Wahrheit (fA-2503).
                if last_request_rowid and spur.modell:
                    conn.execute(
                        "UPDATE ollama_requests SET model=? WHERE rowid=? AND model IS NULL",
                        (spur.modell, last_request_rowid)
                    )
                    last_request_rowid = None
                continue

            tok_match = PROMPT_TOKENS_PATTERN.search(line)
            if tok_match:
                # Gruppe 1 = 0.19.0-Fassung, Gruppe 2 = 0.40.x-Fassung; genau eine traegt.
                treffer = tok_match.group(1) or tok_match.group(2)
                current_prompt_tokens = int(treffer)
                continue

            gin_match = GIN_PATTERN.search(line)
            if gin_match:
                date_str = gin_match.group(1).replace("/", "-")
                time_str = gin_match.group(2)
                timestamp = f"{date_str}T{time_str}Z"
                status = int(gin_match.group(3))
                duration_ms = parse_duration(gin_match.group(4))
                client_ip = gin_match.group(5).strip()
                method = gin_match.group(6)
                endpoint = gin_match.group(7)

                if endpoint in ("/", "/api/ps", "/api/version", "/api/tags"):
                    continue

                # /v1/* is the OpenAI-compatible path — that is what agentic
                # clients (Claude/Codex CLI, eval-gate) use. Without it their
                # requests land with model=NULL and stay invisible in the
                # per-model latency series. The runner/cache DEBUG lines that
                # carry model and prompt tokens are scheduler-level and fire
                # for /v1 exactly as they do for /api.
                is_inference = endpoint in ("/api/chat", "/api/generate",
                                            "/v1/chat/completions", "/v1/completions")

                # Real inference cannot complete in <50ms — even a single-token
                # decode is many ms. Sub-50ms inference calls are keep-alive /
                # probe / stream-closer calls and would otherwise consume the
                # cached prompt_tokens slot intended for the next real request.
                # Drop them entirely.
                if is_inference and duration_ms < 50:
                    continue

                model = spur.modell if is_inference else None
                prompt_tokens = current_prompt_tokens if is_inference else None

                cursor = conn.execute(
                    "INSERT INTO ollama_requests (timestamp, client_ip, method, endpoint, "
                    "status, duration_ms, model, prompt_tokens) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (timestamp, client_ip, method, endpoint, status, duration_ms,
                     model, prompt_tokens)
                )

                if is_inference and model is None:
                    last_request_rowid = cursor.lastrowid
                else:
                    last_request_rowid = None

                if model:
                    current_prompt_tokens = None
    except Exception as e:
        print(f"ollama_logs error: {e}", file=sys.stderr)
    finally:
        proc.terminate()
        proc.wait()
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
