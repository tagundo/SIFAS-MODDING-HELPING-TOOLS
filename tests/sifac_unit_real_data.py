"""Original-data inputs for the SIFAC unit stage command tests (song ZIP, stage PACs); everything is read-only.

Take names come from ``sifac_stage_source.read_motion_entries``, which keeps the archive's letter case. The archive
reader ``sifac_stage_source._arc`` folds member names to lower case, so take names taken from its keys never match
mixed-case clip names such as ``101_Lightbar`` and produced false ``take_not_available`` outcomes.
"""
import re

from webtools.core import sifac_stage_lighting, sifac_stage_source as source, sifac_stage_unit_program as unit
from webtools.core.sifac_stage_program import _read_score, _take_name

# The arcade's fresh default stage for Aqours and Saint Snow songs (research r13 stagepick S3, S10): st102.
DEFAULT_STAGE = "st102"
STAGES = tuple(f"st{number}" for number in range(101, 113))


def song_inputs(archive, song):
    """``(timeline, audio_lead, tempos, score_name, tempo_maps_agree)`` of one song of the open song ZIP.

    The timing comes from the first ``score_<song>_00_*_ch1.scd`` in name order; ``tempo_maps_agree`` says whether
    every channel 1 score of the song (charts, lyrics and scene score) carries the same tempo rows, the comparison of
    the research r11 verifier (vcensus tempo_inconsistent).
    """
    native = source.decoder_modules()[0]
    live = source._arc(archive.read(f"live/{song}/{song}.pac"), native)
    timeline = source._arc(live["timeline.pac"], native)
    raw = timeline.get(f"scene_stage_{song}_00.btlb")
    if raw is None:
        stages = [data for name, data in timeline.items() if name.startswith("scene_stage_")]
        if len(stages) != 1:
            raise ValueError(f"Song {song} has no single scene_stage timeline.")
        raw = stages[0]
    clocks = {}
    for member in ("score.pac", "scene.pac"):
        for name, data in source._arc(live[member], native).items() if member in live else ():
            if name.endswith("_ch1.scd"):
                clocks[name] = _read_score(source._decompress(data, native) if data.startswith(b"cmp\0") else data)
    name = sorted(name for name in clocks if re.fullmatch(rf"score_{song}_00_.+_ch1\.scd", name))[0]
    lead, tempos = clocks[name]
    return raw, lead, tempos, name, all(clock[1] == tempos for clock in clocks.values())


def stage_inputs(path):
    """``(cues, options, engine)`` of one stage PAC: the unit cues and keyword options of ``compile_unit_cues``.

    ``options`` holds the case-preserved ``take_names`` and ``laser_presets``; ``engine`` holds the stage group and
    the motion rows (``motion_entries``, ``anmt_takes``, ``take_fps``, ``take_end_frames``) for ``r13_options``.
    """
    cues = unit.read_stage_unit_cues(path)
    rows = source.read_motion_entries(path)
    takes = [row for row in rows if row["name"].casefold().endswith(".bmarc")]
    raw, _ = source._read_pac(path, None)
    native = source.decoder_modules()[0]
    controls = source._arc(source._arc(raw, native)["data.pac"], native)
    lasers = None
    if "laser_data.lsb" in controls:
        lasers = len(sifac_stage_lighting.parse_stage_laser_data(controls["laser_data.lsb"])["records"])
    options = {"take_names": [_take_name(row["name"]) for row in takes], "laser_presets": lasers}
    engine = {"stage_group": unit.stage_group(path.stem), "motion_entries": rows,
              "anmt_takes": [_take_name(row["name"]) for row in takes if "ANMT" in row["chunks"]],
              "take_fps": {_take_name(row["name"]): row["fps"] for row in takes if row["fps"] is not None},
              "take_end_frames": {_take_name(row["name"]): row["endFrame"] for row in takes
                                  if row["endFrame"] is not None}}
    return cues, options, engine


def r13_options(engine):
    """Every opt-in r13 rule of ``compile_unit_cues`` for a stage (``stage_inputs``)."""
    return {**engine, "rate": "engine_double", "clip_lookup": "engine", "kind3": "fade_driven",
            "sub_animation": "engine"}
