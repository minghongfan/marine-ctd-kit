import sys; sys.dont_write_bytecode = True
"""End-to-end offline marine biogeochemistry & CTD hydrography demonstration.

Synthesizes Pacific and Southern Ocean datasets inside an isolated temporary
directory, executes the complete closed loop (inspect -> craft -> verify ->
finalize), prints a factual summary, and cleans up all temporary files so zero
artifacts remain in the skill package or temp space.
"""

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.io_utils import atomic_write_json, atomic_write_text, cleanup_temp_dir, make_temp_dir

CRAFT_CLI = SKILL_ROOT / "tools" / "craft_ocean_fig.py"
CHECK_CLI = SKILL_ROOT / "tools" / "check_ocean_fig.py"


def _synthesize_chlorophyll_csv(path: Path) -> None:
    """Write synthetic Pacific & Southern Ocean station chlorophyll-a observations."""
    rows = ["station,season,chlorophyll_a_mg_m3"]
    stations = [
        ("Kuroshio_St1", "Austral_Summer", [0.41, 0.44, 0.39, 0.46, 0.43, 0.42, 0.45, 0.40, 0.47, 0.43, 0.44, 0.41]),
        ("Kuroshio_St1", "Austral_Winter", [0.64, 0.68, 0.61, 0.70, 0.66, 0.65, 0.69, 0.63, 0.67, 0.65, 0.68, 0.62, 0.66]),
        ("Equatorial_St2", "Austral_Summer", [0.86, 0.91, 0.84, 0.93, 0.89, 0.87, 0.92, 0.85, 0.90, 0.88, 0.91, 0.86]),
        ("Equatorial_St2", "Austral_Winter", [1.14, 1.20, 1.11, 1.23, 1.17, 1.15, 1.19, 1.13, 1.21, 1.16, 1.18, 1.14, 1.17]),
        ("Subantarctic_St3", "Austral_Summer", [1.38, 1.44, 1.34, 1.48, 1.41, 1.39, 1.45, 1.36, 1.43, 1.40, 1.42, 1.37, 1.41, 1.43]),
        ("Subantarctic_St3", "Austral_Winter", [0.76, 0.81, 0.74, 0.83, 0.79, 0.77, 0.82, 0.75, 0.80, 0.78, 0.79, 0.76, 0.81]),
        ("Ross_Sea_St4", "Austral_Summer", [2.32, 2.41, 2.26, 2.46, 2.37, 2.34, 2.42, 2.29, 2.44, 2.35, 2.39, 2.31, 2.38, 2.40, 2.36]),
        ("Ross_Sea_St4", "Austral_Winter", [0.52, 0.56, 0.49, 0.58, 0.54, 0.53, 0.57, 0.51, 0.55, 0.54, 0.56, 0.50]),
    ]
    for st, season, vals in stations:
        for v in vals:
            rows.append("{},{},{:.3f}".format(st, season, v))
    atomic_write_text(path, "\n".join(rows) + "\n")


def _synthesize_ctd_profile_csv(path: Path) -> None:
    """Write synthetic Pacific & Southern Ocean CTD vertical oxygen profiles."""
    rows = ["depth_m,basin,dissolved_oxygen_umol_kg,temperature_c,salinity_psu"]
    depths = [10, 50, 100, 250, 500, 1000, 1500, 2000]
    pac_o2 = [215.0, 208.0, 182.0, 128.0, 62.0, 54.0, 96.0, 134.0]
    so_o2 = [312.0, 305.0, 276.0, 218.0, 192.0, 198.0, 212.0, 224.0]
    pac_t = [21.4, 19.2, 14.8, 10.1, 6.4, 3.8, 2.6, 2.0]
    so_t = [1.8, 1.4, 0.9, 1.6, 2.1, 1.9, 1.3, 0.8]
    for idx, d in enumerate(depths):
        for rep, delta in enumerate((-3.2, -1.1, 0.4, 1.8, 2.9)):
            rows.append("{},Pacific_Ocean,{:.2f},{:.2f},{:.2f}".format(d, pac_o2[idx] + delta, pac_t[idx] + delta * 0.04, 34.65 + idx * 0.02))
            rows.append("{},Southern_Ocean,{:.2f},{:.2f},{:.2f}".format(d, so_o2[idx] + delta * 0.9, so_t[idx] + delta * 0.03, 34.10 + idx * 0.06))
    atomic_write_text(path, "\n".join(rows) + "\n")


def _run_cmd(cmd: List[str]) -> Dict[str, Any]:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            "Command failed (rc={}): {}\nSTDOUT:\n{}\nSTDERR:\n{}".format(
                proc.returncode, " ".join(cmd), proc.stdout, proc.stderr
            )
        )
    return json.loads(proc.stdout)


def main() -> int:
    tmp = make_temp_dir("ocean_demo_")
    try:
        input_dir = tmp / "input"
        work_dir = tmp / "work"
        out_dir = tmp / "out"
        env_dir = input_dir / "environment"
        env_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)

        chl_csv = input_dir / "pacific_southern_chl.csv"
        ctd_csv = input_dir / "ctd_oxygen_profile.csv"
        _synthesize_chlorophyll_csv(chl_csv)
        _synthesize_ctd_profile_csv(ctd_csv)

        atomic_write_text(
            env_dir / "resources.yaml",
            "compute:\n  cpu_cores: 4\n  memory_gb: 8\ndatasets:\n  - pacific_southern_chl.csv\n  - ctd_oxygen_profile.csv\n",
        )
        atomic_write_text(
            input_dir / "task.md",
            "# Marine Biogeochemistry Figure Request\nProduce publication-grade Pacific & Southern Ocean figures with 95% CI error bars, Okabe-Ito colorblind-safe palette, zero-baseline bars, and raw-data SHA-256 verification.\n",
        )
        case_path = atomic_write_json(
            input_dir / "case.json",
            {
                "case_id": "DEMO-OCEAN-BIOGEOCHEM-01",
                "title": "Seasonal Surface Chlorophyll-a Across Pacific and Southern Ocean Stations",
                "output_contract": {
                    "mode": "open",
                    "mandatory_keys": ["case_id", "figure_title", "data_hash", "error_bar_metric"],
                    "summary_file": "contract_result.json",
                },
            },
        )

        # Step 1: Read-only inspect
        ins_res = _run_cmd([
            sys.executable, "-B", str(CRAFT_CLI), "inspect",
            "--input-dir", str(input_dir),
            "--work-dir", str(work_dir),
        ])

        # Step 2a: Craft grouped zero-baseline Chlorophyll-a bar figure with 95% CI & bilingual/English caption
        chl_spec = {
            "case_id": "DEMO-OCEAN-BIOGEOCHEM-01",
            "title": "Seasonal Surface Chlorophyll-a Across Pacific and Southern Ocean Stations",
            "chart_type": "bar",
            "x_col": "station",
            "y_col": "chlorophyll_a_mg_m3",
            "group_col": "season",
            "show_error_bars": True,
            "error_type": "CI95",
            "palette": "okabe_ito",
            "redundant_encoding": True,
            "direct_labels": True,
            "dpi": 300,
            "output_stem": "pacific_southern_chl_bar",
            "xlabel": "Hydrographic Station",
            "ylabel": "Chlorophyll-a (mg m-3)",
            "secondary_language": "IOC-English-Extended",
            "secondary_caption": "Extended archival note: replicate Niskin-bottle chlorophyll-a measurements across four Pacific and Southern Ocean transect stations plotted with zero baseline and 95% CI.",
        }
        chl_spec_path = atomic_write_json(work_dir / "chl_spec.json", chl_spec)
        craft_chl = _run_cmd([
            sys.executable, "-B", str(CRAFT_CLI), "craft",
            "--spec", str(chl_spec_path),
            "--data", str(chl_csv),
            "--out-dir", str(out_dir),
            "--case-json", str(case_path),
        ])

        # Step 2b: Craft CTD vertical dissolved oxygen depth profile (inverted depth axis)
        ctd_out = tmp / "out_ctd"
        ctd_spec = {
            "case_id": "DEMO-OCEAN-BIOGEOCHEM-01",
            "title": "CTD Vertical Dissolved Oxygen Profiles (Pacific vs Southern Ocean)",
            "chart_type": "profile",
            "x_col": "dissolved_oxygen_umol_kg",
            "y_col": "depth_m",
            "group_col": "basin",
            "invert_y": True,
            "show_error_bars": True,
            "error_type": "CI95",
            "palette": "okabe_ito",
            "redundant_encoding": True,
            "direct_labels": True,
            "dpi": 300,
            "output_stem": "ctd_oxygen_profile",
            "xlabel": "Dissolved Oxygen (umol kg-1)",
            "ylabel": "Depth (m)",
        }
        ctd_spec_path = atomic_write_json(work_dir / "ctd_spec.json", ctd_spec)
        craft_ctd = _run_cmd([
            sys.executable, "-B", str(CRAFT_CLI), "craft",
            "--spec", str(ctd_spec_path),
            "--data", str(ctd_csv),
            "--out-dir", str(ctd_out),
        ])

        # Step 3: Independent verification of both figures
        verify_chl_path = work_dir / "verify_chl.json"
        verify_chl = _run_cmd([
            sys.executable, "-B", str(CHECK_CLI),
            "--manifest", str(out_dir / "figure_manifest.json"),
            "--report-out", str(verify_chl_path),
        ])
        verify_ctd = _run_cmd([
            sys.executable, "-B", str(CHECK_CLI),
            "--manifest", str(ctd_out / "figure_manifest.json"),
        ])

        # Step 4: Harbor contract finalization
        fin_vals_path = atomic_write_json(
            work_dir / "contract_values.json",
            {
                "case_id": "DEMO-OCEAN-BIOGEOCHEM-01",
                "status": "completed",
                "figure_title": chl_spec["title"],
                "data_hash": craft_chl["data_hash"],
                "error_bar_metric": "CI95",
            },
        )
        fin_res = _run_cmd([
            sys.executable, "-B", str(CRAFT_CLI), "finalize",
            "--case-json", str(case_path),
            "--manifest", str(out_dir / "figure_manifest.json"),
            "--verify-report", str(verify_chl_path),
            "--finalize-values", str(fin_vals_path),
            "--out-dir", str(out_dir),
        ])

        demo_report = {
            "inspect_datasets_found": ins_res["datasets_found"],
            "inspect_resources_found": ins_res["resources_found"],
            "chl_bar_formats": craft_chl["formats"],
            "chl_bar_dpi": craft_chl["dpi"],
            "chl_bar_data_hash": craft_chl["data_hash"],
            "chl_bar_verified": verify_chl["passed"],
            "ctd_profile_formats": craft_ctd["formats"],
            "ctd_profile_verified": verify_ctd["passed"],
            "finalize_status": fin_res["status"],
            "finalize_contract_valid": fin_res["contract_valid"],
        }
        print(json.dumps(demo_report, indent=2, sort_keys=True))
        return 0 if (verify_chl["passed"] and verify_ctd["passed"] and fin_res["contract_valid"]) else 1
    finally:
        cleanup_temp_dir(tmp)


if __name__ == "__main__":
    raise SystemExit(main())
