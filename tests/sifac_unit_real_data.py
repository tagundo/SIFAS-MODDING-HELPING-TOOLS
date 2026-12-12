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
    """``(timeline, audio_lead, tempos, score_name, tempo_maps_agree, chart_tempo_map)`` of one song of the open song
    ZIP.

    The timing and the chart tempo map (``sifac_stage_unit_program.read_chart_tempo_map``, the map of the op 212 auto
    blink period) come from the first ``score_<song>_00_*_ch1.scd`` in name order, chart 00 as in research r20 C7.
    ``tempo_maps_agree`` says whether the chart channel 1 scores of every chart (``score_<song>_NN_*_ch1.scd``, the
    scores the engine reads; never the lyrics or the scene score, r20 C7) carry the same ppqn and tempo rows.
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
    charts = {}
    for name, data in source._arc(live["score.pac"], native).items():
        if re.fullmatch(rf"score_{song}_\d\d_.+_ch1\.scd", name):
            charts[name] = source._decompress(data, native) if data.startswith(b"cmp\0") else data
    name = sorted(name for name in charts if re.fullmatch(rf"score_{song}_00_.+_ch1\.scd", name))[0]
    lead, tempos = _read_score(charts[name])
    maps = {chart: unit.read_chart_tempo_map(data) for chart, data in charts.items()}
    return raw, lead, tempos, name, all(chart == maps[name] for chart in maps.values()), maps[name]


def scene_tempo_map(archive, song):
    """The tempo map of the song's scene channel 1 score in the ``chart_tempo_map`` shape: the map the engine does
    NOT use for the op 212 auto blink period (research r20 C7), for negative checks."""
    native = source.decoder_modules()[0]
    live = source._arc(archive.read(f"live/{song}/{song}.pac"), native)
    scenes = [data for name, data in source._arc(live["scene.pac"], native).items()
              if re.fullmatch(r"score_scene_\d{4}_\d\d_ch1\.scd", name)]
    if len(scenes) != 1:
        raise ValueError(f"Song {song} has no single scene channel 1 score.")
    data = source._decompress(scenes[0], native) if scenes[0].startswith(b"cmp\0") else scenes[0]
    return unit.read_chart_tempo_map(data)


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
