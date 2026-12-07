"""Tests der Pipeline:  python -m unittest discover -s tests"""
from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np

from playalong.score import build_timeline, load_musicxml

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "player" / "public" / "demo" / "uebungsstueck.musicxml"


def synth(tl, path: Path, speed: float, lead: float, sr: int = 22050) -> None:
    """Einfache Klangsynthese der Partitur (Sinus + Obertöne) als WAV-Datei."""
    import soundfile as sf

    dur = lead + tl.duration / speed + 1.0
    y = np.zeros(int(dur * sr))
    for n in tl.notes:
        t0 = lead + tl.seconds(n.start) / speed
        t1 = lead + tl.seconds(n.start + n.dur) / speed
        a, b = int(t0 * sr), min(len(y), int(t1 * sr))
        t = np.arange(b - a) / sr
        f = 440 * 2 ** ((n.midi - 69) / 12)
        env = np.exp(-t * 2.5) * np.minimum(1, t * 200)
        y[a:b] += 0.08 * n.vel * env * (np.sin(2 * np.pi * f * t) + 0.4 * np.sin(4 * np.pi * f * t))
    sf.write(path, y / max(1e-9, np.abs(y).max()) * 0.8, sr)


class _KiAttrappe:
    """Tut so, als sei die lokale KI eingerichtet; ein Aufruf löst KiGerufen aus."""

    class KiGerufen(Exception):
        pass

    def __enter__(self):
        import playalong.ki as ki

        self.ki, self.orig = ki, (ki.status, ki.separate_and_transcribe)
        ki.status = lambda: {"installed": True}

        def sep(*_a, **_k):
            raise self.KiGerufen()

        ki.separate_and_transcribe = sep
        return self

    def __exit__(self, *exc):
        self.ki.status, self.ki.separate_and_transcribe = self.orig
        return False


class TimelineTest(unittest.TestCase):
    def test_demo_wie_im_player(self):
        tl = build_timeline(load_musicxml(DEMO))
        # Wiederholung Takt 1–4, dann 5–23: 27 gespielte Takte, 98 Viertel (wie player/src/musicxml/timeline.ts)
        self.assertEqual([m.label for m in tl.measures[:9]], ["1", "2", "3", "4", "1", "2", "3", "4", "5"])
        self.assertEqual(len(tl.measures), 27)
        self.assertAlmostEqual(tl.length, 98.0)
        self.assertEqual([round(q) for _, q in tl.tempos], [104, 104, 66, 104])


class PackageTest(unittest.TestCase):
    def test_paket_ohne_aufnahme(self):
        from playalong.package import build_package

        with tempfile.TemporaryDirectory() as d:
            p = build_package(DEMO, None, d, progress=lambda *_: None)
            with zipfile.ZipFile(p) as z:
                self.assertEqual(sorted(z.namelist()), ["manifest.json", "score.musicxml"])
                m = json.loads(z.read("manifest.json"))
                self.assertEqual(m["format"], "playalong")
                self.assertEqual(m["title"], "Übungsstück in B")


class AlignTest(unittest.TestCase):
    def test_abgleich_langsamer_mit_vorlauf(self):
        from playalong.align import align

        tl = build_timeline(load_musicxml(DEMO))
        speed, lead = 0.9, 0.7
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "demo.wav"
            synth(tl, wav, speed, lead)
            res = align(tl, str(wav), progress=lambda *_: None)
        truth = np.array([lead + tl.seconds(m.start) / speed for m in tl.measures])
        err = np.abs(np.array(res.measure_times) - truth)
        self.assertLess(np.median(err), 0.06, err)
        self.assertLess(np.percentile(err, 90), 0.15, err)


class DraftTest(unittest.TestCase):
    def test_rohentwurf_etuede(self):
        """Melodie-Erkennung an einer synthetischen Solo-Etüde (klingend B-Dur)."""
        import playalong.transcribe as tr

        etude = ROOT / "player" / "public" / "demo" / "etuede.musicxml"
        tl = build_timeline(load_musicxml(etude))
        lead = 0.5
        captured = {}
        orig = tr._to_musicxml

        def spy(cells, *a, **k):
            captured["cells"] = cells
            return orig(cells, *a, **k)

        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "etuede.wav"
            synth(tl, wav, 1.0, lead)
            tr._to_musicxml = spy
            try:
                draft = tr.transcribe(str(wav), "Test", verfahren="schnell", progress=lambda *_: None)
            finally:
                tr._to_musicxml = orig
            # „automatisch“: gehaltene Melodie -> lokale KI, ohne KI -> schnell/gehalten
            with _KiAttrappe() as k, self.assertRaises(k.KiGerufen):
                tr.transcribe(str(wav), "Test", progress=lambda *_: None)
        self.assertEqual(draft.key_fifths_concert, -2)  # B-Dur
        self.assertAlmostEqual(draft.tempo, 92, delta=6)
        # Anteil richtig erkannter 16tel (klingende Tonhöhe)
        mt = draft.measure_times + [draft.end_time]
        grid = [a + (b - a) * k / 16 for a, b in zip(mt[:-1], mt[1:]) for k in range(16)]
        ok = tot = 0
        for c, g in zip(captured["cells"], grid):
            s = g + 0.02 - lead
            truth = next((n.midi for n in tl.notes if tl.seconds(n.start) <= s < tl.seconds(n.start + n.dur)), None)
            if truth is None:
                continue
            tot += 1
            ok += c == truth
        self.assertGreater(ok / tot, 0.7, f"{ok}/{tot}")
        self.assertEqual(draft.mode, "gehalten")

    def test_rohentwurf_bass_und_gezupfte_melodie(self):
        """Wie ein Klingelton: lauter Bass-Liegeton + Akkord, darüber leise, gezupfte Melodie."""
        import soundfile as sf

        import playalong.transcribe as tr

        tl = build_timeline(load_musicxml(ROOT / "player" / "public" / "demo" / "etuede.musicxml"))
        sr, lead = 22050, 0.5
        y = np.zeros(int((lead + tl.duration + 1) * sr))
        t_all = np.arange(len(y)) / sr
        y += np.sin(2 * np.pi * 98 * t_all) + 0.5 * np.sin(2 * np.pi * 196 * t_all)  # Bass G2
        for f in (196, 246.94, 293.66):
            y += 0.25 * np.sin(2 * np.pi * f * t_all)  # Akkord G-Dur
        for n in tl.notes:  # Melodie eine Oktave höher, gezupft
            a = int((lead + tl.seconds(n.start)) * sr)
            m = min(len(y) - a, int(0.6 * sr))
            t = np.arange(m) / sr
            f = 440 * 2 ** ((n.midi + 12 - 69) / 12)
            y[a:a + m] += 0.35 * np.exp(-t * 7) * np.minimum(1, t * 800) * (np.sin(2 * np.pi * f * t) + 0.5 * np.sin(4 * np.pi * f * t))
        captured = {}
        orig = tr._to_musicxml

        def spy(cells, *a, **k):
            captured["cells"] = cells
            return orig(cells, *a, **k)

        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "klingelton.wav"
            sf.write(wav, y / np.abs(y).max() * 0.8, sr)
            tr._to_musicxml = spy
            try:
                with _KiAttrappe():  # „automatisch“: gezupfte Melodie -> schnelles Verfahren, KI nicht gerufen
                    draft = tr.transcribe(str(wav), "Test", progress=lambda *_: None)
            finally:
                tr._to_musicxml = orig
        self.assertEqual(draft.mode, "gezupft")
        mt = draft.measure_times + [draft.end_time]
        grid = [a + (b - a) * k / 16 for a, b in zip(mt[:-1], mt[1:]) for k in range(16)]
        ok = tot = 0
        for c, g in zip(captured["cells"], grid):
            s = g + 0.03 - lead
            truth = next((n.midi + 12 for n in tl.notes if tl.seconds(n.start) <= s < min(tl.seconds(n.start + n.dur), tl.seconds(n.start) + 0.6)), None)
            if truth is None:
                continue
            tot += 1
            ok += c is not None and (c - truth) % 12 == 0  # Tonhöhe richtig, Oktave egal
        self.assertGreater(ok / tot, 0.7, f"{ok}/{tot}")  # alte Erkennung: ca. 10 %


class KiTest(unittest.TestCase):
    """Teile des KI-Verfahrens, die ohne installierte KI prüfbar sind."""

    def test_noten_zu_melodielinie(self):
        from playalong.transcribe import MIDI_HI, MIDI_LO, _cells_from_events

        grid = np.arange(0, 4.01, 0.25)  # 16 Sechzehntel à 0,25 s
        events = [
            [0.0, 0.5, 67, 0.8], [0.01, 0.5, 60, 0.9],  # gleichzeitig: höherer Ton zählt
            [0.5, 1.0, 110, 0.7],  # zu hoch -> in den Klarinettenumfang geholt
            [1.0, 1.02, 70, 0.9],  # zu kurz -> verworfen
            [1.5, 3.0, 74, 0.6], [2.0, 2.5, 76, 0.6],  # einstimmig: 74 endet bei 76
        ]
        cells, starts, _ = _cells_from_events(events, grid)
        self.assertEqual(cells[0:2], [67, 67])
        self.assertTrue(MIDI_LO <= cells[2] <= MIDI_HI and cells[2] % 12 == 110 % 12)
        self.assertIsNone(cells[4])
        self.assertEqual(cells[6:8], [74, 74])
        self.assertEqual(cells[8], 76)
        self.assertEqual([i for i, s in enumerate(starts) if s], [0, 2, 6, 8])
        # Oktave über einem lauteren tieferen Ton gilt als Oberton und wird verworfen
        cells, _, _ = _cells_from_events([[0.0, 0.5, 72, 0.8], [0.01, 0.5, 60, 0.9]], grid)
        self.assertEqual(cells[0:2], [60, 60])

    def test_melodie_halten(self):
        from playalong.transcribe import _cells_from_events

        grid = np.arange(0, 4.01, 0.25)
        # leiserer Begleitanschlag unter einem weiterklingenden Melodieton: Melodie bleibt
        cells, starts, _ = _cells_from_events([[0.0, 2.0, 72, 0.8], [0.5, 1.0, 64, 0.4]], grid)
        self.assertEqual(cells[0:8], [72] * 8)
        self.assertEqual([i for i, s in enumerate(starts) if s], [0])
        # echter Schritt abwärts (voriger Ton ist zu Ende): neuer Ton zählt
        cells, _, _ = _cells_from_events([[0.0, 1.0, 72, 0.8], [1.0, 2.0, 67, 0.8]], grid)
        self.assertEqual(cells[4:8], [67] * 4)

    def test_spurwahl(self):
        from playalong.ki import choose_stem

        def ev(pitches):
            return [[k * 0.2, k * 0.2 + 0.15, p, 0.6] for k, p in enumerate(pitches)]

        res = {"stems": {
            "guitar": {"energy": 0.48, "events": ev([55, 59, 62, 67] * 5)},  # Begleitmuster, tiefer
            "other": {"energy": 0.24, "events": ev([71, 69, 67, 69, 79, 81] * 4)},  # Melodie, höher
            "vocals": {"energy": 0.0, "events": []},
        }}
        self.assertEqual(choose_stem(res), "other")
        self.assertEqual(choose_stem(res, "guitar"), "guitar")
        res["stems"]["vocals"] = {"energy": 0.3, "events": ev([60, 62, 64] * 4)}
        self.assertEqual(choose_stem(res), "vocals")  # Gesang hat Vorrang


if __name__ == "__main__":
    unittest.main()


class NotationTest(unittest.TestCase):
    """Lesbarkeit des Rohentwurf-Exports (ohne Audio)."""

    @staticmethod
    def export(cells, starts=None, fifths=-2, minor=False, beats=4):
        import xml.etree.ElementTree as ET

        import playalong.transcribe as tr

        per_bar = beats * 4
        n_bars = len(cells) // per_bar
        xml, n = tr._to_musicxml(cells, n_bars, per_bar, beats, 100, fifths, "T", "", starts, minor=minor)
        return ET.fromstring(xml.split("\n", 2)[2]), n

    @staticmethod
    def notes(root, bar=None):
        ms = root.iter("measure") if bar is None else [list(root.iter("measure"))[bar]]
        return [n for m in ms for n in m.iter("note")]

    def test_takte_gehen_auf(self):
        rng = np.random.default_rng(1)
        cells = [None if v < 3 else int(60 + v) for v in rng.integers(0, 15, 16 * 12)]
        for k in range(0, len(cells), 3):  # längere Töne
            cells[k + 1:k + 3] = [cells[k]] * len(cells[k + 1:k + 3])
        root, _ = self.export(cells)
        for m in root.iter("measure"):
            self.assertEqual(sum(int(n.findtext("duration")) for n in m.iter("note")), 16, m.get("number"))

    def test_synkope_wird_am_schlag_geteilt(self):
        c, e = 58, 62  # klingend B, D
        cells = [c] + [e] * 4 + [c] * 11
        root, _ = self.export(cells)
        d = [(n.findtext("type"), n.find("dot") is not None) for n in self.notes(root)]
        # 16tel, punktierte 8tel ~ 16tel (Bogen über Schlag 2), dann ab Schlag 2 weiter
        self.assertEqual(d[:3], [("16th", False), ("eighth", True), ("16th", False)])
        ties = [n.find("tie") is not None for n in self.notes(root)]
        self.assertTrue(ties[1] and ties[2])

    def test_balken_je_schlag(self):
        cells = [60, 62, 64, 65] + [67, 67, 69, 69] + [70] * 8
        root, _ = self.export(cells)
        ns = self.notes(root)
        b1 = [[(b.get("number"), b.text) for b in n.findall("beam")] for n in ns[:4]]
        self.assertEqual(b1[0], [("1", "begin"), ("2", "begin")])
        self.assertEqual(b1[3], [("1", "end"), ("2", "end")])
        self.assertEqual([b.text for b in ns[4].findall("beam")], ["begin"])  # zwei 8tel
        self.assertEqual(ns[-1].findall("beam"), [])  # Halbe

    def test_vorzeichen_passend_zur_tonart(self):
        # klingend g-Moll (2 b) -> notiert a-Moll: Leitton Gis statt As
        root, _ = self.export([66] * 16, fifths=-2, minor=True)
        p = self.notes(root)[0].find("pitch")
        self.assertEqual((p.findtext("step"), p.findtext("alter")), ("G", "1"))
        self.assertEqual(root.findtext(".//key/mode"), "minor")
        # klingend B-Dur -> notiert C-Dur: kleine Septime als B statt Ais
        root, _ = self.export([68] * 16, fifths=-2)
        p = self.notes(root)[0].find("pitch")
        self.assertEqual((p.findtext("step"), p.findtext("alter"), p.findtext("octave")), ("B", "-1", "4"))
        # Kreuz-Tonart: klingend E-Dur (4 #) -> notiert Fis-Dur, Leitton Eis
        root, _ = self.export([63] * 16, fifths=4)
        p = self.notes(root)[0].find("pitch")
        self.assertEqual((p.findtext("step"), p.findtext("alter"), p.findtext("octave")), ("E", "1", "4"))

    def test_splitter_werden_entfernt(self):
        cells = [60] * 3 + [None] + [60] * 4 + [60, 61, 60, 60] + [None] * 4
        root, n = self.export(cells)
        self.assertEqual(n, 1)  # Lücke und Ausreißer verschwinden, ein einziger Ton
        cells = [None] * 6 + [72] + [None] * 9
        root, n = self.export(cells)
        self.assertEqual(n, 0)
        self.assertIsNotNone(self.notes(root)[0].find("rest"))

    def test_bogen_ueber_taktstrich(self):
        cells = [None] * 12 + [60] * 8 + [None] * 12
        root, n = self.export(cells)
        self.assertEqual(n, 1)
        last = self.notes(root, 0)[-1]
        first = self.notes(root, 1)[0]
        self.assertEqual(last.find("tie").get("type"), "start")
        self.assertEqual(first.find("tie").get("type"), "stop")
