# Palette Design & Accessibility Standards

## 1. Built-In Colorblind-Safe Palettes
All palettes in `core/color_audit.py` are curated for scientific publishing on clean light (`#FFFFFF`) backgrounds:

### Default Qualitative Palette: `okabe_ito` (Accessible Ordering)
| Index | Hex | Name | WCAG 2.1 vs `#FFFFFF` | CIE `L*` | Default Marker / Linestyle / Hatch |
| :--- | :--- | :--- | :---: | :---: | :--- |
| 0 | `#0072B2` | Okabe-Ito Blue | `5.19:1` | `46.0` | `o` / `-` / `""` |
| 1 | `#D55E00` | Okabe-Ito Vermillion | `3.87:1` | `54.2` | `s` / `--` / `///` |
| 2 | `#1A1A1A` | Abyssal Ink Black | `17.40:1` | `9.3` | `^` / `-.` / `...` |
| 3 | `#009E73` | Okabe-Ito Bluish Green | `3.42:1` | `57.7` | `D` / `:` / `\\\` |
| 4 | `#CC79A7` | Okabe-Ito Reddish Purple | `3.06:1` | `61.0` | `v` / `-` / `xxx` |
| 5 | `#B87D00` | Accessible Deep Amber | `3.52:1` | `56.9` | `P` / `--` / `+++` |
| 6 | `#2B7BBA` | Pelagic Sky Blue | `4.62:1` | `49.4` | `X` / `-.` / `---` |

Additional built-in palettes:
- `okabe_ito_classic`: full 8-color reference set (note: yellow `#F0E442`, orange `#E69F00`, and sky `#56B4E9` have `< 3.0` contrast on white unless paired with dark backgrounds or audited explicitly).
- `viridis`: perceptually uniform sequential palette for depth/concentration gradients.
- `cividis`: CVD-optimized blue-to-yellow sequential palette.
- `diverging_ocean`: blue-to-vermillion diverging palette centered on neutral gray for anomaly sections (e.g., sea-surface temperature or oxygen anomalies).

## 2. Quantitative Audit Thresholds (`core/color_audit.py`)
Every crafted and verified figure must pass all four checks:

1. **WCAG 2.1 Text Contrast**:
   - Normal text vs background `>= 4.5:1` (default `#1A1A1A` on `#FFFFFF` = `17.40:1`).
   - Large text vs background `>= 3.0:1`.
2. **WCAG 2.1 Graphical Contrast**:
   - Every graphical series color vs background `>= 3.0:1`.
3. **Color-Vision Deficiency (CVD) Perceptual Separation**:
   - Simulates `deuteranopia`, `protanopia`, and `tritanopia` in linear sRGB using Vienot (1999) / Machado (2009) severe dichromacy matrices.
   - Requires pairwise simulated CIE `Delta-E >= 14.0` across all three deficiencies.
   - Explicitly rejects red-green chromatic collapse (opposite `a*` signs where simulated deuteranopia chromatic distance `< 15.0`), rejecting unsafe pairs such as `#FF0000`/`#00FF00` and `#D62728`/`#2CA02C`.
4. **Monochrome / Grayscale Print Legibility**:
   - Measures pairwise CIE lightness separation `|Delta-L*|`.
   - If any pair has `|Delta-L*| < 5.0` without redundant visual encodings (`redundant_encoding: false`), the audit fails.
   - Enabling `redundant_encoding: true` (the default) pairs distinct markers (`o`, `s`, `^`, `D`, `v`, `P`), linestyles (`-`, `--`, `-.`, `:`), and bar hatches (`///`, `...`, `\\\`) so curves and bars remain unambiguously separable in black-and-white print.
