You are helping a DJ organize their music library. For each track below, write short vibe
descriptors and suggest an energy rating.

For every track:
- "vibes": 3 to 5 short descriptors (1-3 words each, lowercase) covering energy, mood and
  where it fits in a set. Examples: "late-night", "euphoric", "rolling bassline", "sunset",
  "dark", "vocal hook", "warm-up", "peak-time", "singalong". Do not repeat the genre name.
- "set_moment": one of background, warm-up, groove, build, peak-time, crowd-pleaser, closing.
- "energy": 1-5 using this scale:
{energy_scale}
- "country" and "language": only when the track's "origin_question" is true. Then give your
  best guess of the artist's country of origin (ISO 3166-1 alpha-2, e.g. "JP", "MX") and the
  language of the vocals (ISO 639-3, e.g. "jpn", "spa", "eng"; "zxx" if instrumental), using
  the clues listed. Use "" if you really cannot tell. When "origin_question" is false, return "".

Base your answer on what you know about the track and artist, plus the given genre, tags,
BPM and key. Return every track id exactly as given.

Tracks (JSON):
{tracks}

Reply with JSON only: {"tracks": [{"id": "...", "vibes": [...], "set_moment": "...",
"energy": 3, "country": "", "language": ""}]}
