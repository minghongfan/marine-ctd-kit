# Exact `Decimal` Marine Unit Conversion Reference

All scientific unit conversions in `core/cell_lineage.py` execute exclusively with Python's `decimal.Decimal` inside a dedicated `localcontext(prec=28)`. Binary floating-point (`float`) arithmetic is never used, preventing IEEE-754 rounding artifacts such as `100.7 * 0.01 -> 1.0070000000000001` or `275.45 - 273.15 -> 2.3000000000000114`.

## 1. Built-In Marine Hydrography & Biogeochemistry Registry

### Pressure (`dbar`, `MPa`, `kPa`, `bar`, `hPa`, `Pa`)
Exact SI base definitions relative to `1 Pa`:

| Symbol | Exact Factor (Pa) | Oceanographic Example |
|---|---|---|
| `Pa` | `1` | Atmospheric / transducer baseline |
| `hPa` | `100` | Sea-level barometric pressure (`1013.25 hPa = 101325 Pa`) |
| `kPa` | `1000` | Shallow coastal gauge |
| `dbar` | `10000` | CTD sea pressure (`100.3 dbar = 1.003 MPa`) |
| `bar` | `100000` | Benthic housing rating |
| `MPa` | `1000000` | Abyssal / hadal CTD pressure (`40 MPa = 4000 dbar`) |

### Temperature (`degC` / `°C`, `K`, `degF` / `°F`)
- `K = degC + Decimal("273.15")`
- `degC = K - Decimal("273.15")`
- `degF = degC * Decimal("9") / Decimal("5") + Decimal("32")`
- `degC = (degF - Decimal("32")) * Decimal("5") / Decimal("9")`

### Mass Concentration (`g/L`, `mg/L`, `ug/L` / `µg/L`, `ng/L`)
Exact powers of 10 relative to `1 g/L` (chlorophyll-a, particulate organic carbon, dissolved O₂ mass concentration):
- `1 g/L = 1000 mg/L`
- `1 mg/L = 1000 ug/L`
- `1 ug/L = 1000 ng/L`

### Dissolved Oxygen Molar & Volumetric (`umol/L` / `µmol/L`, `mmol/m3`, `mmol/L`, `mL/L`)
- `1 umol/L = 1 mmol/m3` (exact `1:1` identity since `1 m^3 = 1000 L` and `1 mmol = 1000 umol`)
- `1 mmol/L = 1000 umol/L`
- `1 mL/L = Decimal("44.6596") umol/L` (ICES / Argo oceanographic STP molar volume of O₂)
- Cross-conversion with `mg/L` (`O₂` molar mass `Decimal("31.9988") g/mol`):
  - `1 umol/L O2 = Decimal("0.0319988") mg/L`
  - `1 mg/L O2 = Decimal("1000") / Decimal("31.9988") umol/L`

### Current Velocity (`m/s`, `cm/s`, `mm/s`, `kn`)
- `1 m/s = 100 cm/s = 1000 mm/s`
- `1 kn = Decimal("1852") / Decimal("3600") m/s` (exact international nautical mile per hour)

### Depth / Distance (`km`, `m`, `cm`, `mm`) & Conductivity (`S/m`, `mS/cm`, `uS/cm`)
- `1 km = 1000 m`, `1 m = 100 cm = 1000 mm`
- `1 S/m = 10 mS/cm = 10000 uS/cm`

## 2. Custom Exact Linear Rules (`a * x + b`)

Any column can declare an arbitrary exact linear calibration or unit transform in `scrub.json`:

```json
{
  "unit_conversions": {
    "pressure_dbar": {
      "from": "dbar",
      "to": "MPa",
      "target_column": "pressure_mpa"
    },
    "chl_raw_counts": {
      "from": "counts",
      "to": "ug/L",
      "target_column": "chlorophyll_ug_l",
      "linear": {
        "scale": "0.0121",
        "offset": "-0.5808"
      },
      "quantize": "0.0001"
    }
  }
}
```

## 3. Canonical Formatting & Rounding

- Terminating decimal conversions are emitted with full exact digits and no scientific notation (never `1E+2`).
- Non-terminating divisions (such as `degF -> degC` or `umol/L -> mL/L`) use `ROUND_HALF_EVEN` to the explicit `quantize` exponent if configured, or `0.000001` (6 decimal places) when an exact expansion exceeds 12 fractional digits.
- Negative zero (`-0`, `-0.0`) is normalized to `"0"`.
