"""Make sifac_shader_table_st011.json for tests/test_sifac_shader_table.py.

The fixture holds the shader-table rows (webtools.core.sifac_shader_table.build_table) of the eight programs the
st011 "011_grandcastle" stage model uses, built with st011 as the only stage, and the decoded st011 MAD
(read_stage_mad). The full table of all 880 programs is about 29 MB; build it with
"python -m webtools.core.sifac_shader_table build".

usage, from the repository root with SIFAC_TOOLS_DIR set to the noesis-llsifac tools:
    python tests/fixtures/make_sifac_shader_table_st011.py SH_CUSTOM_PAC COMMON_SHADER_TEX_PAC ST011_PAC OUT_JSON
"""
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from webtools.core import sifac_shader_table as T  # noqa: E402

ST011_SHA256 = "8b105f8f7206e80c0ae8c38cb7bb1b81648e012c36113017eb05d08f58803f60"


def build(sh_custom, common_tex, st011):
    """The fixture object from the three original files (paths)."""
    sh_bytes, tex_bytes = sh_custom.read_bytes(), common_tex.read_bytes()
    for data, want, name in ((sh_bytes, T.SH_CUSTOM_SHA256, "sh_custom.pac"),
                             (tex_bytes, T.COMMON_SHADER_TEX_SHA256, "common_shader_tex.pac")):
        if hashlib.sha256(data).hexdigest() != want:
            raise ValueError("%s is not the original file (sha256 %s...)." % (name, want[:8]))
    mad = T.read_stage_mad(st011, expected_sha256=ST011_SHA256)
    inputs = T.stage_inputs(mad)
    table = T.build_table(sh_bytes, common_tex=tex_bytes, stages={"st011": inputs}, programs=inputs["programs"])
    return {"about": "sifac_shader_table rows of the programs used by st011.pac (sha256 %s), built from sh_custom.pac "
                     "and common_shader_tex.pac with st011 as the only stage, and the decoded st011 MAD. Made by "
                     "tests/fixtures/make_sifac_shader_table_st011.py." % ST011_SHA256,
            "table": table, "mad": mad}


def main(argv):
    sh_custom, common_tex, st011, out = (Path(a) for a in argv)
    fixture = build(sh_custom, common_tex, st011)
    with out.open("w", encoding="utf-8") as f:
        json.dump(fixture, f, indent=None, separators=(",", ":"), sort_keys=False,
                  default=lambda o: sorted(o) if isinstance(o, set) else str(o))
        f.write("\n")
    print(out, out.stat().st_size, "bytes,", len(fixture["table"]["programs"]), "programs,",
          len(fixture["mad"]["materials"]), "materials")


if __name__ == "__main__":
    main(sys.argv[1:])
