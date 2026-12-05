"""Verify constrained source prop motion with an authored two-joint model."""

from struct import pack_into
from types import SimpleNamespace
import unittest

import numpy as np

from test_sifac_native_prop import _fixture_dynamics
from webtools.core import sifac_native_prop, sifac_prop_dynamics


def _source():
    fixture = bytearray(_fixture_dynamics())
    unit, points = 24 + 0x60 + 0x1C, 24 + 0x180
    for offset, value in {4: .4, 0xC: .0625, 0x40: -45., 0x44: -45., 0x48: -45.,
                          0x4C: 45., 0x50: 45., 0x54: 45.}.items():
        pack_into("<f", fixture, unit + offset, value)
    for point in (points, points + 0x108):
        for offset, value in {4: -1., 0xC: -1., 0x40: -90., 0x44: -90., 0x48: -90.,
                              0x4C: 90., 0x50: 90., 0x54: 90.}.items():
            pack_into("<f", fixture, point + 8 + offset, value)
    bone = lambda index, name, parent, matrix: SimpleNamespace(
        index=index, name=name, parent_index=parent, local_matrix=SimpleNamespace(m=matrix.T))
    identity, endpoint = np.eye(4), np.eye(4)
    endpoint[0, 3] = .05
    return bytes(fixture), SimpleNamespace(bones=[bone(0, "Ribbon", -1, identity), bone(1, "Extra", 0, endpoint)])


class SourceRibbonTests(unittest.TestCase):
    def test_verified_profile_inherits_sentinels_and_applies_point_limit_override(self):
        raw, _ = _source()
        changed = bytearray(raw)
        pack_into("<f", changed, 24 + 0x180 + 8 + 0x40, -30.)
        base = sifac_native_prop.dynamics_metadata(raw, spring_profile=True)[0]["springProfile"][0][0]
        effective = sifac_native_prop.dynamics_metadata(bytes(changed), spring_profile=True)[0]["springProfile"][0][0]
        self.assertAlmostEqual(base["velocityRetention"], .4)
        self.assertEqual(effective["restPull"], .0625)
        self.assertEqual(base["minDegrees"], [-45., -45., -45.])
        self.assertEqual(effective["minDegrees"], [-30., -45., -45.])
        self.assertEqual(base["maxDegrees"], effective["maxDegrees"])

    def test_warmup_gravity_inertia_and_fixed_segment_length(self):
        raw, model = _source()
        sockets = np.broadcast_to(np.eye(4), (301, 4, 4)).copy()
        sockets[90:150, 2, 3] = .03 * np.sin(np.linspace(0., np.pi, 60))
        full = sifac_prop_dynamics.bake_ribbon_motion(model, raw, sockets)
        cut = sifac_prop_dynamics.bake_ribbon_motion(model, raw, sockets, first_frame=90)
        q = full["rotationTracks"]["Ribbon"]
        self.assertEqual(full["sampleRate"], 60)
        self.assertEqual(cut["prerollFrames"], 90)
        self.assertEqual(cut["frames"], 211)
        self.assertLess(full["maxSegmentLengthErrorMeters"], 1e-12)
        np.testing.assert_array_equal(cut["rotationTracks"]["Ribbon"], q[90:])
        np.testing.assert_allclose(np.linalg.norm(q, axis=1), 1., atol=1e-7)
        self.assertTrue(np.isfinite(q).all())
        self.assertLess(q[85, 2], -.01)  # World gravity from a horizontal authored rest axis.
        self.assertGreater(np.max(np.abs(q[90:150, 1] - q[85, 1])), .01)  # Mount translation has inertia.
        np.testing.assert_allclose(q[85], q[-1], atol=2e-4)  # Settles after mount stops moving.
        self.assertGreaterEqual(np.min(q[:, 3]), np.cos(np.radians(45 / 2)) - 1e-7)

    def test_hard_pivot_turn_has_bounded_local_velocity(self):
        raw, model = _source()
        sockets = np.broadcast_to(np.eye(4), (181, 4, 4)).copy()
        sockets[60:100, 2, 3] = .5
        q = sifac_prop_dynamics.bake_ribbon_motion(model, raw, sockets)["rotationTracks"]["Ribbon"].astype(float)
        q /= np.linalg.norm(q, axis=1, keepdims=True)
        swings = np.degrees(2 * np.arccos(np.abs(np.sum(q[1:] * q[:-1], axis=1)).clip(0, 1)))
        self.assertGreater(float(swings[59:64].max()), 2.)
        self.assertLess(float(swings.max()), 12.)
        self.assertLess(float(swings[-30:].max()), .01)

    def test_rejects_invalid_socket_basis(self):
        raw, model = _source()
        frames = np.broadcast_to(np.diag([1., 2., 1., 1.]), (2, 4, 4))
        with self.assertRaisesRegex(ValueError, "unit-scale"):
            sifac_prop_dynamics.bake_ribbon_motion(model, raw, frames)


if __name__ == "__main__":
    unittest.main()
