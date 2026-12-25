import sys; sys.dont_write_bytecode = True
"""End-to-end offline marine biogeochemistry demo for transect-svg-sync.

Synthesizes temporary Kuroshio & Mariana Trench CTD hydrographic SVGs, ROV/CTD
rosette/moored buoy icon SVGs, terms.csv, resources.yaml, and a synthetic PNG
backfill asset; executes the full closed loop:
  inspect -> sync -> compose -> inherit -> audit -> finalize
and removes all temporary directories before exit (0 leftover files).
"""

import io
import json
import secrets
import shutil
import struct
import tempfile
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import List, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.svg_compose import file_sha256
from tools.sync_transect import main as cli_main


def _run_cli(argv: List[str]) -> Tuple[int, str, str]:
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(err_buf):
        rc = cli_main(argv)
    return rc, out_buf.getvalue(), err_buf.getvalue()


def _make_minimal_png_bytes(width: int, height: int) -> bytes:
    """Create a valid minimal PNG binary in pure stdlib (for Path C backfill demo)."""
    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    # Minimal compressed scanline data (small valid 1x1-like payload only needed for header; keep tiny valid rows)
    row = b"\x00" + b"\x0b\x4f\x6c" * width
    idat = zlib.compress(row * height, level=1)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def run_demo() -> int:
    tmp = Path(tempfile.gettempdir()).resolve() / ("transect_demo_" + secrets.token_hex(6))
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        series_dir = tmp / "series"
        icons_dir = tmp / "icons"
        work_dir = tmp / "work"
        out_dir = tmp / "out"
        downstream_dir = tmp / "downstream"
        downstream_out = tmp / "downstream_out"
        assets_dir = tmp / "backfill_assets"
        res_dir = tmp / "inbox" / "environment"

        for d in (series_dir, icons_dir, work_dir, out_dir, downstream_dir, downstream_out, assets_dir, res_dir):
            d.mkdir(parents=True, exist_ok=True)

        # 1. Populate marine workspace assets
        (res_dir / "resources.yaml").write_text(
            "cruise:\n  id: KM-2026-08\n  region: Kuroshio-Mariana\n  vessels:\n    - R/V Hakuho Maru\n",
            encoding="utf-8",
        )
        (tmp / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "kuroshio-mariana-demo-01",
                    "output_contract": {
                        "mode": "strict_allowlist",
                        "allowed_files": [
                            "fig1_kuroshio_transect.svg",
                            "fig2_mariana_omz.svg",
                            "fig3_composed_transect.svg",
                        ],
                    },
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (tmp / "task.md").write_text(
            "# Kuroshio & Mariana Trench CTD Hydrography Figure Series\n\n"
            "Harmonize all hydrographic SVGs under a locked marine palette and export immutable style locks.\n",
            encoding="utf-8",
        )
        (tmp / "terms.csv").write_text(
            "source,target\n"
            "CTD,CTD-SBE911\n"
            "CTD-O2,Dissolved-O2-CTD\n"
            "Kuroshio,Kuroshio Extension\n"
            "OMZ,Oxygen Minimum Zone\n",
            encoding="utf-8",
        )

        # Icon SVGs
        (icons_dir / "ctd_rosette_icon.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<circle cx="16" cy="16" r="10" fill="teal" stroke="black" stroke-width="1.5"/>'
            '<rect x="13" y="8" width="6" height="16" fill="steelblue" stroke="black" stroke-width="1"/>'
            '</svg>\n',
            encoding="utf-8",
        )
        (icons_dir / "rov_icon.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<rect x="6" y="10" width="20" height="10" rx="2" fill="tomato" stroke="black" stroke-width="1.5"/>'
            '</svg>\n',
            encoding="utf-8",
        )
        (icons_dir / "moored_buoy_icon.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<polygon points="16,4 24,18 8,18" fill="orange" stroke="black" stroke-width="1.5"/>'
            '</svg>\n',
            encoding="utf-8",
        )

        # Series SVG 1: Kuroshio CTD Transect
        (series_dir / "kuroshio_raw.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 480" width="800" height="480">'
            '<style>'
            ':root { --omz: hsla(14, 72%, 52%, 0.6); --cur: rgb(11, 79, 108); }'
            '.canvas { fill: ghostwhite; }'
            '.omz-layer { fill: var(--omz); fill-opacity: 0.5; stroke: var(--omz); stroke-width: 1.4; }'
            '.profile { fill: none; stroke: var(--cur); stroke-width: 2.2; }'
            '</style>'
            '<rect class="canvas" data-role="background" x="0" y="0" width="800" height="480"/>'
            '<rect class="omz-layer" data-role="highlight" x="90" y="140" width="620" height="90"/>'
            '<path class="profile" d="M 90 120 L 280 190 L 520 260 L 710 310"/>'
            '<polygon data-role="land_benthic" points="90,420 90,340 350,380 710,400 710,420" fill="tan" stroke="darkslategray"/>'
            '<text x="90" y="36" font-size="16" font-weight="bold" fill="#000000">'
            '<tspan>Kuro</tspan><tspan>shio</tspan> <tspan>CTD</tspan><tspan>-O2</tspan> Transect'
            '</text>'
            '<g id="stn-k1" transform="translate(160, 96)">'
            '<text x="0" y="0" font-size="11" fill="#111111">Stn K1 Moored Buoy</text>'
            '</g>'
            '<g id="stn-k4" transform="translate(460, 96)">'
            '<text x="0" y="0" font-size="11" fill="#111111">Stn K4 CTD Cast</text>'
            '</g>'
            '<g id="stn-m8" transform="translate(650, 96)">'
            '<text x="0" y="0" font-size="11" fill="#111111">Stn M8 ROV Dive</text>'
            '</g>'
            '</svg>\n',
            encoding="utf-8",
        )

        # Series SVG 2: Mariana OMZ Profile
        (series_dir / "mariana_omz_raw.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 480" width="640" height="480">'
            '<rect data-role="background" x="0" y="0" width="640" height="480" fill="whitesmoke"/>'
            '<rect data-role="highlight" x="80" y="160" width="460" height="100" fill="rgba(217, 93, 57, 0.35)" stroke="firebrick"/>'
            '<polyline fill="none" stroke="navy" stroke-width="2" points="120,80 180,170 150,250 320,380"/>'
            '<text x="80" y="38" font-size="15" fill="black">Mariana Trench <tspan>OM</tspan><tspan>Z</tspan> Profile</text>'
            '<g id="stn-omz-1" transform="translate(150, 92)">'
            '<text x="0" y="0" font-size="11" fill="black">Deep CTD Cast</text>'
            '</g>'
            '</svg>\n',
            encoding="utf-8",
        )

        # Downstream figure for immutable inherit
        (downstream_dir / "trench_followup.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 420">'
            '<rect data-role="background" x="0" y="0" width="640" height="420" fill="#ffffff"/>'
            '<path d="M80 100 L540 280" fill="none" stroke="#ff00ff" stroke-width="2"/>'
            '<text x="80" y="40" font-size="14" fill="#222222">Supplemental Mariana Transect</text>'
            '<g id="ds-rov" transform="translate(220, 120)">'
            '<text x="0" y="0" font-size="11" fill="#222222">Abyssal ROV Survey</text>'
            '</g>'
            '</svg>\n',
            encoding="utf-8",
        )

        # Step 1: inspect
        rc, out_txt, _ = _run_cli(["inspect", "--root", str(tmp), "--work-dir", str(work_dir)])
        assert rc == 0
        ins_rep = json.loads(out_txt)
        assert len(ins_rep["series_svgs"]) >= 2 and len(ins_rep["icon_svgs"]) == 3
        assert len(ins_rep["resources_yaml"]) >= 1
        assert (work_dir / "series_digest.md").exists() and (work_dir / "series.starter.json").exists()

        # Step 2: Path A sync + emit immutable locks + Path C image requests
        sync_spec_path = work_dir / "sync_spec.json"
        sync_spec_path.write_text(
            json.dumps(
                {
                    "case_id": "kuroshio-mariana-demo-01",
                    "series_svgs": ["series/kuroshio_raw.svg", "series/mariana_omz_raw.svg"],
                    "icon_svgs": [
                        "icons/ctd_rosette_icon.svg",
                        "icons/rov_icon.svg",
                        "icons/moored_buoy_icon.svg",
                    ],
                    "terms_path": "terms.csv",
                    "icon_bindings": [
                        {"symbol_id": "icon-moored-buoy", "match_label": "Buoy", "size": 18},
                        {"symbol_id": "icon-ctd-rosette", "match_label": "CTD", "size": 18},
                        {"symbol_id": "icon-rov", "match_label": "ROV", "size": 18},
                    ],
                    "output_map": {
                        "series/kuroshio_raw.svg": "fig1_kuroshio_transect.svg",
                        "series/mariana_omz_raw.svg": "fig2_mariana_omz.svg",
                    },
                    "illustrated_slots": [
                        {
                            "slot_id": "mariana_vent_inset",
                            "title": "Mariana Hydrothermal Vent Chimney",
                            "width": 64,
                            "height": 48,
                            "expected_filename": "mariana_vent_inset.png",
                        }
                    ],
                    "output_contract": {
                        "mode": "strict_allowlist",
                        "allowed_files": [
                            "fig1_kuroshio_transect.svg",
                            "fig2_mariana_omz.svg",
                            "fig3_composed_transect.svg",
                        ],
                    },
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        rc, out_txt, _ = _run_cli(
            [
                "sync",
                "--root",
                str(tmp),
                "--spec",
                str(sync_spec_path),
                "--out-dir",
                str(out_dir),
                "--work-dir",
                str(work_dir),
                "--emit-locks",
            ]
        )
        assert rc == 0
        sync_rep = json.loads(out_txt)
        assert sync_rep["files_processed"] == 2
        assert (work_dir / "style_lock.json").exists()
        assert (work_dir / "symbol_registry.json").exists()
        assert (work_dir / "image_model_requests.json").exists()

        # Step 3: Path B deterministic compose (verify determinism across 2 runs)
        comp_spec = work_dir / "compose_spec.json"
        comp_spec.write_text(
            json.dumps(
                {
                    "case_id": "kuroshio-mariana-demo-01",
                    "title": "Kuroshio-Mariana Deep CTD Section",
                    "subtitle": "Synthesized Bathymetry & Dissolved Oxygen Minimum Zone",
                    "max_depth_m": 6000,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        rc_c1, _, _ = _run_cli(
            [
                "compose",
                "--root",
                str(tmp),
                "--spec",
                str(comp_spec),
                "--out",
                "fig3_composed_transect.svg",
                "--out-dir",
                str(out_dir),
                "--style-lock",
                str(work_dir / "style_lock.json"),
                "--symbol-registry",
                str(work_dir / "symbol_registry.json"),
            ]
        )
        assert rc_c1 == 0
        comp_hash_1 = file_sha256(out_dir / "fig3_composed_transect.svg")
        rc_c2, _, _ = _run_cli(
            [
                "compose",
                "--root",
                str(tmp),
                "--spec",
                str(comp_spec),
                "--out",
                "fig3_composed_transect.svg",
                "--out-dir",
                str(out_dir),
                "--style-lock",
                str(work_dir / "style_lock.json"),
                "--symbol-registry",
                str(work_dir / "symbol_registry.json"),
            ]
        )
        assert rc_c2 == 0
        assert file_sha256(out_dir / "fig3_composed_transect.svg") == comp_hash_1

        # Step 4: Immutable inherit on downstream figure
        ds_spec = work_dir / "downstream_spec.json"
        ds_spec.write_text(
            json.dumps(
                {
                    "case_id": "kuroshio-mariana-demo-01",
                    "series_svgs": ["downstream/trench_followup.svg"],
                    "icon_bindings": [{"symbol_id": "icon-rov", "match_label": "ROV", "size": 20}],
                    "required_counts": {"icon-rov": 1},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        rc_i, out_i, _ = _run_cli(
            [
                "inherit",
                "--root",
                str(tmp),
                "--spec",
                str(ds_spec),
                "--style-lock",
                str(work_dir / "style_lock.json"),
                "--symbol-registry",
                str(work_dir / "symbol_registry.json"),
                "--out-dir",
                str(downstream_out),
                "--strict-counts",
            ]
        )
        assert rc_i == 0
        inh_rep = json.loads(out_i)
        assert inh_rep["lock_files_immutable"] is True and inh_rep["required_counts_ok"] is True

        # Step 5: Path C backfill asset + full audit
        (assets_dir / "mariana_vent_inset.png").write_bytes(_make_minimal_png_bytes(64, 48))
        rc_a, out_a, _ = _run_cli(
            [
                "audit",
                "--root",
                str(tmp),
                "--target-dir",
                str(out_dir),
                "--spec",
                str(sync_spec_path),
                "--style-lock",
                str(work_dir / "style_lock.json"),
                "--symbol-registry",
                str(work_dir / "symbol_registry.json"),
                "--image-requests",
                str(work_dir / "image_model_requests.json"),
                "--assets-dir",
                str(assets_dir),
                "--strict-collisions",
            ]
        )
        assert rc_a == 0
        aud_rep = json.loads(out_a)
        assert aud_rep["all_paint_clean"] is True
        assert aud_rep["total_label_collisions"] == 0
        assert aud_rep["backfill_audit"]["ok"] is True
        assert aud_rep["contract_valid"] is True

        # Step 6: Finalize
        fin_vals = work_dir / "contract_values.json"
        fin_vals.write_text(
            json.dumps(
                {
                    "case_id": "kuroshio-mariana-demo-01",
                    "status": "completed",
                    "outputs": [
                        "fig1_kuroshio_transect.svg",
                        "fig2_mariana_omz.svg",
                        "fig3_composed_transect.svg",
                    ],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        rc_f, out_f, _ = _run_cli(
            [
                "finalize",
                "--root",
                str(tmp),
                "--out-dir",
                str(out_dir),
                "--work-dir",
                str(work_dir),
                "--spec",
                str(sync_spec_path),
                "--finalize-values",
                str(fin_vals),
            ]
        )
        assert rc_f == 0
        fin_rep = json.loads(out_f)
        assert fin_rep["contract_valid"] is True
        sys.stdout.write(
            "OCEAN DEMO PASSED: inspect -> sync -> compose -> inherit -> audit -> finalize "
            "(outputs={}, manifest_sha256={})\n".format(
                len(fin_rep["verified_outputs"]), fin_rep["manifest_sha256"][:12]
            )
        )
        return 0
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(run_demo())
