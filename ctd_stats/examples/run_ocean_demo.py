import sys; sys.dont_write_bytecode = True
"""End-to-end offline synthetic marine biogeochemistry CTD demo (CSV + SQLite + inspect/run/finalize/reverify/reproduce)."""

import csv
import json
import math
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import List, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from core.io_sqlite import atomic_write_json, atomic_write_text, make_temp_dir

RUN_CLI = SKILL_ROOT / "tools" / "run_ctd_stats.py"
REVERIFY_CLI = SKILL_ROOT / "tools" / "reverify_ctd.py"


def _exec(cmd: List[str]) -> Tuple[int, str, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(SKILL_ROOT))
    return proc.returncode, proc.stdout, proc.stderr


def main() -> int:
    tmp = make_temp_dir("ctd_ocean_demo_")
    try:
        app_dir = tmp / "app"
        inp = tmp / "input"
        work = app_dir / "work"
        out = app_dir / "output"
        for d in (app_dir / "environment", inp / "environment", work, out):
            d.mkdir(parents=True, exist_ok=True)

        # Write synthetic resources.yaml in Harbor location
        atomic_write_text(
            app_dir / "environment" / "resources.yaml",
            "cruise: R/V_Southern_Surveyor_CTD_2026\nregion: Pacific_Southern_Ocean\nsensors:\n  - SBE911plus\n  - Winkler_O2\n",
        )

        # Build synthetic SQLite cruise archive + CSV bottle cast fixture
        db_path = inp / "pacific_southern_cruise.sqlite"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """
            CREATE TABLE ctd_bottles (
                station_id TEXT,
                basin_code INTEGER,
                basin TEXT,
                depth_m REAL,
                oxygen_umol_kg REAL,
                winkler_o2_umol_kg REAL,
                salinity_psu REAL,
                theta_c REAL,
                nitrate_umol_kg REAL,
                chlorophyll_ug_l REAL,
                omega_arag REAL,
                hypoxic TEXT
            )
            """
        )
        csv_rows = []
        basins = [
            (1, "North_Pacific", 185.0, 34.18, 6.8, 25.0, 1.48),
            (2, "Southern_Ocean", 254.0, 34.71, 1.9, 28.5, 1.16),
            (3, "South_Pacific", 214.0, 35.12, 10.4, 17.5, 1.92),
        ]
        idx = 1
        for bcode, bname, o2_0, sal_0, t_0, no3_0, om_0 in basins:
            for k in range(14):
                depth = 40.0 + (k % 5) * 320.0
                w1 = math.sin(idx * 0.85)
                w2 = math.cos(idx * 1.25)
                o2 = round(o2_0 - 0.028 * depth + 10.2 * w1, 3)
                winkler = round(o2 + 1.8 + 0.9 * w2, 3)
                sal = round(sal_0 + 0.0002 * depth + 0.07 * w2, 4)
                theta = round(max(0.3, t_0 - 0.004 * depth + 0.7 * w1), 3)
                no3 = round(max(1.5, no3_0 + 0.012 * depth - 0.045 * (o2 - o2_0) + 1.1 * w2), 3)
                chl = round(max(0.04, 0.75 * math.exp(-depth / 400.0) * (1.0 + 0.4 * abs(w1))), 4)
                om = round(max(0.6, om_0 - 0.00045 * depth + 0.11 * w1), 3)
                hyp = "yes" if o2 < 165.0 else "no"
                rec = ("ST_%03d" % idx, bcode, bname, depth, o2, winkler, sal, theta, no3, chl, om, hyp)
                conn.execute("INSERT INTO ctd_bottles VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rec)
                csv_rows.append(
                    {
                        "station_id": rec[0],
                        "basin_code": str(rec[1]),
                        "basin": rec[2],
                        "depth_m": str(rec[3]),
                        "oxygen_umol_kg": "" if idx == 4 else str(rec[4]),
                        "winkler_o2_umol_kg": str(rec[5]),
                        "salinity_psu": str(rec[6]),
                        "theta_c": str(rec[7]),
                        "nitrate_umol_kg": str(rec[8]),
                        "chlorophyll_ug_l": str(rec[9]),
                        "omega_arag": str(rec[10]),
                        "hypoxic": rec[11],
                    }
                )
                idx += 1
        # Add one exact duplicate row in CSV to demonstrate duplicate retention + sensitivity
        csv_rows.append(dict(csv_rows[0]))
        conn.commit()
        conn.close()

        csv_path = inp / "ctd_bottles.csv"
        with open(str(csv_path), "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(csv_rows[0].keys()), lineterminator="\n")
            writer.writeheader()
            writer.writerows(csv_rows)

        atomic_write_text(
            inp / "task.md",
            "# Pacific & Southern Ocean CTD Hydrography Audit\nCompare dissolved oxygen across basins, verify Winkler calibration, and model oxygen vs nitrate and depth.\n",
        )
        atomic_write_json(
            inp / "case.json",
            {
                "case_id": "demo_pacific_southern_2026",
                "data_file": "pacific_southern_cruise.sqlite",
                "output_contract": {
                    "required_keys": ["case_id", "status", "primary_anova_p_value", "ols_r_squared"],
                },
            },
        )

        # Stage 1: inspect
        rc, out_txt, err_txt = _exec(
            [sys.executable, "-B", str(RUN_CLI), "inspect", "--input-dir", str(inp), "--work-dir", str(work), "--app-dir", str(app_dir)]
        )
        assert rc == 0, "inspect failed: %s" % err_txt
        print("=== STAGE 1: INSPECT ===\n" + out_txt.strip())

        # Stage 2: write explicit plan querying SQLite read-only
        plan_path = work / "plan.json"
        atomic_write_json(
            plan_path,
            {
                "case_id": "demo_pacific_southern_2026",
                "source": str(db_path),
                "sql_query": "SELECT * FROM ctd_bottles ORDER BY station_id",
                "column_roles": {"basin_code": "categorical"},
                "derive": [
                    {"name": "depth_zone", "kind": "bins", "source": "depth_m", "edges": [0, 250, 1000, 5000], "labels": ["epipelagic", "mesopelagic", "bathypelagic"]},
                ],
                "questions": [
                    {"id": "q1_o2_basins", "title": "O2 across integer-coded ocean basins", "method": "auto", "outcome": "oxygen_umol_kg", "group": "basin_code"},
                    {"id": "q2_winkler_pair", "title": "Winkler vs CTD O2 paired calibration", "method": "paired_t", "col_a": "winkler_o2_umol_kg", "col_b": "oxygen_umol_kg"},
                    {"id": "q3_o2_ols", "title": "OLS/HC3 O2 on nitrate and depth", "method": "ols", "outcome": "oxygen_umol_kg", "predictors": ["nitrate_umol_kg", "depth_m"]},
                    {"id": "q4_hypoxia_chi", "title": "Basin vs Hypoxia contingency", "method": "chi_square", "row": "basin_code", "col": "hypoxic"},
                ],
            },
        )

        # Stage 3: build/run
        rc, out_txt, err_txt = _exec(
            [sys.executable, "-B", str(RUN_CLI), "run", "--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out), "--plan", str(plan_path)]
        )
        assert rc == 0, "run failed: %s" % err_txt
        print("=== STAGE 3: RUN ===\n" + out_txt.strip())

        # Stage 4: verify before finalize
        rc, out_txt, err_txt = _exec(
            [sys.executable, "-B", str(REVERIFY_CLI), "--input-dir", str(inp), "--output-dir", str(out), "--work-dir", str(work)]
        )
        assert rc == 0, "reverify failed: %s %s" % (out_txt, err_txt)

        # Replay generated reproduce.py
        rc, rep_txt, err_txt = _exec([sys.executable, "-B", str(out / "reproduce.py")])
        assert rc == 0, "reproduce.py failed: %s %s" % (rep_txt, err_txt)
        print("=== STAGE 4: REPRODUCE.PY ===\n" + rep_txt.strip())

        # Stage 5: finalize custom required keys
        ev = json.loads((out / "analysis_evidence.json").read_text(encoding="utf-8"))
        q_map = {q["id"]: q for q in ev["questions"]}
        vals_path = work / "contract_values.json"
        atomic_write_json(
            vals_path,
            {
                "case_id": "demo_pacific_southern_2026",
                "status": "completed",
                "primary_anova_p_value": q_map["q1_o2_basins"]["p_value"],
                "ols_r_squared": q_map["q3_o2_ols"]["r_squared"],
            },
        )
        rc, out_txt, err_txt = _exec(
            [sys.executable, "-B", str(RUN_CLI), "finalize", "--input-dir", str(inp), "--output-dir", str(out), "--finalize-values", str(vals_path)]
        )
        assert rc == 0, "finalize failed: %s" % err_txt
        print("=== STAGE 5: FINALIZE ===\n" + out_txt.strip())

        # Final independent verification
        rc, out_txt, err_txt = _exec(
            [sys.executable, "-B", str(REVERIFY_CLI), "--input-dir", str(inp), "--output-dir", str(out), "--work-dir", str(work)]
        )
        assert rc == 0, "post-finalize reverify failed: %s %s" % (out_txt, err_txt)
        print("=== FINAL REVERIFY: PASS ===")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
