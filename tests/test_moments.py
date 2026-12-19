# SPDX-License-Identifier: GPL-3.0-or-later
"""Two-pass whole-moment picker and audio peaks, with no provider/network access."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest
import wave
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from model_based_processing import audio_peaks, moments, scoring


def records(count=10, length=2.0, gap=1.0, text="We push forward."):
    step = length + gap
    return [{"id": i, "start": i * step, "end": i * step + length, "text": f"{text} {i}"}
            for i in range(count)]


def reply(payload):
    return json.dumps(payload)


class FakeBackend:
    """Raw-completion backend; `answer(prompt)` decides each reply."""

    name = "api"
    model = "fixture-model"
    supports_moments = True

    def __init__(self, answer):
        self.answer = answer
        self.prompts = []

    def complete(self, prompt, accept=None):
        self.prompts.append(prompt)
        return self.answer(prompt)


def prompt_ids(prompt):
    return re.findall(r"^ID:(\S+) \[", prompt, re.MULTILINE)


def is_rerank(prompt):
    return "Candidates (key" in prompt


class Quiet(unittest.TestCase):
    def setUp(self):
        context = redirect_stdout(io.StringIO())
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)


class SingleBatch(Quiet):
    def test_moment_lines_share_score_and_other_lines_get_baseline(self):
        segments = records(10)
        backend = FakeBackend(lambda p: reply({"moments": [
            {"start_id": "2", "end_id": "5", "score": 9, "title": "Comeback", "reason": "Setup and payoff"},
            {"start_id": 8, "end_id": 8, "score": 6, "title": "Quip", "reason": "Funny line"}]}))
        result = scoring.pick_moments(backend, segments, "big plays")
        self.assertEqual(len(backend.prompts), 1)  # one batch needs no ranking pass
        by_id = {r["segment_id"]: r for r in result}
        self.assertEqual([by_id[i]["score"] for i in range(10)], [1, 1, 9, 9, 9, 9, 1, 1, 6, 1])
        self.assertEqual(by_id[3]["reason"], "Comeback: Setup and payoff")
        self.assertEqual(by_id[0]["reason"], moments.BASELINE_REASON)
        self.assertEqual(result.validation["status"], "complete")
        self.assertEqual(result.validation["rerank"], "not_needed")
        self.assertEqual([(m["segment_ids"], m["score"]) for m in result.moments],
                         [([2, 3, 4, 5], 9.0), ([8], 6.0)])
        self.assertEqual(result.moments[0]["start"], segments[2]["start"])
        self.assertEqual(result.moments[0]["end"], segments[5]["end"])

    def test_prompt_asks_for_moments_with_the_user_criteria(self):
        backend = FakeBackend(lambda p: reply({"moments": []}))
        result = scoring.pick_moments(backend, records(3), "clutch rounds")
        prompt = backend.prompts[0]
        self.assertIn("clutch rounds", prompt)
        self.assertIn('"moments"', prompt)
        self.assertEqual(prompt_ids(prompt), ["0", "1", "2"])
        # Nothing qualified: every line was seen and scored at the baseline.
        self.assertEqual({r["score"] for r in result}, {1.0})
        self.assertEqual(result.moments, [])

    def test_legacy_per_line_reply_keeps_per_line_results(self):
        segments = records(4)
        legacy = {"segments": [{"segment_id": 0, "score": 8, "reason": "winner"},
                               {"segment_id": 2, "score": 7.5}]}
        result = scoring.pick_moments(FakeBackend(lambda p: reply(legacy)), segments, "plays")
        self.assertEqual([(r["segment_id"], r["score"], r["reason"]) for r in result],
                         [(0, 8.0, "winner"), (2, 7.5, "No reason provided")])
        # Lines the model did not score stay missing, exactly as before.
        self.assertEqual(result.validation["status"], "partial")
        self.assertEqual(result.validation["missing_segment_ids"], [1, 3])

    def test_unparseable_reply_gets_one_strict_retry(self):
        answers = iter(["not json", reply({"moments": [{"start_id": 0, "end_id": 1, "score": 7}]})])
        backend = FakeBackend(lambda p: next(answers))
        result = scoring.pick_moments(backend, records(3), "plays")
        self.assertEqual(len(backend.prompts), 2)
        self.assertTrue(backend.prompts[1].endswith(scoring.STRICT_JSON_SUFFIX))
        self.assertEqual([r["score"] for r in sorted(result, key=lambda r: r["segment_id"])], [7, 7, 1])

    def test_invalid_moments_are_rejected_without_guessing(self):
        segments = records(40, length=2.0, gap=1.0)
        bad = [
            None, {"start_id": 1}, {"start_id": 99, "end_id": 2, "score": 8},
            {"start_id": 5, "end_id": 3, "score": 8}, {"start_id": 1, "end_id": 2, "score": "9"},
            {"start_id": 1, "end_id": 2, "score": 11}, {"start_id": 0, "end_id": 39, "score": 8},
            {"start_id": True, "end_id": 2, "score": 8},
        ]
        good = {"start_id": 6, "end_id": 7, "score": 8}
        result = scoring.pick_moments(FakeBackend(lambda p: reply({"moments": bad + [good]})),
                                      segments, "plays")
        self.assertEqual(result.validation["rejection_counts"], {
            "moment_malformed_record": 1, "moment_missing_id": 1, "moment_unknown_id": 1,
            "moment_reversed": 1, "moment_invalid_score": 2, "moment_too_long": 1,
            "moment_malformed_id": 1})
        self.assertEqual(result.validation["rejected_records"], 8)
        self.assertEqual([m["segment_ids"] for m in result.moments], [[6, 7]])

    def test_only_invalid_moments_fail_as_parse_error(self):
        backend = FakeBackend(lambda p: reply({"moments": [{"start_id": 99, "end_id": 99, "score": 8}]}))
        with self.assertRaises(scoring.ScoringError) as failure:
            scoring.pick_moments(backend, records(3), "plays")
        self.assertEqual(failure.exception.category, "parse")

    def test_overlapping_moments_give_each_line_to_the_higher_score(self):
        backend = FakeBackend(lambda p: reply({"moments": [
            {"start_id": 1, "end_id": 4, "score": 6}, {"start_id": 3, "end_id": 6, "score": 9}]}))
        result = scoring.pick_moments(backend, records(8), "plays")
        self.assertEqual([(m["segment_ids"], m["score"]) for m in result.moments],
                         [([1, 2], 6.0), ([3, 4, 5, 6], 9.0)])
        self.assertEqual({r["segment_id"]: r["score"] for r in result}[4], 9.0)


class MultiBatch(Quiet):
    """Pass 2 puts candidates from separate batches on one scale."""

    def first_pass(self, prompt):
        ids = [int(i) for i in prompt_ids(prompt)]
        # Each batch's model calls its own best moment a 9: not comparable.
        return reply({"moments": [
            {"start_id": ids[0], "end_id": ids[1], "score": 9, "title": f"Batch start {ids[0]}"},
            {"start_id": ids[-2], "end_id": ids[-1], "score": 7, "title": f"Batch end {ids[0]}"}]})

    def test_rerank_sets_shared_scores_and_merges_neighbours(self):
        segments = records(60)
        captured = {}

        def answer(prompt):
            if not is_rerank(prompt):
                return self.first_pass(prompt)
            captured["prompt"] = prompt
            keys = re.findall(r"^(C\d+) \[", prompt, re.MULTILINE)
            captured["keys"] = keys
            # C1 = lines 0-1, C2 = 18-19 (end of batch 1), C3 = 20-21 (start of batch 2).
            return reply({"moments": [
                {"candidates": [keys[0]], "score": 4, "title": "Opening", "reason": "Weak"},
                {"candidates": [keys[1], keys[2]], "score": 9, "title": "One fight", "reason": "Merged"},
                {"candidates": [keys[3]], "score": 6},
            ] + [{"candidates": [k], "score": 5} for k in keys[4:]]})

        backend = FakeBackend(answer)
        result = scoring.pick_moments(backend, segments, "plays", max_segments=20)
        self.assertEqual(result.validation["batch_count"], 3)
        self.assertEqual(sum(is_rerank(p) for p in backend.prompts), 1)
        self.assertEqual(result.validation["rerank"], "complete")
        self.assertEqual(result.validation["merged_moments"], 1)
        self.assertIn("first look 9/10", captured["prompt"])
        merged = [m for m in result.moments if m["title"] == "One fight"][0]
        # A moment cut in two by the batch boundary comes back whole.
        self.assertEqual(merged["segment_ids"], [18, 19, 20, 21])
        scores = {r["segment_id"]: r["score"] for r in result}
        self.assertEqual(scores[0], 4.0)    # first-pass 9, ranked down
        self.assertEqual(scores[20], 9.0)
        self.assertEqual(scores[10], 1.0)

    def test_non_adjacent_or_unknown_merges_are_rejected_and_capped(self):
        segments = records(40)

        def answer(prompt):
            if not is_rerank(prompt):
                return self.first_pass(prompt)
            keys = re.findall(r"^(C\d+) \[", prompt, re.MULTILINE)
            return reply({"moments": [
                {"candidates": [keys[0], keys[2]], "score": 10},   # skips a neighbour
                {"candidates": ["C99"], "score": 10},              # unknown
                {"candidates": [keys[1]], "score": 3},
                {"candidates": [keys[1]], "score": 8},             # reused key
            ]})

        result = scoring.pick_moments(FakeBackend(answer), segments, "plays", max_segments=20)
        self.assertEqual(result.validation["rerank"], "partial")
        self.assertEqual(result.validation["rerank_rejected"], 3)
        # Omitted candidates keep their first-look score but cannot outrank C2's 3.
        self.assertTrue(all(m["score"] <= 3.0 for m in result.moments))

    def test_failed_rerank_keeps_first_pass_scores(self):
        segments = records(40)
        backend = FakeBackend(lambda p: "no idea" if is_rerank(p) else self.first_pass(p))
        result = scoring.pick_moments(backend, segments, "plays", max_segments=20)
        self.assertEqual(result.validation["rerank"], "failed")
        self.assertEqual(sum(is_rerank(p) for p in backend.prompts), 2)  # strict retry too
        self.assertEqual({r["segment_id"]: r["score"] for r in result}[0], 9.0)

    def test_provider_error_in_rerank_does_not_lose_first_pass(self):
        segments = records(40)

        def answer(prompt):
            if is_rerank(prompt):
                raise scoring.ScoringError("Rate limited", category="rate_limit")
            return self.first_pass(prompt)

        result = scoring.pick_moments(FakeBackend(answer), segments, "plays", max_segments=20)
        self.assertEqual(result.validation["rerank"], "failed")
        self.assertEqual(result.validation["status"], "complete")


class AudioPeaks(Quiet):
    def test_detects_a_spike_above_its_baseline(self):
        level = np.full(800, -30.0)          # 200 s of steady talk
        level[400:408] = -8.0                 # 2 s shout at 100 s
        level[600:601] = -27.0                # small bump, not a reaction
        peaks = audio_peaks.detect_peaks(level, frame_seconds=0.25)
        self.assertEqual(len(peaks), 1)
        self.assertAlmostEqual(peaks[0]["time"], 101.0, delta=1.5)
        self.assertGreater(peaks[0]["strength"], 0.9)

    def test_silence_and_flat_audio_have_no_peaks(self):
        self.assertEqual(audio_peaks.detect_peaks(np.full(400, -90.0)), [])
        self.assertEqual(audio_peaks.detect_peaks(np.full(400, -20.0)), [])
        self.assertEqual(audio_peaks.detect_peaks([]), [])

    def test_quiet_start_or_end_is_not_a_peak(self):
        # A fade-in or a silent last frame must not drag the baseline down
        # and turn ordinary audio near the ends into a full-strength peak.
        steady = np.full(800, -25.0)
        quiet_start = np.concatenate([np.full(2, -60.0), steady])
        quiet_end = np.concatenate([steady, np.full(2, -200.0)])
        self.assertEqual(audio_peaks.detect_peaks(quiet_start), [])
        self.assertEqual(audio_peaks.detect_peaks(quiet_end), [])

    def test_spike_near_either_end_keeps_its_real_size(self):
        level = np.full(800, -30.0)
        level[0:2] = -60.0                    # fade-in
        level[8:16] = -12.0                   # shout at 2-4 s, 18 dB up
        level[780:788] = -12.0                # shout 3-5 s before the end
        level[798:800] = -200.0               # digital silence at the end
        peaks = audio_peaks.detect_peaks(level, frame_seconds=0.25)
        self.assertEqual(len(peaks), 2)
        self.assertAlmostEqual(peaks[0]["time"], 3.0, delta=1.5)
        self.assertAlmostEqual(peaks[1]["time"], 196.0, delta=1.5)
        for peak in peaks:
            self.assertAlmostEqual(peak["excess_db"], 18.0, delta=2.0)

    def test_transcript_lines_near_peaks_are_marked(self):
        segments = records(5)
        strengths = moments.segment_peak_strengths(segments, [{"time": 7.5, "strength": 0.8}])
        self.assertEqual(strengths, {"2": 0.8})
        transcript = "\n".join(f"ID:{s['id']} [{s['start']:.2f}s-{s['end']:.2f}s] {s['text']}" for s in segments)
        marked, any_marked = moments.annotate_transcript(transcript, strengths)
        self.assertTrue(any_marked)
        self.assertIn("ID:2 [6.00s-8.00s] We push forward. 2 [LOUD 0.8]", marked)
        self.assertEqual(marked.count("[LOUD"), 1)

    def test_single_batch_marks_prompt_and_boosts_moment(self):
        segments = records(10)
        backend = FakeBackend(lambda p: reply({"moments": [{"start_id": 2, "end_id": 3, "score": 7}]}))
        result = scoring.pick_moments(backend, segments, "plays", peaks=[{"time": 7.0, "strength": 0.5}])
        self.assertIn("[LOUD 0.5]", backend.prompts[0])
        self.assertIn("Lines marked [LOUD", backend.prompts[0])
        self.assertEqual(result.moments[0]["score"], 7.5)
        self.assertEqual(result.moments[0]["audio_peak"], 0.5)
        self.assertIn("audio peak", {r["segment_id"]: r for r in result}[2]["reason"])

    def test_uncovered_strong_peak_seeds_a_ranked_candidate(self):
        segments = records(60)
        seen = {}

        def answer(prompt):
            if not is_rerank(prompt):
                ids = [int(i) for i in prompt_ids(prompt)]
                return reply({"moments": [{"start_id": ids[1], "end_id": ids[2], "score": 8}]})
            seen["prompt"] = prompt
            keys = re.findall(r"^(C\d+) \[", prompt, re.MULTILINE)
            loud = [k for k in keys if re.search(rf"^{k} .*Loud moment", prompt, re.MULTILINE)][0]
            return reply({"moments": [{"candidates": [loud], "score": 9, "title": "Huge reaction"}] +
                         [{"candidates": [k], "score": 5} for k in keys if k != loud]})

        peak_time = segments[45]["start"] + 1.0
        result = scoring.pick_moments(FakeBackend(answer), segments, "plays", max_segments=20,
                                      peaks=[{"time": peak_time, "strength": 0.9}])
        self.assertEqual(result.validation["audio"]["seeded"], 1)
        self.assertIn("audio peak 0.9", seen["prompt"])
        top = max(result.moments, key=lambda m: m["score"])
        self.assertEqual(top["title"], "Huge reaction")
        self.assertIn(45, top["segment_ids"])
        self.assertEqual(top["score"], 9.9)  # 9 from ranking + 0.9 audio boost

    def write_wav(self, path, seconds=60, loud_at=30.0):
        rate = 8000
        t = np.arange(int(seconds * rate)) / rate
        rng = np.random.default_rng(1)
        signal = 0.02 * np.sin(2 * np.pi * 220 * t) + 0.005 * rng.standard_normal(t.size)
        burst = (t >= loud_at) & (t < loud_at + 1.5)
        signal[burst] = 0.6 * np.sin(2 * np.pi * 440 * t[burst])
        with wave.open(str(path), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(rate)
            out.writeframes((signal * 32767).astype("<i2").tobytes())

    @unittest.skipUnless(shutil.which(os.getenv("FFMPEG_PATH", "ffmpeg")), "ffmpeg is required")
    def test_real_decode_finds_the_burst_and_caches_it(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory, "clip.wav")
            self.write_wav(source)
            peaks = audio_peaks.load_or_detect(str(source), directory)
            self.assertEqual(len(peaks), 1)
            self.assertAlmostEqual(peaks[0]["time"], 30.5, delta=1.5)
            self.assertTrue(Path(directory, audio_peaks.PEAKS_FILENAME).exists())
            with patch.object(audio_peaks, "decode_loudness", side_effect=AssertionError("re-decoded")):
                self.assertEqual(audio_peaks.load_or_detect(str(source), directory), peaks)

    def test_decode_failure_is_reported_and_scoring_continues(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory, "missing.mp4")
            self.assertEqual(scoring.detect_audio_peaks(str(missing), directory), [])
            self.assertEqual(scoring.detect_audio_peaks(None, directory), [])


class EntryPoint(Quiet):
    def run_entry(self, env, source=True):
        backend = FakeBackend(lambda p: reply({"moments": [{"start_id": 2, "end_id": 4, "score": 8,
                                                            "title": "Big play"}]}))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "transcription.json")
            path.write_text(json.dumps({"segments": records(12)}))
            fake_peaks = [{"time": 9.0, "strength": 0.6}]
            with patch.dict(os.environ, env), \
                 patch.object(scoring, "load_config_file", return_value={}), \
                 patch.object(scoring, "get_backend", return_value=backend), \
                 patch.object(scoring, "detect_audio_peaks", return_value=fake_peaks) as detect:
                ok = scoring.run_scoring(str(path), directory, "plays",
                                         str(path) if source else None)
            payload = json.loads(Path(directory, "sorted_segments.json").read_text())
        self.assertTrue(ok)
        return payload, detect

    def test_payload_carries_moments_and_audio_setting_in_identity(self):
        payload, detect = self.run_entry({"HI_LITE_AUDIO_PEAKS": "1"})
        detect.assert_called_once()
        self.assertEqual(payload["cache"]["identity"]["prompt_version"], "3-moments")
        self.assertIs(payload["cache"]["identity"]["audio_peaks"], True)
        self.assertEqual(len(payload["moments"]), 1)
        self.assertEqual(payload["moments"][0]["segment_ids"], [2, 3, 4])
        self.assertEqual(payload["moments"][0]["score"], 8.6)
        self.assertEqual(payload["validation"]["picker"], "moments")
        lines = {h["segment_id"]: h["score"] for h in payload["highlights"]}
        self.assertEqual(lines[3], 8.6)

    def test_audio_toggle_off_skips_detection_and_changes_identity(self):
        payload, detect = self.run_entry({"HI_LITE_AUDIO_PEAKS": "0"})
        detect.assert_not_called()
        self.assertIs(payload["cache"]["identity"]["audio_peaks"], False)
        self.assertEqual(payload["moments"][0]["score"], 8.0)

    def test_setting_resolution(self):
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(scoring, "load_config_file", return_value={}):
            self.assertTrue(scoring.audio_peaks_enabled())
            self.assertTrue(scoring.get_llm_settings()["audio_peaks"])
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(scoring, "load_config_file", return_value={"audio_peaks": False}):
            self.assertFalse(scoring.audio_peaks_enabled())
            # Pinned request settings win over the current file.
            self.assertTrue(scoring.audio_peaks_enabled({"audio_peaks": True}))
        with patch.dict(os.environ, {"HI_LITE_AUDIO_PEAKS": "off"}), \
             patch.object(scoring, "load_config_file", return_value={"audio_peaks": True}):
            self.assertFalse(scoring.audio_peaks_enabled())


if __name__ == "__main__":
    unittest.main()
