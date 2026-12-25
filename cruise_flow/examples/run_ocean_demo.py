import sys; sys.dont_write_bytecode = True
"""End-to-end 5-stage synthetic oceanographic expedition demo (CSV + TSV + SQLite)."""

import json
import sqlite3
import subprocess
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.io_safety import (
    atomic_write_json,
    atomic_write_text,
    cleanup_temp_dir,
    make_temp_dir,
)


def _create_expedition_dataset(input_dir: Path) -> None:
    """Synthesize station CSV + Niskin bottle chemistry TSV + CTD SQLite archive."""
    input_dir.mkdir(parents=True, exist_ok=True)
    env_dir = input_dir / "environment"
    env_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        env_dir / "resources.yaml",
        "vessel: R/V Pelagia\ncruise_leg: PAC-KURO-SO-2026\ncpu_limit: 4\n",
    )

    stations_csv = "\n".join([
        "station_id,ocean_basin,transect,latitude,longitude",
        "KURO-01,Kuroshio,KT-East,30.50,135.80",
        "KURO-02,Kuroshio,KT-East,31.40,136.50",
        "KURO-03,Kuroshio,KT-East,32.30,137.20",
        "KURO-04,Kuroshio,KT-West,29.90,134.90",
        "KURO-05,Kuroshio,KT-West,30.80,135.30",
        "NPAC-01,NorthPacific,P16N,41.20,-152.00",
        "NPAC-02,NorthPacific,P16N,42.60,-152.00",
        "NPAC-03,NorthPacific,P16N,44.00,-152.00",
        "NPAC-04,NorthPacific,P16N,45.40,-152.00",
        "NPAC-05,NorthPacific,P16N,46.80,-152.00",
        "SOCN-01,SouthernOcean,SR03,-53.50,141.20",
        "SOCN-02,SouthernOcean,SR03,-55.10,141.40",
        "SOCN-03,SouthernOcean,SR03,-56.80,141.60",
        "SOCN-04,SouthernOcean,SR03,-58.40,141.80",
        "SOCN-05,SouthernOcean,SR03,-60.00,142.00",
    ]) + "\n"
    (input_dir / "stations.csv").write_bytes(("\ufeff" + stations_csv).encode("utf-8"))

    # CTD SQLite sensor casts (1:1 per station).
    db_path = input_dir / "ctd_sensors.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE ctd_profiles ("
        "station_id TEXT PRIMARY KEY, "
        "ctd_temp_c REAL, "
        "ctd_salinity_psu REAL, "
        "mixed_layer_m REAL)"
    )
    ctd_data = [
        ("KURO-01", 21.8, 34.74, 38.0),
        ("KURO-02", 20.9, 34.69, 44.0),
        ("KURO-03", 19.7, 34.62, 51.0),
        ("KURO-04", 22.4, 34.79, 35.0),
        ("KURO-05", 21.1, 34.71, 41.0),
        ("NPAC-01", 11.4, 32.89, 72.0),
        ("NPAC-02", 10.5, 32.82, 79.0),
        ("NPAC-03", 9.6, 32.75, 85.0),
        ("NPAC-04", 8.8, 32.69, 91.0),
        ("NPAC-05", 7.9, 32.62, 98.0),
        ("SOCN-01", 3.4, 33.88, 128.0),
        ("SOCN-02", 2.5, 33.95, 139.0),
        ("SOCN-03", 1.7, 34.02, 148.0),
        ("SOCN-04", 0.9, 34.09, 157.0),
        ("SOCN-05", 0.1, 34.15, 166.0),
    ]
    conn.executemany("INSERT INTO ctd_profiles VALUES (?, ?, ?, ?)", ctd_data)
    conn.commit()
    conn.close()

    # Niskin bottle chemistry TSV (m:1 onto stations, includes true 0.0, sentinels, invalid numeric, dup, outlier).
    bottle_lines = [
        "bottle_id\tstation_id\tdepth_m\tdissolved_o2_umol\tnitrate_umol\tsilicate_umol",
        "N001\tKURO-01\t10\t204.5\t0.0\t1.4",
        "N002\tKURO-01\t150\t181.2\t7.8\t9.2",
        "N003\tKURO-02\t18\t208.9\t0.1\t1.7",
        "N004\tKURO-02\t165\t185.0\t8.6\t10.4",
        "N005\tKURO-03\t12\t213.4\t0.4\t2.1",
        "N006\tKURO-03\t140\t188.7\t-999\t11.6",
        "N007\tKURO-04\t22\t200.8\t0.0\t1.2",
        "N008\tKURO-04\t175\t177.5\t7.2\t8.8",
        "N009\tKURO-05\t15\t206.4\t0.3\t1.5",
        "N010\tKURO-05\t155\t183.1\t8.1\t9.9",
        "N011\tNPAC-01\t10\t265.2\t10.8\t18.5",
        "N012\tNPAC-01\t160\t226.4\t19.4\t34.2",
        "N013\tNPAC-02\t20\t271.0\t11.9\t20.1",
        "N014\tNPAC-02\t145\t230.8\tcal_err\t36.0",
        "N015\tNPAC-03\t14\t277.6\t13.2\t22.4",
        "N016\tNPAC-03\t170\t235.1\t22.1\t38.8",
        "N017\tNPAC-04\t24\t282.4\t14.1\t24.0",
        "N018\tNPAC-04\t150\t240.3\t23.6\t41.5",
        "N019\tNPAC-05\t12\t288.7\t15.3\t25.8",
        "N020\tNPAC-05\t180\t244.9\t24.8\t43.1",
        "N021\tSOCN-01\t10\t324.8\t25.9\t48.2",
        "N022\tSOCN-01\t155\t292.0\t30.4\t61.5",
        "N023\tSOCN-02\t18\t333.2\t27.4\t52.0",
        "N024\tSOCN-02\t165\t298.6\t31.9\t65.4",
        "N025\tSOCN-03\t15\t341.5\t28.8\t56.1",
        "N026\tSOCN-03\t145\t304.9\t33.1\t69.2",
        "N027\tSOCN-04\t22\t349.1\t29.7\t59.4",
        "N028\tSOCN-04\t175\t310.2\tBDL\t72.8",
        "N029\tSOCN-05\t10\t356.8\t30.9\t62.7",
        "N030\tSOCN-05\t150\t316.4\t34.6\t76.0",
        # Exact duplicate row:
        "N029\tSOCN-05\t10\t356.8\t30.9\t62.7",
        # Extreme oxygen sensor spike outlier:
        "N031\tKURO-02\t15\t610.0\t0.5\t1.9",
    ]
    (input_dir / "niskin_bottles.tsv").write_bytes(("\n".join(bottle_lines) + "\n").encode("utf-16"))

    atomic_write_json(
        input_dir / "case.json",
        {
            "case_id": "DEMO-PAC-KURO-SO-2026",
            "output_contract": {
                "mode": "strict",
                "allowed_files": ["cruise_summary.json", "cruise_report.md"],
                "required_files": ["cruise_summary.json", "cruise_report.md"],
                "mandatory_keys": ["case_id", "cleaned_data_sha256", "reg_slope", "twogroup_welch_p"],
            },
        },
    )
    atomic_write_text(
        input_dir / "task.md",
        "# R/V Pelagia Demo\nIntegrate stations CSV, Niskin bottle TSV, and CTD SQLite casts.\n",
    )


def _run_cmd(cmd: list, label: str) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            "Step %s failed (rc=%d):\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (label, proc.returncode, proc.stdout, proc.stderr)
        )
    return proc.stdout


def main() -> int:
    tmp_root = make_temp_dir("cmf_demo_")
    cli = SKILL_ROOT / "tools" / "cruise_flow.py"
    try:
        input_dir = tmp_root / "input"
        work_dir = tmp_root / "work"
        output_dir = tmp_root / "output"
        _create_expedition_dataset(input_dir)

        # Phase 0: Read-only inspect.
        inspect_out = _run_cmd(
            [sys.executable, "-B", str(cli), "inspect", "--input-dir", str(input_dir), "--work-dir", str(work_dir)],
            "inspect",
        )
        inspect_json = json.loads(inspect_out)
        assert inspect_json["tables_discovered"] == 3
        assert (work_dir / "flow_digest.md").exists()
        assert (work_dir / "flow.starter.json").exists()

        # Phase 1: Refine starter spec explicitly for oceanographic variables.
        spec = json.loads((work_dir / "flow.starter.json").read_text(encoding="utf-8"))
        spec["analysis"] = {
            "group_column": "ocean_basin",
            "outcome_column": "dissolved_o2_umol",
            "regression_predictors": ["ctd_temp_c", "depth_m"],
            "two_group_pair": ["Kuroshio", "SouthernOcean"],
            "correlation_pairs": [
                ["ctd_temp_c", "dissolved_o2_umol"],
                ["nitrate_umol", "dissolved_o2_umol"],
                ["silicate_umol", "dissolved_o2_umol"],
            ],
        }
        spec_path = work_dir / "flow_spec.json"
        atomic_write_json(spec_path, spec)

        # Phase 2: Build Stages 1-5.
        run_out = _run_cmd(
            [
                sys.executable, "-B", str(cli), "run",
                "--input-dir", str(input_dir),
                "--spec", str(spec_path),
                "--work-dir", str(work_dir),
                "--output-dir", str(output_dir),
            ],
            "run",
        )
        run_json = json.loads(run_out)
        assert run_json["stages"]["stage1_join_rows"] == 32
        assert run_json["stages"]["stage4_svg_count"] == 2
        assert run_json["output_contract_check"]["needs_agent_mapping"] is True

        # Phase 3: Independent 5-stage audit.
        audit_out = _run_cmd(
            [sys.executable, "-B", str(cli), "audit", "--work-dir", str(work_dir), "--output-dir", str(output_dir)],
            "audit",
        )
        audit_json = json.loads(audit_out)
        assert audit_json["passed"] is True

        # Phase 3b: Deterministic standalone replay via reproduce.py.
        repro_script = work_dir / "artifacts" / "reproduce.py"
        _run_cmd([sys.executable, "-B", str(repro_script)], "reproduce.py")

        # Phase 4: Strict contract convergence via finalize.
        reg = json.loads((work_dir / "artifacts" / "metrics_registry.json").read_text(encoding="utf-8"))
        contract_values_path = work_dir / "contract_values.json"
        atomic_write_json(
            contract_values_path,
            {
                "case_id": "DEMO-PAC-KURO-SO-2026",
                "cleaned_data_sha256": reg["cleaned_data_sha256"],
                "reg_slope": reg["metrics"]["reg_slope"]["value"],
                "twogroup_welch_p": reg["metrics"]["twogroup_welch_p"]["value"],
                "metrics_snapshot": {
                    "reg_r2": reg["metrics"]["reg_r2"]["formatted"],
                    "reg_slope_hc3_p": reg["metrics"]["reg_slope_p_hc3"]["formatted"],
                    "multigroup_kw_p": reg["metrics"]["multigroup_kw_p"]["formatted"],
                },
            },
        )
        fin_out = _run_cmd(
            [
                sys.executable, "-B", str(cli), "finalize",
                "--input-dir", str(input_dir),
                "--work-dir", str(work_dir),
                "--output-dir", str(output_dir),
                "--finalize-values", str(contract_values_path),
            ],
            "finalize",
        )
        fin_json = json.loads(fin_out)
        assert fin_json["status"] == "completed"
        assert fin_json["output_contract_check"]["contract_valid"] is True
        assert sorted(fin_json["written_files"]) == ["cruise_report.md", "cruise_summary.json"]

        print(
            "OCEAN DEMO OK: rows=%d metrics=%d svgs=%d pngs=%d audit=%d/%d contract=%s"
            % (
                run_json["stages"]["stage2_cleaned_rows"],
                run_json["stages"]["stage3_metrics_count"],
                run_json["stages"]["stage4_svg_count"],
                run_json["stages"]["stage4_png_count"],
                audit_json["passed_checks"],
                audit_json["total_checks"],
                fin_json["mode"],
            )
        )
        return 0
    finally:
        cleanup_temp_dir(tmp_root)


if __name__ == "__main__":
    raise SystemExit(main())
