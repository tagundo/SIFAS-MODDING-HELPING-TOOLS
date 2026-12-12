"""Original PCM fixtures for offset, edit, and uncertain audio matches."""

from pathlib import Path
import tempfile
import unittest
import wave

import numpy as np

from webtools.tools import mv_audio_sync


def _wav(path, samples, *, rate=8000, stereo=False):
    # The generated signals are in one-millisecond buckets. Holding each
    # sample through one bucket creates equivalent inputs at different rates.
    pcm = np.repeat(np.rint(samples * 32767).astype("<i2"), rate // 1000)
    if stereo:
        pcm = np.repeat(pcm, 2)
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2 if stereo else 1, 2, rate, 0, "NONE", ""))
        stream.writeframes(pcm.tobytes())


class AudioSyncTests(unittest.TestCase):
    def test_finds_internal_deletion_despite_initial_offset_and_gain(self):
        generator = np.random.default_rng(52)
        source = generator.uniform(-0.6, 0.6, 15000)
        target = np.concatenate((source[700:5100], source[8100:])) * 0.46 + 0.01
        with tempfile.TemporaryDirectory() as folder:
            first, second = (Path(folder) / name for name in ("full.wav", "edited.wav"))
            _wav(first, source, rate=8000)
            _wav(second, target, rate=12000, stereo=True)
            result = mv_audio_sync.compare(first, second)

        self.assertEqual(result["format"], "mv-audio-sync/1")
        self.assertEqual((result["sourceDuration"], result["targetDuration"]), (15, 11.3))
        self.assertEqual([item["status"] for item in result["windows"]],
                         ["matched", "matched", "no-match", "matched", "matched"])
        head, tail = result["sections"]
        self.assertEqual((head["anchorCount"], tail["anchorCount"]), (2, 2))
        self.assertAlmostEqual(head["sourceOffset"], 0.7, delta=0.001)
        self.assertAlmostEqual(tail["sourceOffset"], 3.7, delta=0.001)

    def test_quiet_and_repeated_audio_do_not_produce_anchors(self):
        generator = np.random.default_rng(81)
        motif = generator.uniform(-0.6, 0.6, 2000)
        other = generator.uniform(-0.6, 0.6, 2000)
        quiet = np.zeros(2000)
        source = np.concatenate((motif, other, quiet, motif))
        target = np.concatenate((motif, quiet, generator.uniform(-0.6, 0.6, 2000)))
        with tempfile.TemporaryDirectory() as folder:
            first, second = (Path(folder) / name for name in ("full.wav", "edited.wav"))
            _wav(first, source)
            _wav(second, target)
            result = mv_audio_sync.compare(first, second)

        self.assertEqual([item["status"] for item in result["windows"]], ["ambiguous", "quiet", "no-match"])
        self.assertEqual(result["sections"], [])

    def test_rejects_too_short_wav(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "short.wav"
            _wav(path, np.zeros(1000))
            with self.assertRaisesRegex(ValueError, "1.5 seconds"):
                mv_audio_sync.compare(path, path)


if __name__ == "__main__":
    unittest.main()
