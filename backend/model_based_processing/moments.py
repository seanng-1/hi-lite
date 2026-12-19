# SPDX-License-Identifier: GPL-3.0-or-later
"""
Whole-moment planning for Auto-Generate (pure logic, no provider access).

Pass 1 asks the model to propose moments inside each transcript batch: one
continuous stretch from a start line to an end line, with a 1-10 score. Pass 2
shows every candidate from the whole recording to the model at once so it can
put them on one shared scale and merge neighbours that belong together. The
results are projected back onto transcript lines so the existing per-line
cache, reel builder and candidate planner keep working unchanged.

Everything here works on plain dicts and raises ValueError for unusable input;
scoring.py turns that into ScoringError and owns the provider calls.
"""
import hashlib
import json
import math
import re

# A moment is a clip, not a chapter. Merged moments may run a little longer.
MAX_MOMENT_SECONDS = 90.0
MAX_MERGED_SECONDS = 120.0
# Neighbouring candidates further apart than this are separate moments.
MERGE_GAP_SECONDS = 15.0
# How many candidates one ranking request may carry.
MAX_RERANK_CANDIDATES = 40
EXCERPT_CHARS = 240
TITLE_CHARS = 120
REASON_CHARS = 300
# Lines with no moment were seen by the model and not picked.
BASELINE_SCORE = 1.0
BASELINE_REASON = "Not part of a highlight moment."
# Added on top of the model's score, scaled by peak strength (0-1).
AUDIO_BOOST = 1.0
LOUD_MARK_THRESHOLD = 0.3


def canonical_id(value):
    """Same identity rule as scoring.canonical_segment_id (kept local to avoid a cycle)."""
    if type(value) is int and value >= 0:
        try:
            return str(value)
        except ValueError:
            return None
    if isinstance(value, str) and value and value == value.strip():
        return value
    return None


def _clean_text(value, limit, default=""):
    if not isinstance(value, str):
        return default
    value = " ".join(value.split())
    return value[:limit - 3] + "..." if len(value) > limit else value


def _is_score(value):
    if type(value) not in (int, float):
        return False
    if type(value) is float and not math.isfinite(value):
        return False
    return 1 <= value <= 10


def format_time(seconds):
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

AUDIO_NOTE = (
    "Lines marked [LOUD x.x] line up with a sudden jump in audio loudness "
    "(shouting, cheering, laughter, explosions, a big reaction); x.x is its "
    "strength from 0.3 to 1.0. Treat it as a sign of an exciting moment, "
    "especially in gameplay, but still judge the words.\n")


def build_moment_prompt(transcript, instructions, has_audio_marks=False):
    """Pass 1: propose whole moments inside one batch of transcript lines."""
    criteria = (instructions or "").strip()
    if not criteria:
        raise ValueError("Highlight instructions are required.")
    example = ('{"moments": [{"start_id": "12", "end_id": "15", "score": 8, '
               '"title": "Clutch 1v3 win", "reason": "Setup and payoff of the round"}]}')
    audio = AUDIO_NOTE if has_audio_marks else ""
    return f"""Find the highlight moments in this video transcript.

What counts as a highlight:
{criteria}

A moment is one continuous stretch of the video that works as a clip on its own,
usually several consecutive lines: include the setup and the payoff, not just the
single loudest line. Keep each moment between about 5 and {int(MAX_MOMENT_SECONDS)} seconds,
and do not let moments overlap. Score each moment 1-10 for how well it matches
what counts as a highlight. Lines you leave out of every moment count as not
highlights, so only return moments worth clipping.
{audio}
Return a JSON object and nothing else, in this format:
{example}
- start_id: the exact ID of the first line of the moment
- end_id: the exact ID of the last line of the moment (same as start_id for one line)
- score: number 1-10
- title: a few words naming the moment
- reason: one short sentence
Return {{"moments": []}} if nothing qualifies.

Transcript with line IDs:
{transcript}"""


def build_rerank_prompt(candidates, instructions):
    """Pass 2: one shared scale for candidates from the whole recording."""
    criteria = (instructions or "").strip()
    if not criteria:
        raise ValueError("Highlight instructions are required.")
    lines = []
    for candidate in candidates:
        audio = (f", audio peak {candidate['audio_peak']:.1f}"
                 if candidate.get("audio_peak", 0) >= LOUD_MARK_THRESHOLD else "")
        excerpt = _clean_text(candidate.get("text", ""), EXCERPT_CHARS)
        lines.append(
            f"{candidate['key']} [{format_time(candidate['start'])}-{format_time(candidate['end'])}, "
            f"{candidate['end'] - candidate['start']:.0f}s, first look {candidate['score']:g}/10{audio}] "
            f"{candidate['title']}: \"{excerpt}\"")
    listing = "\n".join(lines)
    example = ('{"moments": [{"candidates": ["C3"], "score": 9, "title": "Final round comeback", '
               '"reason": "Best payoff in the video"}, {"candidates": ["C7", "C8"], "score": 6, '
               '"title": "Boss fight", "reason": "One fight split in two"}]}')
    return f"""These candidate highlight moments come from different parts of one video and
were first scored separately, so their first-look scores are not comparable.
Rank them together on one shared 1-10 scale for the whole video.

What counts as a highlight:
{criteria}

Rules:
- Give every candidate a score; the best moment in the video should get the highest score.
- If consecutive candidates are really one moment, merge them by listing their keys
  together in time order. Only merge candidates that are next to each other.
- Use each candidate key at most once.

Candidates (key [start-end, length, first look score] title: "transcript excerpt"):
{listing}

Return a JSON object and nothing else, in this format:
{example}"""


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def extract_payload(result_text):
    """
    Return ("moments", list), ("segments", list) or None. The legacy per-line
    {"segments": [...]} shape is still accepted so a model that ignores the
    new contract degrades to the old behaviour instead of failing.
    """
    if not isinstance(result_text, str) or not result_text:
        return None
    match = re.search(r"\{.*\}", result_text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group())
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("moments"), list):
        return "moments", data["moments"]
    if isinstance(data.get("segments"), list):
        return "segments", data["segments"]
    return None


def _count(counts, examples, index, problem):
    counts[problem] = counts.get(problem, 0) + 1
    if len(examples) < 10:
        examples.append({"record_index": index, "problem": problem})


def validate_moments(records, batch, index_of, segments):
    """
    Validate pass-1 moment records against one batch. index_of maps canonical
    ids to their position in the full ordered `segments` list. Returns
    (candidates, rejection_counts, rejection_examples). Candidates hold
    global start/end indexes, so batch fragments resolve to whole lines.
    """
    allowed = {canonical_id(s.get("id")) for s in batch} - {None}
    candidates, counts, examples = [], {}, []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            _count(counts, examples, index, "moment_malformed_record")
            continue
        if "start_id" not in record or "end_id" not in record:
            _count(counts, examples, index, "moment_missing_id")
            continue
        first, last = canonical_id(record["start_id"]), canonical_id(record["end_id"])
        if first is None or last is None:
            _count(counts, examples, index, "moment_malformed_id")
            continue
        if first not in allowed or last not in allowed:
            _count(counts, examples, index, "moment_unknown_id")
            continue
        if not _is_score(record.get("score")):
            _count(counts, examples, index, "moment_invalid_score")
            continue
        start_index, end_index = index_of[first], index_of[last]
        if start_index > end_index:
            _count(counts, examples, index, "moment_reversed")
            continue
        start, end = segments[start_index]["start"], segments[end_index]["end"]
        if end - start > MAX_MOMENT_SECONDS:
            _count(counts, examples, index, "moment_too_long")
            continue
        text = " ".join(segments[i].get("text", "").strip() for i in range(start_index, end_index + 1))
        candidates.append({
            "start_index": start_index, "end_index": end_index,
            "start": float(start), "end": float(end),
            "score": float(record["score"]),
            "title": _clean_text(record.get("title"), TITLE_CHARS) or _clean_text(text, 60, "Untitled moment"),
            "reason": _clean_text(record.get("reason"), REASON_CHARS, "No reason provided"),
            "text": text.strip(), "source": "llm",
        })
    return candidates, counts, examples


def project_batch(candidates, batch):
    """Per-line records for one pass-1 batch: moment score or the baseline."""
    best = {}
    for candidate in candidates:
        for position in range(candidate["start_index"], candidate["end_index"] + 1):
            best.setdefault(position, candidate)
            if candidate["score"] > best[position]["score"]:
                best[position] = candidate
    return best


def candidate_from_segment(record, index_of, segments):
    """A validated legacy per-line score becomes a one-line candidate."""
    position = index_of[canonical_id(record["segment_id"])]
    segment = segments[position]
    text = segment.get("text", "").strip()
    return {"start_index": position, "end_index": position,
            "start": float(segment["start"]), "end": float(segment["end"]),
            "score": float(record["score"]), "title": _clean_text(text, 60, "Untitled moment"),
            "reason": _clean_text(record.get("reason"), REASON_CHARS, "No reason provided"),
            "text": text, "source": "llm", "kind": "line"}


def extract_rerank(result_text):
    payload = extract_payload(result_text)
    if payload is None or payload[0] != "moments":
        return None
    return payload[1]


def apply_rerank(ranked, records):
    """
    Apply pass-2 records to `ranked` (candidates carrying a unique "key", in
    time order). Returns (moments, stats). A record may merge consecutive
    neighbours; anything malformed is rejected without guessing. Candidates
    the model left out keep their first-look score, capped at the lowest
    shared-scale score so they can never outrank a candidate it did rank.
    """
    order = {c["key"]: i for i, c in enumerate(ranked)}
    used, moments, rejected = set(), [], 0
    for record in records if isinstance(records, list) else []:
        keys = record.get("candidates") if isinstance(record, dict) else None
        if isinstance(keys, str):
            keys = [keys]
        if (not isinstance(keys, list) or not keys or not all(isinstance(k, str) for k in keys)
                or not _is_score(record.get("score"))):
            rejected += 1
            continue
        keys = [k.strip() for k in keys]
        if any(k not in order for k in keys) or len(set(keys)) != len(keys) or used & set(keys):
            rejected += 1
            continue
        positions = sorted(order[k] for k in keys)
        if positions != list(range(positions[0], positions[-1] + 1)):
            rejected += 1
            continue
        group = [ranked[p] for p in positions]
        if any(b["start"] - a["end"] > MERGE_GAP_SECONDS for a, b in zip(group, group[1:])):
            rejected += 1
            continue
        if len(group) > 1 and group[-1]["end"] - group[0]["start"] > MAX_MERGED_SECONDS:
            rejected += 1
            continue
        used.update(keys)
        merged = merge_candidates(group)
        merged.update(score=float(record["score"]), ranked=True,
                      title=_clean_text(record.get("title"), TITLE_CHARS) or merged["title"],
                      reason=_clean_text(record.get("reason"), REASON_CHARS) or merged["reason"])
        moments.append(merged)
    omitted = [c for c in ranked if c["key"] not in used]
    if not moments:
        raise ValueError("The ranking response had no usable moments.")
    floor = min(m["score"] for m in moments)
    for candidate in omitted:
        moments.append({**candidate, "score": min(candidate["score"], floor), "ranked": False})
    return moments, {"rejected": rejected, "omitted": len(omitted), "merged": sum(
        1 for m in moments if m.get("merged_from", 1) > 1)}


def merge_candidates(group):
    first, last = group[0], group[-1]
    return {
        "start_index": min(c["start_index"] for c in group),
        "end_index": max(c["end_index"] for c in group),
        "start": first["start"], "end": last["end"],
        "score": max(c["score"] for c in group),
        "title": first["title"], "reason": first["reason"],
        "text": " ".join(c["text"] for c in group),
        "source": "audio" if all(c["source"] == "audio" for c in group) else "llm",
        "audio_peak": max(c.get("audio_peak", 0.0) for c in group),
        "merged_from": len(group),
    }


def cap_unranked(candidates, floor):
    """Candidates that did not fit in the ranking request cannot outrank it."""
    return [{**c, "score": min(c["score"], floor), "ranked": False} for c in candidates]


# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------

def segment_peak_strengths(segments, peaks, before=1.0, after=2.0):
    """Strongest audio peak near each line (reactions often trail the words)."""
    strengths = {}
    if not peaks:
        return strengths
    times = sorted((float(p["time"]), float(p["strength"])) for p in peaks)
    for segment in segments:
        sid = canonical_id(segment.get("id"))
        if sid is None:
            continue
        lo, hi = segment["start"] - before, segment["end"] + after
        best = 0.0
        for time, strength in times:
            if time > hi:
                break
            if time >= lo:
                best = max(best, strength)
        if best > 0:
            strengths[sid] = max(best, strengths.get(sid, 0.0))
    return strengths


def annotate_transcript(transcript, strengths):
    """Append [LOUD x.x] to transcript lines whose id has a strong peak nearby."""
    if not strengths:
        return transcript, False
    marked = False
    lines = []
    for line in transcript.split("\n"):
        match = re.match(r"ID:(\S+) \[", line)
        strength = strengths.get(match.group(1)) if match else None
        if strength is not None and strength >= LOUD_MARK_THRESHOLD:
            line = f"{line} [LOUD {strength:.1f}]"
            marked = True
        lines.append(line)
    return "\n".join(lines), marked


def audio_seeds(peaks, segments, allowed_positions, candidates, *, min_strength=0.5,
                before=10.0, after=5.0, reach=5.0, limit=10):
    """
    Strong peaks that no proposed moment covers become extra candidates for
    the ranking pass, snapped to whole transcript lines around the peak.
    `allowed_positions` are indexes of lines with usable first-pass scores.
    """
    seeds = []
    for peak in sorted(peaks or [], key=lambda p: -float(p["strength"])):
        if len(seeds) >= limit:
            break
        time, strength = float(peak["time"]), float(peak["strength"])
        if strength < min_strength:
            break
        if any(c["start"] - 2.0 <= time <= c["end"] + 2.0 for c in candidates + seeds):
            continue
        near = [i for i in sorted(allowed_positions)
                if segments[i]["end"] >= time - reach and segments[i]["start"] <= time + reach]
        if not near:
            continue
        window = [i for i in sorted(allowed_positions)
                  if segments[i]["end"] >= time - before and segments[i]["start"] <= time + after]
        # Keep one contiguous run of lines that includes the nearest line.
        anchor = min(near, key=lambda i: abs((segments[i]["start"] + segments[i]["end"]) / 2 - time))
        run = [anchor]
        for i in reversed([w for w in window if w < anchor]):
            if i != run[0] - 1:
                break
            run.insert(0, i)
        for i in [w for w in window if w > anchor]:
            if i != run[-1] + 1:
                break
            run.append(i)
        while segments[run[-1]]["end"] - segments[run[0]]["start"] > MAX_MOMENT_SECONDS and len(run) > 1:
            run.pop(0 if run[0] != anchor else -1)
        text = " ".join(segments[i].get("text", "").strip() for i in run).strip()
        seeds.append({"start_index": run[0], "end_index": run[-1],
                      "start": float(segments[run[0]]["start"]), "end": float(segments[run[-1]]["end"]),
                      "score": None, "title": f"Loud moment at {format_time(time)}",
                      "reason": f"Sudden loudness spike (strength {strength:.1f}).",
                      "text": text, "source": "audio", "audio_peak": strength})
    return seeds


# ---------------------------------------------------------------------------
# Final assembly
# ---------------------------------------------------------------------------

def finalize(moments, segments, strengths=None, audio_boost=AUDIO_BOOST, allowed_positions=None):
    """
    Apply the audio boost, resolve overlaps (higher score claims a line first)
    and return the public moment list in time order. Lines outside
    allowed_positions (no usable first-pass score) are never assigned.
    """
    strengths = strengths or {}
    prepared = []
    for moment in moments:
        ids = [canonical_id(segments[i].get("id")) for i in range(moment["start_index"], moment["end_index"] + 1)]
        peak = max([moment.get("audio_peak", 0.0)] + [strengths.get(i, 0.0) for i in ids if i])
        score = moment["score"]
        reason = moment["reason"]
        if audio_boost and peak > 0:
            boost = round(audio_boost * peak, 2)
            score = round(min(10.0, score + boost), 2)
            reason = f"{reason} (+{boost:g} for an audio peak)"
        prepared.append({**moment, "score": score, "reason": reason, "audio_peak": round(peak, 2)})
    claimed, result = set(), []
    for moment in sorted(prepared, key=lambda m: (-m["score"], m["start"])):
        positions = [p for p in range(moment["start_index"], moment["end_index"] + 1)
                     if p not in claimed and (allowed_positions is None or p in allowed_positions)]
        if not positions:
            continue
        claimed.update(positions)
        ids = [segments[p]["id"] for p in positions]
        start = float(segments[positions[0]]["start"])
        end = float(segments[positions[-1]]["end"])
        identity = hashlib.sha256(json.dumps([str(i) for i in ids]).encode("utf-8")).hexdigest()[:16]
        result.append({"id": f"moment-{identity}", "start": start, "end": end,
                       "segment_ids": ids, "score": moment["score"], "title": moment["title"],
                       "reason": moment["reason"], "source": moment.get("source", "llm"),
                       "audio_peak": moment["audio_peak"], "ranked": moment.get("ranked", None),
                       "kind": moment.get("kind", "moment")})
    return sorted(result, key=lambda m: m["start"])
