"""Three sample source videos, generated with FFmpeg's test sources so no binaries live in git.

Each fixture has scripted "speech": the audio is loud where a sentence is spoken and near-silent between
sentences, and a matching word-level transcript is returned so tests can stand in for Whisper (whose
model can't be downloaded in CI). Run this file to write the videos to a folder and look at them:

    uv run python -m tests.fixtures.videos /tmp/fixtures
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field

from media.analysis.transcribe import Transcript, Word


@dataclass
class Fixture:
    name: str
    width: int
    height: int
    fps: int
    duration: float
    scenes: list[str]  # lavfi sources, equal length, hard cuts between them
    script: list[str] = field(default_factory=list)  # spoken sentences, in order
    first_word_s: float = 0.5
    pause_s: float = 0.8  # silence between sentences

    @property
    def cuts(self) -> list[float]:
        step = self.duration / len(self.scenes)
        return [round(step * i, 2) for i in range(1, len(self.scenes))]

    def timed_sentences(self) -> list[list[Word]]:
        out: list[list[Word]] = []
        t = self.first_word_s
        for text in self.script:
            sent: list[Word] = []
            for w in text.split():
                d = max(0.18, len(w) / 18 + 0.1)
                sent.append(Word(w, round(t, 3), round(t + d * 0.9, 3), 0.95))
                t += d
            out.append(sent)
            t = sent[-1].e + self.pause_s
        assert t < self.duration, f"{self.name}: script runs past the end of the video"
        return out

    def words(self) -> list[Word]:
        return [w for sent in self.timed_sentences() for w in sent]

    def speech_windows(self) -> list[tuple[float, float]]:
        return [(s[0].s, s[-1].e) for s in self.timed_sentences()]

    def transcript(self) -> Transcript:
        ws = self.words()
        return Transcript(" ".join(self.script), ws, "en" if ws else None, "fixture")

    def make(self, path: str) -> str:
        step = self.duration / len(self.scenes)
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        for src in self.scenes:
            args += ["-f", "lavfi", "-i", f"{src}=s={self.width}x{self.height}:r={self.fps}"]
        parts = "".join(
            f"[{i}:v]trim=duration={step},setpts=PTS-STARTPTS,format=yuv420p[s{i}];"
            for i in range(len(self.scenes))
        )
        concat = "".join(f"[s{i}]" for i in range(len(self.scenes)))
        fc = f"{parts}{concat}concat=n={len(self.scenes)}:v=1[v]"
        if self.script:
            gate = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in self.speech_windows())
            # A buzzy two-tone "voice" with syllable-rate wobble, loud only while a sentence is spoken.
            expr = f"(0.02+0.5*({gate})*(0.6+0.4*sin(2*PI*4*t)))*(sin(2*PI*180*t)+0.5*sin(2*PI*450*t))/1.5"
            args += ["-f", "lavfi", "-i", f"aevalsrc='{expr}':s=48000:d={self.duration}"]
            fc += f";[{len(self.scenes)}:a]anull[a]"
        args += ["-filter_complex", fc, "-map", "[v]"]
        if self.script:
            args += ["-map", "[a]", "-c:a", "aac", "-b:a", "96k"]
        args += ["-t", str(self.duration), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", path]
        subprocess.run(args, check=True)  # noqa: S603
        return path


APP_DEMO = Fixture(
    name="app_demo_landscape",
    width=1280,
    height=720,
    fps=30,
    duration=60.0,
    scenes=["testsrc2", "smptebars", "yuvtestsrc", "rgbtestsrc", "testsrc"],
    script=[
        "Hey, I'm Maya and I built Tally because I kept losing track of my money.",
        "So let me show you how it works.",
        "You connect your bank once.",
        "Watch what happens when I scan this grocery receipt.",
        "It splits every item between me and my roommates in two seconds.",
        "Before Tally, splitting rent took us an hour of texting every month.",
        "Now it takes zero minutes.",
        "Why do most budgeting apps fail?",
        "Because they make you do the boring part.",
        "Tally does the boring part for you.",
        "Here's the secret feature nobody talks about.",
        "It reminds your friends to pay you back, so you never have to.",
        "Download Tally free and try it with your roommates tonight.",
    ],
)

SCREEN_RECORDING = Fixture(
    name="screen_recording_vertical_silent",
    width=720,
    height=1280,
    fps=30,
    duration=30.0,
    scenes=["testsrc2", "rgbtestsrc", "smptehdbars", "testsrc", "pal75bars"],
)

PODCAST = Fixture(
    name="podcast_square_60fps",
    width=720,
    height=720,
    fps=60,
    duration=40.0,
    scenes=["testsrc2"],
    script=[
        "The biggest mistake founders make is building in silence.",
        "We posted every single day for ninety days.",
        "And our first ten thousand users came from one video.",
        "What did that video have that the others didn't?",
        "It opened with the result, not the product.",
        "People don't care about features, they care about what changes for them.",
        "That one idea doubled our installs.",
    ],
)

ALL = [APP_DEMO, SCREEN_RECORDING, PODCAST]


class FixtureTranscriber:
    """Stands in for Whisper: returns the fixture's scripted transcript."""

    def __init__(self, fx: Fixture) -> None:
        self.fx = fx
        self.model = "fixture"

    def transcribe(self, audio: object) -> Transcript:
        return self.fx.transcript()


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    os.makedirs(out, exist_ok=True)
    for fx in ALL:
        p = fx.make(os.path.join(out, f"{fx.name}.mp4"))
        with open(os.path.join(out, f"{fx.name}.transcript.json"), "w") as f:
            json.dump(fx.transcript().words_json(), f)
        print(p)
