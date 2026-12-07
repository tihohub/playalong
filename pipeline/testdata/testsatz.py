#!/usr/bin/env python3
"""Testsatz für den Rohentwurf: synthetische Aufnahmen mit bekannter Melodie erzeugen und messen.

Nur für die Entwicklung. Die Audiodateien landen im angegebenen Ordner, nicht im Repo.

    python testdata/testsatz.py erzeugen ORDNER
    python testdata/testsatz.py messen ORDNER [--verfahren schnell ki] [--spuren echt|orakel|leck]

Erzeugen: 6 Bach-Choräle (gemeinfrei, aus dem music21-Korpus) in 4 Besetzungen. Der Sopran ist die
Melodie, Alt/Tenor/Bass die Begleitung. Klangerzeugung mit FluidSynth und dem SoundFont FluidR3_GM
(MIT-Lizenz). Je Stück entstehen: <name>.wav (Mischung), <name>.json (Melodie: [Beginn, Ende, MIDI]),
<name>.mel.wav (nur Melodie) und <name>.acc.wav (nur Begleitung ohne Schlagzeug).

Messen: F1 nach mir_eval (Einsatz ±100 ms, Tonhöhe ±50 Cent, Ende egal) je Stück und Besetzung,
dazu die häufigsten Tonhöhenabweichungen der zeitlich getroffenen Töne (z. B. -12 = Oktave zu tief).
Für die KI gibt --spuren an, woher die Spuren kommen:
  echt    Demucs trennt die Mischung (wie im Betrieb; braucht die eingerichtete KI-Erweiterung)
  orakel  ideale Trennung: Melodie- und Begleitspur direkt aus der Erzeugung
  leck    wie orakel, aber 40 % der Begleitung „läuft“ in die Melodiespur (typisch für Demucs,
          z. B. Trompete + Keyboards in „Rest“)
orakel/leck brauchen nur Basic Pitch (KI-Erweiterung), kein Demucs.

Benötigt: pip install music21 pretty_midi mir_eval soundfile; FluidSynth als Programm
(Linux: apt install fluidsynth fluid-soundfont-gm).
"""
from __future__ import annotations

import argparse
import collections
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CHORALES = ["bwv1.6", "bwv10.7", "bwv104.6", "bwv108.6", "bwv11.6", "bwv110.7"]
TEMPO = 84
SOUNDFONT = "/usr/share/sounds/sf2/FluidR3_GM.sf2"
# GM-Programme; mel_spur/acc_spur: in welcher Demucs-Spur der Klang landen würde (für orakel/leck)
SETS = {
    "A_klarinette_streicher": dict(mel=71, acc=48, mel_spur="other", acc_spur="piano"),
    "B_gesang_klavier": dict(mel=53, acc=0, mel_spur="vocals", acc_spur="piano"),
    "C_trompete_band": dict(mel=56, acc=4, bass=33, drums=True, mel_spur="other", acc_spur="piano"),
    "D_gitarre_streicher": dict(mel=24, acc=48, mel_spur="guitar", acc_spur="piano"),
}
LEAK = 0.4


# --------------------------------------------------------------------------- erzeugen

def _render(pm, stem: Path, soundfont: str) -> None:
    pm.write(str(stem) + ".mid")
    subprocess.run(["fluidsynth", "-ni", "-g", "0.6", "-r", "22050", "-F", str(stem) + ".wav", soundfont,
                    str(stem) + ".mid"], check=True, capture_output=True)
    Path(str(stem) + ".mid").unlink()


def erzeugen(out: Path, soundfont: str) -> None:
    import pretty_midi
    from music21 import corpus

    out.mkdir(parents=True, exist_ok=True)
    sec = 60 / TEMPO
    lead = 1.0

    def notes_of(part):
        res = []
        for n in part.flatten().notes:
            s, d = float(n.offset) * sec + lead, float(n.quarterLength) * sec
            if d > 0:
                res.append((s, s + d, [p.midi for p in n.pitches]))
        return res

    for bwv in CHORALES:
        parts = corpus.parse("bach/" + bwv).parts
        sop = [(s, e, p[0]) for s, e, p in notes_of(parts[0])]
        others = [notes_of(pp) for pp in parts[1:4]]
        end = max(e for _, e, _ in sop)
        for name, cfg in SETS.items():
            def track(prog, notes, vel, shift=0, drum=False):
                ins = pretty_midi.Instrument(prog, is_drum=drum)
                for s, e, ps in notes:
                    for p in (ps if isinstance(ps, list) else [ps]):
                        ins.notes.append(pretty_midi.Note(vel, p + shift, s, e - 0.02))
                return ins

            mel = track(cfg["mel"], sop, 100)
            upper = others if "bass" not in cfg else others[:2]
            acc = [track(cfg["acc"], [n for v in upper for n in v], 72)]
            if "bass" in cfg:
                acc.append(track(cfg["bass"], [(s, e, ps[0]) for s, e, ps in others[2]], 90, shift=-12))
            drums = []
            if cfg.get("drums"):
                hits, t, k = [], lead, 0
                while t < end:
                    hits.append((t, t + 0.1, 36 if k % 2 == 0 else 38))
                    hits += [(t, t + 0.05, 42), (t + sec / 2, t + sec / 2 + 0.05, 42)]
                    t, k = t + sec, k + 1
                drums = [track(0, hits, 90, drum=True)]
            stem = out / f"{name}__{bwv}"
            for suffix, instruments in (("", [mel, *acc, *drums]), (".mel", [mel]), (".acc", acc)):
                pm = pretty_midi.PrettyMIDI(initial_tempo=TEMPO)
                pm.instruments = instruments
                _render(pm, Path(str(stem) + suffix), soundfont)
            Path(str(stem) + ".json").write_text(json.dumps([[s, e, p] for s, e, p in sop]))
        print(f"{bwv}: {len(sop)} Melodietöne", flush=True)


# --------------------------------------------------------------------------- messen

def _score(ref, est, tol=0.1):
    import mir_eval
    import numpy as np

    if not est:
        return 0.0, collections.Counter()
    ri = np.array([[s, e] for s, e, _ in ref])
    ei = np.array([[s, max(e, s + 0.01)] for s, e, _ in est])
    rp = mir_eval.util.midi_to_hz(np.array([p for *_, p in ref], float))
    ep = mir_eval.util.midi_to_hz(np.array([p for *_, p in est], float))
    f1 = mir_eval.transcription.precision_recall_f1_overlap(ri, rp, ei, ep, onset_tolerance=tol,
                                                             offset_ratio=None)[2]
    hits = mir_eval.transcription.match_note_onsets(ri, ei, onset_tolerance=tol)
    return float(f1), collections.Counter(int(est[j][2] - ref[i][2]) for i, j in hits)


def _fake_separation(folder: Path, mode: str):
    """ki.separate_and_transcribe ersetzen: Basic Pitch auf vorgegebenen Spuren (orakel/leck)."""
    import soundfile as sf

    from playalong import ki

    def separate(audio, progress=print):
        audio = Path(audio)
        name = audio.stem
        cfg = SETS[name.split("__")[0]]
        cache = folder / "_ki" / f"{name}.{mode}"
        result = cache / "ergebnis.json"
        if not result.exists():
            mel = Path(str(audio)[:-4] + ".mel.wav")
            acc = Path(str(audio)[:-4] + ".acc.wav")
            if mode == "leck":
                a, sr = sf.read(mel)
                b, _ = sf.read(acc)
                n = min(len(a), len(b))
                cache.mkdir(parents=True, exist_ok=True)
                mel = cache / "melodie_mit_leck.wav"
                sf.write(mel, a[:n] + LEAK * b[:n], sr)
            ki._run([str(ki.python_exe()), "-I", str(ki.WORKER), "--out", str(cache), "--spuren",
                     f"{cfg['mel_spur']}={mel}", f"{cfg['acc_spur']}={acc}"], lambda m: None, "Basic Pitch")
        return json.loads(result.read_text(encoding="utf-8"))

    ki.separate_and_transcribe = separate


def messen(folder: Path, verfahren: list[str], spuren: str, muster: str) -> dict:
    import numpy as np

    from playalong import transcribe as T

    if spuren != "echt":
        _fake_separation(folder, spuren)
    summary = {}
    for verf in verfahren:
        per_set = collections.defaultdict(list)
        print(f"== Verfahren {verf}" + (f" (Spuren: {spuren})" if verf != "schnell" else ""))
        for wav in sorted(folder.glob(f"{muster}.wav")):
            if wav.name.endswith((".mel.wav", ".acc.wav")):
                continue
            ref = [tuple(x) for x in json.loads(Path(str(wav)[:-4] + ".json").read_text())]
            d = T.transcribe(str(wav), wav.stem, verfahren=verf, progress=lambda m: None)
            f1, diff = _score(ref, d.notes)
            per_set[wav.stem.split("__")[0]].append(f1)
            top = ", ".join(f"{k:+d}:{v}" for k, v in diff.most_common(4))
            print(f"  {wav.stem:36s} F1 {f1:.2f}  Töne {len(d.notes):3d}/{len(ref):3d}  {d.mode[:16]:16s} "
                  f"Abweichungen {top}", flush=True)
        res = {k: round(float(np.mean(v)), 2) for k, v in per_set.items()}
        res["gesamt"] = round(float(np.mean([x for v in per_set.values() for x in v])), 2) if per_set else 0.0
        for k, v in res.items():
            print(f"  {k:28s} {v:.2f}")
        summary[verf] = res
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("erzeugen")
    e.add_argument("ordner", type=Path)
    e.add_argument("--soundfont", default=SOUNDFONT)
    m = sub.add_parser("messen")
    m.add_argument("ordner", type=Path)
    m.add_argument("--verfahren", nargs="+", default=["schnell", "ki"], choices=["schnell", "ki", "auto"])
    m.add_argument("--spuren", default="echt", choices=["echt", "orakel", "leck"])
    m.add_argument("--muster", default="*", help="Dateimuster, z. B. 'C_*'")
    m.add_argument("--json", type=Path, help="Ergebnis zusätzlich als JSON speichern")
    a = ap.parse_args()
    if a.cmd == "erzeugen":
        erzeugen(a.ordner, a.soundfont)
    else:
        res = messen(a.ordner, a.verfahren, a.spuren, a.muster)
        if a.json:
            a.json.write_text(json.dumps(res, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
