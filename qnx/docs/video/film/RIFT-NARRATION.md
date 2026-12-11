# RIFT-QNX - narration script

Voice: Kokoro-82M `af_bella` (free, open-source neural TTS, Apache-2.0;
see `synth_kokoro.py`). It replaced espeak-ng and the macOS Samantha
voice, both of which sounded robotic. One line per scene segment;
durations are measured in `voice_durations.json` and scene starts are
fixed in `audio.py`, so every line ends before the next cue.

The script tells the product story (a failure nobody can reproduce, a
fix nobody can trust, proof instead of a claim). Implementation details
appear only as brief evidence on screen, never as the narration subject.

## Scene 01 - The claim (line starts 1.0 s)

> Your software says the bug is fixed. Great. But how would you actually
> know?

## Scene 02 - The problem (14.0 s)

> Here's the nightmare. A busy QNX system freezes. Work piles up. Clients
> wait. Then the moment passes, everything restarts, and nobody can ever
> reproduce it again. So was it fixed? Nobody knows.

## Scene 03 - Introducing RIFT-QNX (39.0 s)

> That's the hole RIFT-QNX fills. It catches the failure as it happened,
> locks the evidence away untouched, then tests your fix under the exact
> same conditions. Not a new test. The original failure.

## Scene 04 - The product, running (57.0 s)

> Watch it work. First, it tells you the truth about this machine. No QNX
> toolkit here, and it won't pretend otherwise. Then it opens the failing
> trace. Zero workers ready. Two hundred and forty eight milliseconds
> stuck. Exit one. The failure, reproduced on demand.

## Scene 04 - Sealed evidence (79.0 s)

> And the evidence is sealed. Touch one byte, and the next check refuses
> to run. No quiet edits.

## Scene 05 - Before / after (93.0 s)

> Now the fix. The worker stops holding everything up and replies when
> the work is done. Same load. Same rules. Reserve never hits zero again.
> And crucially, it's checked against the original failure, not some
> easier rerun.

## Scene 06 - Why QNX (119.0 s)

> And this runs against real QNX software, built for the real QNX
> resource manager. When there's no live QNX machine to replay on, it
> says so and stops, instead of inventing a pass. That's the whole
> point. Proof, not promises.

## Scene 07 - The outcome (146.0 s)

> A fix isn't proven because someone says it worked. It's proven when the
> failure is tested again, and fails to happen. RIFT-QNX. Make
> remediation testable.
