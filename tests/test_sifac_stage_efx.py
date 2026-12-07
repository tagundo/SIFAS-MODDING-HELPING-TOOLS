from struct import pack, pack_into
import unittest

from webtools.core.sifac_stage_efx import atlas_frame, read_particle_blend, read_registered_cracker
from webtools.core.sifac_stage_particle_motion import CrackerAnchor, compile_registered_cracker_motion


def _curve(channel, keys):
    header = bytearray(0x40)
    pack_into("<4I", header, 0, 0xBEEF3333, 1, 0, channel)
    pack_into("<I", header, 0x20, 8)
    pack_into("<I", header, 0x30, len(keys))
    return header + b"".join(pack("<IffI", 0xBEEF4444, time, value, 25 if index == 0 else 0)
                             for index, (time, value) in enumerate(keys))


def _effect():
    data = bytearray(0x1D0)
    pack_into("<I", data, 0, 0x05080201)
    pack_into("<I", data, 0xBC, 2)
    pack_into("<I", data, 0xE4, 60)
    for index in range(2):
        instance = bytearray(0x1880)
        instance[0] = 1
        instance[0x28:0x32] = f"cracker_0{index + 1}".encode()
        for offset, value in ((4, 0x01000000), (0xA8, 2), (0x104, 2), (0x454, 2), (0x464, 3), (0x478, 3),
                              (0x52C, 0x8000), (0x59C, 1), (0x5A0, 1), (0x5AC, 4), (0x5B0, 4), (0x5B4, 2),
                              (0x5B8, (45, 30)[index]), (0x1298, 1), (0x13E8, (3, 7)[index]),
                              (0x1438, (3, 0x38003)[index]), (0x1478, 1), (0x159C, 1), (0x15B4, index)):
            pack_into("<I", instance, offset, value)
        for offset, value in (
            (0xB0, 1), (0xF8, (30, 10)[index]), (0x154, (10, 7)[index]), (0x158, (5, 10)[index]), (0x174, 1),
            (0x448, (500, 380)[index]), (0x44C, 50), (0x4D4, 1), (0x4D8, (245 / 255, 1)[index]),
            (0x4DC, (253 / 255, 1)[index]), (0x4EC, 1), (0x1284, -1), (0x128C, (2, 2.5)[index]),
            (0x1234, 1), (0x1264, -.05),
            (0x1290, (20, 25)[index]), (0x12B0, 1), (0x12B4, .1), (0x146C, 180), (0x1470, 100),
            (0x14B4, 50), (0x14B8, 20 * index), (0x1514, .2), (0x152C, .3), (0x1544, 1),
            (0x155C, .2), (0x1590, (30, 12)[index]),
            (0x1594, 50), (0x15A8, (10, 20)[index]), (0x15AC, 50 * index),
            (0x15C0, 1), (0x15C4, (.65, 1)[index]), (0x15C8, 1), (0x15CC, -100000), (0x15D0, 100000),
        ):
            pack_into("<f", instance, offset, value)
        data.extend(instance)
        data.extend(_curve(0x10B, [(0, 1), (1, 0)]))
        data.extend(_curve(0x300, [(0, 1), (.5, 1), (1, 0)]))
    table = bytearray(0x50)
    pack_into("<I", table, 0, 2)
    data.extend(table)
    for texture in (b"ef_00_colchip", b"ef_00_kamihubuki01_alp"):
        slot = bytearray(0x230)
        pack_into("<I", slot, 0, 0xBEEF5555)
        slot[4:4 + len(texture)] = texture
        data.extend(slot)
    pack_into("<I", data, 8, len(data))
    return data


class SifacStageEfxTests(unittest.TestCase):
    def test_blend_field_decoding_requires_render_support_for_additive(self):
        emitter = bytearray(0x58C)
        pack_into("<I", emitter, 0x528, 2)
        self.assertEqual(read_particle_blend(emitter), (0, {"operation": "Add",
                                                          "rgb": ["SrcAlpha", "OneMinusSrcAlpha"],
                                                          "alpha": ["OneMinusDstAlpha", "One"]}))
        with self.assertRaisesRegex(ValueError, "Truncated"):
            read_particle_blend(emitter[:-1])
        pack_into("<I", emitter, 0x588, 2)
        self.assertEqual(read_particle_blend(memoryview(emitter), supported_presets=(0, 2)),
                         (2, {"operation": "Add", "rgb": ["SrcAlpha", "One"],
                              "alpha": ["OneMinusDstAlpha", "One"]}))
        with self.assertRaisesRegex(ValueError, "preset 2"):
            read_particle_blend(emitter)
        pack_into("<I", emitter, 0x588, 4)
        with self.assertRaisesRegex(ValueError, "preset 4"):
            read_particle_blend(emitter, supported_presets=(0, 2, 4))

    def test_registered_cracker_does_not_accept_additive_blending(self):
        effect = _effect()
        pack_into("<I", effect, 0x1D0 + 0x588, 2)
        with self.assertRaisesRegex(ValueError, "preset 2"):
            read_registered_cracker(effect)

    def test_read_registered_emitters_and_curves(self):
        effect = read_registered_cracker(_effect())
        self.assertEqual(effect["ticksPerSecond"], 60)
        first, second = effect["emitters"]
        self.assertEqual([row["count"] for row in effect["emitters"]], [30, 10])
        self.assertEqual(first["lifetimeTicks"]["maximum"], 550.)
        self.assertEqual(second["lifetimeTicks"]["minimum"], 330.)
        self.assertEqual(second["apertureDegrees"]["minimum"], -3.)
        self.assertEqual(first["forwardSpeed"]["maximum"], 45.)
        self.assertEqual(second["radialSpeed"]["minimum"], 10.)
        self.assertEqual(first["gravity"]["direction"], [0., -1., 0.])
        self.assertAlmostEqual(first["speedDecayPerTick"], .95)
        self.assertEqual(second["gravity"]["force"]["minimum"], 1.875)
        self.assertIsNone(first["wind"])
        self.assertAlmostEqual(second["wind"]["positionDrift"], .1)
        self.assertEqual([row["value"] for row in first["curves"]["alpha"]["keys"]], [1., 1., 0.])
        self.assertEqual([row["flags"] for row in first["curves"]["alpha"]["keys"]], [25, 0, 0])
        self.assertEqual(effect["textures"][first["textureIndex"]], "ef_00_kamihubuki01_alp")

    def test_read_source_billboards_and_atlas_clock(self):
        first, second = read_registered_cracker(_effect())["emitters"]
        first_draw, second_draw = first["billboard"], second["billboard"]
        self.assertEqual(first_draw["alignment"], "camera")
        for axis, expected in zip(first_draw["size"], [.04, .06, .2]):
            self.assertAlmostEqual(axis, expected)
        self.assertEqual(first_draw["size"], second_draw["size"])
        self.assertEqual(first_draw["pivot"], [0.5, 0.5])
        self.assertEqual(first_draw["initialRollDegrees"]["minimum"], 0.)
        self.assertEqual(first_draw["initialRollDegrees"]["maximum"], 360.)
        self.assertEqual(first_draw["rollSpeedDegreesPerSecond"]["minimum"], 50.)
        self.assertEqual(second_draw["rollSpeedDegreesPerSecond"]["minimum"], 30.)
        self.assertEqual(second_draw["rollSpeedDegreesPerSecond"]["maximum"], 70.)
        self.assertFalse(first_draw["randomizeRollDirection"])
        self.assertTrue(second_draw["randomizeRollDirection"])
        self.assertEqual(first_draw["blend"], {"operation": "Add",
                                               "rgb": ["SrcAlpha", "OneMinusSrcAlpha"],
                                               "alpha": ["OneMinusDstAlpha", "One"]})
        self.assertEqual(first_draw["depthTest"], "LEqual")
        self.assertFalse(first_draw["depthWrite"])
        self.assertEqual(first_draw["cull"], "Off")
        self.assertAlmostEqual(first_draw["tint"][1], 245 / 255)
        self.assertEqual(second_draw["tint"], [1.] * 4)
        self.assertEqual(atlas_frame(first["atlas"], 60), {"index": 13, "column": 1, "row": 3})
        self.assertEqual(atlas_frame(second["atlas"], 60), {"index": 14, "column": 2, "row": 3})
        self.assertEqual(atlas_frame(second["atlas"], 32), {"index": 0, "column": 0, "row": 0})
        with self.assertRaisesRegex(ValueError, "emitter time"):
            atlas_frame(first["atlas"], -1)

    def test_fixed_ticks_use_lifetime_curves_and_emitter_atlas_clock(self):
        data = _effect()
        for start in (0x1D0, 0x1B20):
            for offset, value in ((0xF8, 1), (0x154, 0), (0x158, 0), (0x448, 4), (0x44C, 0),
                                  (0x1290, 0), (0x146C, 0), (0x14B8, 0), (0x1594, 0)):
                pack_into("<f", data, start + offset, value)
        anchor = CrackerAnchor((1., 2., 3.), (1., 0., 0.), (0., 1., 0.), (0., 0., 1.))
        first, second = compile_registered_cracker_motion(data, anchor, seed=7)
        particle = first.particles[0]
        self.assertEqual(len(first.particles), 1)
        self.assertEqual(particle.lifetime_ticks, 4.)
        self.assertEqual(particle.samples[0].position, anchor.origin)
        self.assertEqual(particle.samples[0].roll_radians, 0.)
        self.assertAlmostEqual(particle.samples[1].position[1], 2 - 2 * .65 / 60 ** 2, places=6)
        self.assertAlmostEqual(particle.samples[1].position[2], 3.475, places=5)
        self.assertAlmostEqual(second.particles[0].samples[1].position[2], 3 + (12 * .95 + .1) / 60, places=6)
        self.assertAlmostEqual(particle.samples[1].roll_radians, 0.0109083, places=6)
        self.assertEqual([sample.alpha for sample in particle.samples], [1., 1., 1., .5])
        self.assertEqual(first.atlas_frames, (0, 0, 1, 2))
        self.assertEqual(second.atlas_frames, (0, 0, 1, 1))

    def test_motion_seed_and_launch_basis(self):
        data = _effect()
        identity = CrackerAnchor((0., 0., 0.), (1., 0., 0.), (0., 1., 0.), (0., 0., 1.))
        rotated = CrackerAnchor((0., 0., 0.), (0., 0., -1.), (0., 1., 0.), (1., 0., 0.))
        first, second = compile_registered_cracker_motion(data, identity, seed=7)
        repeat = compile_registered_cracker_motion(data, identity, seed=7)
        rotated_first = compile_registered_cracker_motion(data, rotated, seed=7)[0]
        self.assertEqual((first, second), repeat)
        self.assertEqual([len(emitter.particles) for emitter in repeat], [30, 10])
        self.assertAlmostEqual(first.tint[2], 253 / 255)
        self.assertEqual(second.tint, (1., 1., 1., 1.))
        self.assertTrue(all(450 <= particle.lifetime_ticks < 550 for particle in first.particles))
        self.assertTrue(all(330 <= particle.lifetime_ticks < 430 for particle in second.particles))
        self.assertGreater(first.particles[0].samples[1].position[2], .2)
        self.assertAlmostEqual(first.particles[0].samples[1].position[2],
                               rotated_first.particles[0].samples[1].position[0])
        pack_into("<I", data, 0x1D0 + 0x1880 + 0x40 + 0x10 + 0xC, 7)
        with self.assertRaisesRegex(ValueError, "curve interpolation"):
            compile_registered_cracker_motion(data, identity, seed=7)

    def test_rejects_truncation_nonfinite_and_unknown_curve_channel(self):
        original = _effect()
        truncated = original[:-1]
        pack_into("<I", truncated, 8, len(truncated))
        with self.assertRaisesRegex(ValueError, "resource table"):
            read_registered_cracker(truncated)
        corrupted = original.copy()
        pack_into("<f", corrupted, 0x1D0 + 0x448, float("nan"))
        with self.assertRaisesRegex(ValueError, "non-finite"):
            read_registered_cracker(corrupted)
        corrupted = original.copy()
        pack_into("<I", corrupted, 0x1D0 + 0x1880 + 0xC, 0x306)
        with self.assertRaisesRegex(ValueError, "curve"):
            read_registered_cracker(corrupted)
        corrupted = original.copy()
        pack_into("<I", corrupted, 0x1D0 + 0x5B4, 1)
        with self.assertRaisesRegex(ValueError, "texture animation"):
            read_registered_cracker(corrupted)


if __name__ == "__main__":
    unittest.main()
