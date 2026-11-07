# Cover song video

`python -m replay.cover_song <stage> --config CONFIG.json` turns a sung acapella video and a
reference song into a 9:16 video with the song's backing, a tuned and mixed lead and one-line
lyrics. The config and media stay under ignored `edits/work/`, and no stage opens a GUI app.

## Stages

| Stage | Result |
| --- | --- |
| `separate` | Vocal and backing stems of the source and the song (Mel-RoFormer) |
| `analyze`, `align` | Song position and clock of the acapella |
| `section` | Backing and guide stretched to the acapella clock |
| `tune` | Dereverberated, repaired and pitch-corrected lead |
| `transcribe`, `captions` | Lyric timing from the transcribe app's headless run and `--relayout` |
| `mix` | Final mix and processed stems, balanced per lyric line, so it needs `captions` first |
| `render` | The finished video |
| `verify` | Pitch and timing against the guide, printed without a verdict |
| `check` | Pass or fail of the finished mix and caption timing; exits 1 on a failure |
| `harness` | All of the above except `analyze`, repairing the settings until `check` passes |

`separate` and `analyze` are tested with mocks only; the other stages have run on real material through
this CLI. Downloading the sources and making the stems' mixture files are outside the stages.

`tune` moves each phrase as a whole and cuts between phrases at the quietest frame, so a cut does not
open a hole in a vowel. `align.syllable_spans` lists source-time ranges to fit to the song syllable by
syllable: inside them the voice is stretched until its onsets land on the guide's. These ranges are
editing intent chosen by ear, so the list stays empty unless a passage sounds off.
`align.rhythm_spans` works the same way for a passage whose note lengths should follow the song: it
also lands sound ends and note starts on the guide's, so a held note gets as long as the song's.
Syllable spans suit a passage already close to the song; rhythm spans reach further. Inside either, a
sounding frame stretches 20% at most and a quiet one much more, so a big move happens between sounds
instead of squeezing the vowels around them.
`align.hold_spans` lists source-time ranges of one sustained sound to lengthen by 35%, past that limit,
for a line's last vowel that stops short of the song's. The delay stays until the next cut, so the next
phrase keeps its time; leave enough quiet before it.
`align.anchors` lists `[source, lead]` pairs that pin one source time to one lead time inside a fit,
for a sound end the guide's own edges miss, such as a vowel that runs into a voiced consonant: the
total level shows no end there, so compare the 1.5-3.5 kHz band with the song's. `align.contour_spans`
lists lead-time ranges whose pitch follows the song's line itself instead of a level note, for a slide
between two notes that the song draws differently. Neither runs by itself: the song's pitch is too rough
to follow everywhere, so both stay editing intent.

A note with little other held pitch around it is speech, and so is a phrase whose notes sit two
semitones or more from the song's, so `tune` leaves their pitch alone. Correcting them gains no melody
and slid spoken lines by over a semitone, which sounded processed. Where no shift applies, the voice
skips the pitch tool, which costs detail even at zero shift, and also the tinny-band cut, because the
high formant of a spoken vowel is part of the word.

Held notes stay level. A note of 140 ms or more follows a smoothed copy of its own pitch instead of one
fixed shift, so the voice's wobble does not stay in it. That curve starts where the voice runs into the
note from the side the shift pushes away from, because a shift interpolated over that run-in overshot
the note. A short note right after a held one takes the held note's target when its own is a semitone
away and off the scale, and a hot slide is not softened when a note on the same target follows at once,
which would put a step inside the held sound. A falling line that is no note of its own, over a steady
guide or running into a held note, gets its own shift to the target.

A pitch frame or two misread between two notes of one tone no longer lets a dip in the voice escape the
flattening: the first note's curve runs on to the second. A real gap is left alone, since an unvoiced
frame is no misread. A note read from a reverb tail, with no voice under it, gets no shift, because its
corner would lean into the next sound.

`rubberband -3 -F --pitchmap` applies a shift 88-92 ms before its map says, and pitch frames name their
window's start, which adds 20 ms. `tune` delays the map by the measured 110 ms. Without that, the next
note's shift lands on the second half of the current one and widens its wobble. `shift_lag` fails if a
new version of the tool moves this.

The voice keeps its dynamics: there is no compressor in `mix`, because a fast one lifted consonants and
breath by up to 10 dB and halved the level range. `tune` only lowers what sounds tinny, measured from
the voice itself: harmonics that outweigh the mids on high notes, and a fixed peak above 3 kHz.
`mix.lead_db` sets the vocal level instead, so check it against the backing after changing the lead.

`mix` runs twice to balance the lyric lines without moving anything inside one. The first run measures;
the second brings each line's voice to the mean of all lines, which holds the total level, and sets the
backing by how far the line's quiet voice stands above it. The backing rises only under a clear surplus,
because a line's average can hide a quiet end, and by 1.5 dB at most. The backing's voice band also
ducks under a soft voice, so it does not come back on the end of a word. `mix.lifts` lists lead-time
`[start, stop]` spans to raise by 3 dB on top of the line's gain, editing intent for a soft opening
chosen by ear, so it stays empty unless one sounds too quiet. Overlapping spans add up, so a syllable
that is still too soft takes a second, shorter span.

`tests/test_cover_mix_quality.py` runs the real graph on synthetic tones and holds these properties:
the voice's range, no lift in the tinny bands, no distortion, the limit, level lines, the backing's
ducking and its top. Change those numbers only with a measured reason.

`render` shows each lyric line on one row with the same font size. The size comes from the widest
line and the side margin, so a line too long for a readable size is an error instead of a wrap.
Each line appears 0.1 s ahead of its voice, because text that appears with the voice reads as late. Only
the display moves: `mix` keeps balancing on the lines fitted to the voice.

## Judging a mix

`check` turns each fault a listener reported into a number, so run it after `render` and before
listening. `tests/test_cover_check.py` holds each rule on synthetic signals, passing and failing.

| Rule | Fault heard | Measure | Limit |
| --- | --- | --- | --- |
| `buried_note` | Voice under the backing | Voice over backing, 300 Hz-5 kHz, per sound of 80 ms or more | at least 11 dB |
| `buried_end` | The end of a word lost, a last vowel too short | The same over the last 40% of the sound | at least 7 dB |
| `line_spread` | Volume swinging between lines | Loudest line minus softest | at most 1.5 dB |
| `weak_opening` | A line's first word too soft | First 0.25 s against the line's median | at least -1.5 dB |
| `peak` | Limiter missing | Largest sample of either channel | at most 0.85 |
| `lost_dynamics` | Flat voice, distortion | Sounding level range lost against the raw voice | at most 4 dB |
| `top_lift` | Tinny voice | Top bands above 5.5 kHz against the mids, compared with the raw voice | at most +3 dB |
| `backing_top_loss` | Harp and high notes missing | Backing above 8 kHz against the mids, compared with the stem | at most 1 dB |
| `processed_tilt` | Processed voice, lost detail | Per line, 2.1-3.6 kHz against 1.5-2.1 kHz, compared with the raw voice | at most +3.5 dB |
| `squeezed_sound` | Cramped vowel | Rate of the sounding frames, 1st percentile | at least 0.79 |
| `shift_lag` | Held notes wobbling | Delay that best fits the shift measured from the tuned voice to the planned curve | at most 20 ms |
| `timing` | Lines off the song | Per line, typical distance of sound starts and ends from the guide's | at most 60 ms |
| `caption_late`, `caption_early` | Captions late or early | Time from the displayed frame to the voice | 40 to 200 ms ahead |
| `caption_overlap` | Two lines on screen | Overlap of neighbouring screens | none |

The limits come from one song, so a second song may need them moved, with a measured reason. Each cell
is that version's measure on the song they were set on, and a bold cell fails. Older versions' lyric
line times were not kept, so `line_spread`, `weak_opening` and `timing` used the approved version's. A
dash marks a measure that needs what was not kept: the timing plan of V9 and V10, the captions of V9 to
V13 and the pitch maps of V9 to V14. V15 was approved, and then the listener reported its held notes
wobbling. V16 fixes that, and the listener then reported two passages of it, which V17 fixes. Neither pass
includes listening yet.

| Rule | V9 | V10 | V11 | V12 | V13 | V14 | V15 (approved) | V16 | V17 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `buried_note` | **8.7** | **3.0** | **8.9** | **8.2** | **8.2** | 11.9 | 11.9 | 11.8 | 11.5 |
| `buried_end` | 9.8 | **2.1** | **6.4** | **3.8** | **4.3** | 7.4 | 7.4 | 7.3 | 7.2 |
| `line_spread` | **2.6** | **4.4** | 0.0 | 0.5 | 0.8 | 0.8 | 0.8 | 0.8 | 0.8 |
| `weak_opening` | -1.0 | **-3.5** | **-3.5** | **-2.5** | -0.2 | -0.2 | -0.2 | -0.1 | -0.2 |
| `lost_dynamics` | **8.8** | 1.8 | 2.4 | 2.3 | 2.4 | 2.6 | 2.6 | 2.7 | 2.9 |
| `top_lift` | **8.4** | 1.0 | 2.4 | 1.8 | 1.7 | 1.7 | 1.7 | 1.7 | 1.7 |
| `processed_tilt` | - | - | **5.2** | 2.4 | 2.8 | 2.8 | 2.8 | 2.5 | 2.5 |
| `shift_lag` | - | - | - | - | - | - | **100** | 0 | 0 |
| `timing` | **70** | **70** | **80** | **85** | 45 | 45 | 45 | 45 | 45 |
| `caption_late` | - | - | - | - | - | **-37** | 47 | 47 | 47 |

`peak`, `backing_top_loss`, `squeezed_sound`, `caption_early` and `caption_overlap` failed none of the
stored versions, so only the synthetic tests show that they can fail. A clipped sound the listener
reported stayed under the peak limit in every stored mix: `peak` catches a missing limiter, not that.

A pass does not replace listening. Five reported faults have no rule. For room reverb and the rhythm of
a single phrase inside a line, the measures tried did not separate the rejected versions from the
approved one. A doubled voice, a light voice and a clipped low note were not measured on their own,
because the stems of those versions were not kept. `shift_lag` checks one cause of wobbling held notes,
not the wobble: the spread inside a note also rises on real slides and word ends, so no limit on it held.
Reject a mix by ear whatever `check` says, then look for a measure before moving a limit.

## Running a new song

`harness` is the one command for a new song once the sources and the stems' mixture files exist. It
stops at the first missing file and names it.

It writes the repaired settings to `<config>.harness.json` beside the config and never changes the
config itself. Each stage runs only if its settings, input files or code changed or an output is
missing, so a lift repeats `mix` alone and a run after a stop goes on from there. Editing the config
starts the repairs over. `align`'s fit fills `section.slope` and `section.intercept`, so the config's
values for those two do not matter. `render/harness-log.jsonl` keeps each round's measures and spans.

| Rule failed | Repair |
| --- | --- |
| `buried_note` | `mix.lifts` over the note |
| `buried_end` | `mix.lifts` over the end of the note |
| `weak_opening` | `mix.lifts` over the line's first 0.25 s of sound |
| `timing` | `align.rhythm_spans` over the line, on the acapella clock, alone in that round |

A place takes two lifts at most, and a line already inside the rhythm spans takes no more. The other
rules have no setting to repair them, and the limits never move. When no repair is left, or after six
rounds, the harness exits 1 with the failing measures and renders nothing. After a pass it renders,
runs `verify` and decodes the whole video.

`align.hold_spans`, `align.syllable_spans`, `align.anchors` and `align.contour_spans` stay editing
intent, so the harness never adds them. A
pass still means only that `check` passed: the limits come from one song, and the listening comes
after it.

So far it has run on that one song, starting from no spans at all. It passed in four rounds and found
the approved fit to the digit, but it stopped as soon as the rules passed: `timing` ended at 60 ms, on
the limit, where the approved version's rhythm span over three lines reached 45 ms.

## Fixing one passage

When the listener names a passage of a version, change that passage and nothing else.

1. Copy the config to a new one with its own `render_dir` and `output_video`, so the version the listener
   heard stays. Older configs lack newer keys and do not load, so compare against a render folder.
2. Measure the passage against the song before changing anything:
   `python -m replay.cover_compare OLD_RENDER_DIR --config OLD_OR_NEW.json --span START STOP`. It needs
   a `tune` of the new config, so run that first with the settings unchanged.
3. Name the cause from the numbers. Add editing intent to the new config (`align.anchors`,
   `align.contour_spans`, `align.hold_spans`, `mix.lifts`), or fix shared code when the cause is general.
4. Run `tune`, `mix`, `render`, `check` and `verify`.
5. Run `cover_compare` again. Its first lines list every timing move, shift change and note difference
   across the whole song, and each must belong to the passage. Anything else is a side effect to remove,
   whatever the passage itself now measures.

Each row starts with the lead second and the source second that lands there, which is what an
`align.anchors` pair takes; use the new version's numbers, since the source second comes from its plan.
Then come pitch, level and the 1.5-3.5 kHz band for the old version, the new one and the song, at the
song time the plan's clock gives. Pitch comes from the harmonics, because YIN misreads single frames.
A fit that moves a sound end also changes the line's level, so a rule such as `buried_end` can fail
elsewhere in the line; lengthen an existing lift before adding one.
