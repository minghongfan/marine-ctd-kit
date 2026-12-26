import sys; sys.dont_write_bytecode = True
"""Zero-box intake, 3-path resources.yaml discovery, and 4-scenario auto-classifier."""

import csv
import json
import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.contract import atomic_write_json, atomic_write_text, parse_output_contract
from core.prompt_engine import (
    balance_two_line_title,
    build_char_by_char_guide,
    build_locked_prompt,
    has_cjk,
)

try:
    import yaml  # type: ignore
    HAS_YAML = True
except ImportError:
    yaml = None  # type: ignore
    HAS_YAML = False

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    Image = None  # type: ignore
    HAS_PIL = False


CANONICAL_SCENARIOS = (
    "targeted_typo",
    "glossary_translate",
    "formula_fix",
    "long_title_and_delete",
)

ARTWORK_EXTS = (".png", ".jpg", ".jpeg", ".svg")


def _parse_yaml_scalar(raw: str) -> Any:
    s = raw.strip()
    if s == "" or s.lower() in ("null", "~", "none"):
        return None
    if s.lower() == "true":
        return True
    if s.lower() == "false":
        return False
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return s


def _minimal_stdlib_yaml_load(text: str) -> Dict[str, Any]:
    """Minimal indentation-aware stdlib YAML subset parser fallback."""
    root: Dict[str, Any] = {}
    stack: List[Tuple[int, Any]] = [(-1, root)]
    lines = text.splitlines()
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if stripped.startswith("- "):
            val = _parse_yaml_scalar(stripped[2:])
            if isinstance(parent, list):
                parent.append(val)
            continue
        if ":" in stripped:
            key, rest = stripped.split(":", 1)
            key = key.strip().strip('"').strip("'")
            rest = rest.strip()
            if rest == "":
                child: Dict[str, Any] = {}
                if isinstance(parent, dict):
                    parent[key] = child
                    stack.append((indent, child))
            else:
                if isinstance(parent, dict):
                    parent[key] = _parse_yaml_scalar(rest)
    return root


def load_yaml_safe(path: Path) -> Tuple[Dict[str, Any], Optional[str]]:
    """Load YAML via PyYAML if installed, else fallback stdlib subset parser."""
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return ({}, "Failed to read YAML {}: {}".format(str(path), str(exc)))
    if HAS_YAML:
        try:
            loaded = yaml.safe_load(content)
            return (loaded if isinstance(loaded, dict) else {}, None)
        except Exception as exc:
            return ({}, "Malformed YAML {}: {}".format(str(path), str(exc)))
    return (_minimal_stdlib_yaml_load(content), None)


def load_json_safe(path: Path) -> Tuple[Optional[Any], Optional[str]]:
    """Safely load JSON without crashing zero-box inspect."""
    try:
        return (json.loads(path.read_text(encoding="utf-8")), None)
    except Exception as exc:
        return (None, "Malformed JSON {}: {}".format(str(path), str(exc)))


def _read_png_dimensions(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", data[16:24])
        return (int(w), int(h))
    return None


def _read_jpeg_dimensions(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) < 4 or data[0:2] != b"\xff\xd8":
        return None
    idx = 2
    n = len(data)
    while idx + 4 < n:
        if data[idx] != 0xFF:
            idx += 1
            continue
        marker = data[idx + 1]
        idx += 2
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if idx + 2 > n:
            break
        seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if idx + 7 <= n:
                h, w = struct.unpack(">HH", data[idx + 3 : idx + 7])
                return (int(w), int(h))
            break
        idx += max(2, seg_len)
    return None


def _parse_svg_number(val: Optional[str]) -> Optional[float]:
    if not val:
        return None
    m = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)", str(val))
    return float(m.group(1)) if m else None


def _read_svg_dimensions(path: Path) -> Optional[Tuple[int, int]]:
    try:
        root = ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None
    w = _parse_svg_number(root.attrib.get("width"))
    h = _parse_svg_number(root.attrib.get("height"))
    if w and h:
        return (int(round(w)), int(round(h)))
    vb = root.attrib.get("viewBox") or root.attrib.get("viewbox")
    if vb:
        parts = re.split(r"[\s,]+", vb.strip())
        if len(parts) == 4:
            vw = _parse_svg_number(parts[2])
            vh = _parse_svg_number(parts[3])
            if vw and vh:
                return (int(round(vw)), int(round(vh)))
    return None


def inspect_image_geometry(artwork_path: Path) -> Dict[str, Any]:
    """Read image dimensions and aspect ratio using PIL or pure-stdlib header fallback."""
    ext = artwork_path.suffix.lower()
    width = 0
    height = 0
    fmt = ext.lstrip(".").upper()
    if ext == ".svg":
        dims = _read_svg_dimensions(artwork_path)
        if dims:
            width, height = dims
    else:
        if HAS_PIL:
            try:
                with Image.open(str(artwork_path)) as im:
                    width, height = im.size
                    fmt = str(im.format or fmt).upper()
            except Exception:
                width, height = 0, 0
        if width == 0 or height == 0:
            try:
                raw = artwork_path.read_bytes()
                dims = _read_png_dimensions(raw) if ext == ".png" else _read_jpeg_dimensions(raw)
                if dims:
                    width, height = dims
            except Exception:
                pass
    aspect_ratio = round(float(width) / float(height), 4) if (width > 0 and height > 0) else 1.0
    return {
        "path": str(artwork_path),
        "filename": artwork_path.name,
        "format": fmt,
        "is_svg": (ext == ".svg"),
        "width": width,
        "height": height,
        "aspect_ratio": aspect_ratio,
        "wide_banner": (aspect_ratio >= 1.8) if (width > 0 and height > 0) else False,
    }


def discover_resources_yaml(
    input_dir: Path,
    work_dir: Path,
    explicit_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Probe ALL 3 canonical resources.yaml paths plus workspace-relative equivalents."""
    candidates: List[Path] = []
    if explicit_path is not None:
        candidates.append(explicit_path)

    # Canonical 3 paths plus relative equivalents rooted at input_dir / parent / cwd
    root_guess = input_dir.parent
    rel_candidates = [
        Path("/app/environment/resources.yaml"),
        Path("/input/environment/resources.yaml"),
        Path("inbox/environment/resources.yaml"),
        work_dir.parent / "environment" / "resources.yaml",
        root_guess / "app" / "environment" / "resources.yaml",
        root_guess / "environment" / "resources.yaml",
        input_dir / "environment" / "resources.yaml",
        root_guess / "input" / "environment" / "resources.yaml",
        input_dir / "inbox" / "environment" / "resources.yaml",
        root_guess / "inbox" / "environment" / "resources.yaml",
        input_dir / "resources.yaml",
    ]
    seen: List[str] = []
    for cand in candidates + rel_candidates:
        key = str(cand)
        if key not in seen:
            seen.append(key)

    probed_paths: List[str] = []
    matched_path: Optional[Path] = None
    data: Dict[str, Any] = {}
    warning: Optional[str] = None

    for raw_str in seen:
        p = Path(raw_str)
        probed_paths.append(raw_str)
        try:
            if p.exists() and p.is_file() and not p.is_symlink():
                matched_path = p.resolve()
                data, warning = load_yaml_safe(matched_path)
                break
        except OSError:
            continue

    return {
        "matched_path": str(matched_path) if matched_path is not None else None,
        "probed_paths": probed_paths,
        "data": data,
        "warning": warning,
    }


def _find_optional_file(
    names: Sequence[str],
    search_dirs: Sequence[Path],
    explicit_path: Optional[Path] = None,
) -> Optional[Path]:
    if explicit_path is not None and explicit_path.exists() and explicit_path.is_file() and not explicit_path.is_symlink():
        return explicit_path.resolve()
    for d in search_dirs:
        if not d.exists() or not d.is_dir():
            continue
        for name in names:
            cand = d / name
            try:
                if cand.exists() and cand.is_file() and not cand.is_symlink():
                    return cand.resolve()
            except OSError:
                continue
    return None


_TERMS_CONTAINER_KEYS = (
    "terms",
    "glossary",
    "pairs",
    "mappings",
    "translations",
    "items",
    "entries",
    "labels",
    "sections",
)
_TERMS_META_KEYS = {
    "case_id",
    "scenario",
    "source_language",
    "target_language",
    "version",
    "schema",
    "description",
    "notes",
    "comment",
    "format",
    "metadata",
}
_ENTRY_SRC_KEYS = ("source", "before", "en", "original", "from", "src", "text")
_ENTRY_DST_KEYS = ("target", "after", "zh", "replacement", "to", "dst", "translation", "expected", "expected_text")


def _is_leaf_term_entry(obj: Dict[str, Any]) -> bool:
    """Return True when a dict represents a single structured term record rather than a section map."""
    if not obj:
        return False
    lower_map = {str(k).strip().lower(): v for k, v in obj.items()}
    has_src = any(k in lower_map and isinstance(lower_map[k], (str, int, float)) for k in _ENTRY_SRC_KEYS)
    has_dst = any(k in lower_map and isinstance(lower_map[k], (str, int, float)) for k in _ENTRY_DST_KEYS)
    is_del = str(lower_map.get("action", "")).strip().lower() == "delete" or bool(lower_map.get("delete", False))
    if not (has_src and (has_dst or is_del)) and not (has_dst and ("tag" in lower_map or "id" in lower_map)):
        return False
    # Reject if any recognized container/section holds nested lists or dicts
    for k, v in lower_map.items():
        if k in _TERMS_CONTAINER_KEYS and isinstance(v, (dict, list)):
            return False
    return True


def _walk_terms_node(node: Any, entries: List[Dict[str, Any]]) -> None:
    """Recursively collect standardized term entries from lists, flat maps, containers, or nested sections."""
    if isinstance(node, list):
        for item in node:
            if isinstance(item, dict):
                if _is_leaf_term_entry(item):
                    idx = len(entries) + 1
                    tag = str(item.get("tag") or item.get("id") or "T{}".format(idx))
                    src = ""
                    for sk in _ENTRY_SRC_KEYS:
                        if sk in item and item[sk] is not None and isinstance(item[sk], (str, int, float)):
                            src = str(item[sk])
                            break
                    dst = ""
                    for dk in _ENTRY_DST_KEYS:
                        if dk in item and item[dk] is not None and isinstance(item[dk], (str, int, float)):
                            dst = str(item[dk])
                            break
                    act = str(item.get("action") or ("delete" if dst == "" and item.get("delete") else "translate"))
                    entries.append(
                        {
                            "tag": tag,
                            "action": act,
                            "before": src,
                            "after": dst,
                            "expected_text": dst,
                        }
                    )
                else:
                    _walk_terms_node(item, entries)
            elif isinstance(item, (list, tuple)) and len(item) >= 2 and all(isinstance(x, (str, int, float)) for x in item[:2]):
                idx = len(entries) + 1
                src = str(item[0])
                dst = str(item[1])
                entries.append(
                    {
                        "tag": "T{}".format(idx),
                        "action": "translate",
                        "before": src,
                        "after": dst,
                        "expected_text": dst,
                    }
                )
        return

    if isinstance(node, dict):
        if _is_leaf_term_entry(node):
            _walk_terms_node([node], entries)
            return

        has_nested = any(isinstance(v, (dict, list)) for v in node.values())
        # Visit prioritized container keys first, then any remaining nested sections / flat pairs in order
        visited = set()
        ordered_keys: List[Any] = []
        for ck in _TERMS_CONTAINER_KEYS:
            for k in node.keys():
                if str(k).strip().lower() == ck and k not in visited:
                    ordered_keys.append(k)
                    visited.add(k)
        for k in node.keys():
            if k not in visited:
                ordered_keys.append(k)
                visited.add(k)

        for k in ordered_keys:
            v = node[k]
            kl = str(k).strip().lower()
            if isinstance(v, (dict, list)):
                if kl == "metadata":
                    continue
                _walk_terms_node(v, entries)
            elif isinstance(v, (str, int, float)):
                if has_nested and kl in _TERMS_META_KEYS:
                    continue
                idx = len(entries) + 1
                entries.append(
                    {
                        "tag": "T{}".format(idx),
                        "action": "translate",
                        "before": str(k),
                        "after": str(v),
                        "expected_text": str(v),
                    }
                )


def load_terms(path: Path) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Parse terms.json (flat, list, container, or recursive multi-section) or terms.csv into standardized label entries."""
    ext = path.suffix.lower()
    entries: List[Dict[str, Any]] = []
    if ext == ".json":
        loaded, err = load_json_safe(path)
        if err:
            return ([], err)
        _walk_terms_node(loaded, entries)
        return (entries, None)

    if ext == ".csv":
        try:
            with open(str(path), "r", encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh)
                for idx, row in enumerate(reader, start=1):
                    norm_row = {str(k).strip().lower(): str(v or "").strip() for k, v in row.items() if k is not None}
                    tag = norm_row.get("tag") or norm_row.get("id") or "T{}".format(idx)
                    src = norm_row.get("source") or norm_row.get("before") or norm_row.get("en") or norm_row.get("original") or ""
                    dst = norm_row.get("target") or norm_row.get("after") or norm_row.get("zh") or norm_row.get("replacement") or ""
                    act = norm_row.get("action") or "translate"
                    if src or dst:
                        entries.append(
                            {
                                "tag": tag,
                                "action": act,
                                "before": src,
                                "after": dst,
                                "expected_text": dst,
                            }
                        )
        except Exception as exc:
            return ([], "Failed to parse CSV {}: {}".format(str(path), str(exc)))
    return (entries, None)


_load_terms_file = load_terms


def _has_vision_tool_entry(items: Any) -> bool:
    """Return True if a declared tool/model collection includes any vision, VLM, OCR, or image reader."""
    vision_tokens = (
        "vision",
        "vlm",
        "ocr",
        "image",
        "visual",
        "multimodal",
        "read_image",
        "view_image",
        "edit_image",
        "tesseract",
        "easyocr",
        "paddleocr",
        "img_edit",
        "nano_banana",
        "dall-e",
        "imagen",
    )
    entries: List[str] = []
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                entries.append(json.dumps(item, ensure_ascii=False).lower())
            elif item is not None:
                entries.append(str(item).lower())
    elif isinstance(items, dict):
        for k, v in items.items():
            if v is False:
                continue
            entries.append((str(k) + " " + str(v)).lower())
    return any(any(tok in entry for tok in vision_tokens) for entry in entries)


def _detect_text_only(
    capability_scope: Dict[str, Any],
    resources_data: Dict[str, Any],
) -> bool:
    """Detect whether the execution environment is declared text_only; always returns explicit bool."""
    cap = capability_scope if isinstance(capability_scope, dict) else {}
    res = resources_data if isinstance(resources_data, dict) else {}

    # Explicit overrides first
    for src in (cap, res):
        if src.get("allow_text_only") is True or src.get("text_only") is True:
            return True
        if src.get("allow_text_only") is False or src.get("text_only") is False:
            return False
        if src.get("vision_available") is True or src.get("vision") is True:
            return False

    if str(cap.get("mode", "")).strip().lower() == "text_only":
        return True
    if cap.get("vision_available") is False:
        return True
    caps = cap.get("capabilities")
    if isinstance(caps, dict):
        if caps.get("image_edit") is False and caps.get("vision") is False:
            return True
        if bool(caps.get("text_only", False)) or bool(caps.get("allow_text_only", False)):
            return True
    if str(res.get("modality", "")).strip().lower() == "text_only":
        return True
    if res.get("vision") is False or res.get("vision_available") is False:
        return True
    env_caps = res.get("capabilities")
    if isinstance(env_caps, dict) and (
        bool(env_caps.get("text_only", False)) or bool(env_caps.get("allow_text_only", False))
    ):
        return True

    # Environment explicitly lists available tools/models with zero VLM/OCR/vision readers
    tool_collections: List[Any] = []
    for src in (cap, res):
        for key in ("tools", "available_tools", "models", "vision_tools"):
            val = src.get(key)
            if isinstance(val, (list, dict)) and len(val) > 0:
                tool_collections.append(val)
        for sub_key in ("environment", "capabilities"):
            sub = src.get(sub_key)
            if isinstance(sub, dict):
                for key in ("tools", "available_tools", "models"):
                    val = sub.get(key)
                    if isinstance(val, (list, dict)) and len(val) > 0:
                        tool_collections.append(val)

    if tool_collections:
        return not any(_has_vision_tool_entry(coll) for coll in tool_collections)
    return False


def _discover_artwork(input_dir: Path, case_data: Dict[str, Any]) -> Optional[Path]:
    """Find the primary marine figure PNG/JPG/SVG in input_dir."""
    for key in ("artwork", "input_image", "figure", "source_image", "image"):
        val = case_data.get(key)
        if isinstance(val, str) and val.strip():
            cand = input_dir / val.strip()
            if cand.exists() and cand.is_file() and not cand.is_symlink():
                return cand.resolve()

    if not input_dir.exists() or not input_dir.is_dir():
        return None
    found: List[Path] = []
    for entry in sorted(input_dir.iterdir(), key=lambda p: p.name.lower()):
        if entry.is_file() and not entry.is_symlink() and entry.suffix.lower() in ARTWORK_EXTS:
            if not entry.name.startswith("."):
                found.append(entry.resolve())
    if not found:
        return None
    # Prefer raster/SVG named figure/source/input/reef/ctd, else first sorted
    for entry in found:
        low = entry.name.lower()
        if any(tok in low for tok in ("figure", "source", "input", "reef", "ctd", "transect", "ocean")):
            return entry
    return found[0]


def _extract_labels_from_case_and_task(
    case_data: Dict[str, Any],
    terms_entries: List[Dict[str, Any]],
    task_text: str,
) -> List[Dict[str, Any]]:
    """Build unified label target list from case.json, terms, and task.md."""
    labels: List[Dict[str, Any]] = []
    raw_labels = case_data.get("labels") or case_data.get("edits") or []
    if isinstance(raw_labels, list):
        for idx, item in enumerate(raw_labels, start=1):
            if not isinstance(item, dict):
                continue
            tag = str(item.get("tag") or item.get("id") or "L{}".format(idx))
            action = str(item.get("action") or ("delete" if item.get("delete") or item.get("erase") else "replace"))
            before = str(item.get("before") or item.get("source") or item.get("original") or "")
            expected = str(
                item.get("expected_text")
                if "expected_text" in item
                else (item.get("after") if "after" in item else item.get("target", ""))
            )
            if action == "delete":
                expected = ""
            entry: Dict[str, Any] = {
                "tag": tag,
                "action": action,
                "before": before,
                "after": expected,
                "expected_text": expected,
                "must_erase": (action == "delete"),
            }
            if "bbox_hint" in item:
                entry["bbox_hint"] = item["bbox_hint"]
            labels.append(entry)

    # Append explicit deletions array from case.json if present
    raw_deletions = case_data.get("deletions") or []
    if isinstance(raw_deletions, list):
        start_idx = len(labels) + 1
        for offset, item in enumerate(raw_deletions):
            if isinstance(item, dict):
                tag = str(item.get("tag") or item.get("id") or "D{}".format(start_idx + offset))
                before = str(item.get("before") or item.get("text") or "")
            else:
                tag = "D{}".format(start_idx + offset)
                before = str(item)
            labels.append(
                {
                    "tag": tag,
                    "action": "delete",
                    "before": before,
                    "after": "",
                    "expected_text": "",
                    "must_erase": True,
                }
            )

    if not labels and terms_entries:
        labels.extend(terms_entries)

    # Lightweight regex extraction from task.md when structured labels were absent
    if not labels and task_text.strip():
        idx = 1
        for m in re.finditer(r"['\"]([^'\"]{2,120})['\"]\s*(?:->|\u2192|to)\s*['\"]([^'\"]{1,160})['\"]", task_text):
            labels.append(
                {
                    "tag": "L{}".format(idx),
                    "action": "replace",
                    "before": m.group(1),
                    "after": m.group(2),
                    "expected_text": m.group(2),
                    "must_erase": False,
                }
            )
            idx += 1
        for m in re.finditer(r"(?:delete|remove|erase)\s+['\"]([^'\"]{2,80})['\"]", task_text, flags=re.IGNORECASE):
            labels.append(
                {
                    "tag": "D{}".format(idx),
                    "action": "delete",
                    "before": m.group(1),
                    "after": "",
                    "expected_text": "",
                    "must_erase": True,
                }
            )
            idx += 1

    return labels


def _has_zh_translation_cue(text: str) -> bool:
    """Return True if text explicitly asks to translate figure labels into Chinese."""
    zh_translate_cues = (
        "\u8f6c\u4e2d\u6587",  # 转中文
        "\u8bd1\u4e3a\u4e2d\u6587",  # 译为中文
        "\u7ffb\u8bd1\u4e3a\u4e2d\u6587",  # 翻译为中文
        "\u4e2d\u6587\u8bcd\u8868",  # 中文词表
        "\u6309\u786e\u8ba4\u8bcd\u8868",  # 按确认词表
        "\u4e2d\u6587\u5316",  # 中文化
    )
    return any(cue in text for cue in zh_translate_cues)


def classify_scenario(
    case_data: Dict[str, Any],
    task_text: str,
    terms_entries: List[Dict[str, Any]],
    labels: List[Dict[str, Any]],
    artwork_info: Dict[str, Any],
) -> Tuple[str, str]:
    """Deterministically classify into one of the 4 canonical figure label scenarios."""
    explicit = str(case_data.get("scenario", "")).strip().lower()
    if explicit in CANONICAL_SCENARIOS:
        return (explicit, "Explicitly declared in case.json")

    title_text = str(case_data.get("title") or "")
    desc_text = str(case_data.get("description") or "")
    combined_raw = "\n".join([title_text, desc_text, task_text, json.dumps(labels, ensure_ascii=False)])
    combined_text = combined_raw.lower()
    src_lang = str(case_data.get("source_language", "")).strip().lower()
    tgt_lang = str(case_data.get("target_language", "")).strip().lower()

    zh_delete_cues = (
        "\u9608\u503c\u5220\u9664",  # 阈值删除
        "\u5220\u9664",  # 删除
        "\u64e6\u9664",  # 擦除
        "\u53bb\u9664",  # 去除
        "\u53bb\u6389",  # 去掉
    )
    zh_long_title_cues = (
        "\u957f\u6807\u9898",  # 长标题
        "\u4e24\u884c\u6807\u9898",  # 两行标题
        "\u6298\u884c",  # 折行
    )
    zh_formula_cues = (
        "\u516c\u5f0f",  # 公式
        "\u4e0a\u4e0b\u6807",  # 上下标
        "\u4e0b\u6807",  # 下标
        "\u4e0a\u6807",  # 上标
        "\u5316\u5b66\u5f0f",  # 化学式
        "\u7b26\u53f7\u4fee\u6b63",  # 符号修正
    )
    zh_bilingual_cues = (
        "\u8f6c\u4e2d\u6587",  # 转中文
        "\u8bd1\u4e3a\u4e2d\u6587",  # 译为中文
        "\u7ffb\u8bd1\u4e3a\u4e2d\u6587",  # 翻译为中文
        "\u4e2d\u6587\u8bcd\u8868",  # 中文词表
        "\u6309\u786e\u8ba4\u8bcd\u8868",  # 按确认词表
        "\u4e2d\u6587\u5316",  # 中文化
        "\u53cc\u8bed",  # 双语
    )

    has_delete = (
        any(item.get("action") == "delete" for item in labels)
        or bool(re.search(r"\b(delete|erase|remove|watermark|draft\s+stamp|obsolete\s+banner)\b", combined_text))
        or any(cue in combined_raw for cue in zh_delete_cues)
    )
    has_long_title = (
        any(
            item.get("action") == "title_wrap" or (item.get("action") == "replace" and len(str(item.get("expected_text", ""))) >= 45)
            for item in labels
        )
        or bool(re.search(r"\b(long\s+title|two[- ]line|2[- ]line|wrap\s+title)\b", combined_text))
        or any(cue in combined_raw for cue in zh_long_title_cues)
    )

    formula_markers = (
        "\u2082", "\u2083", "\u207b", "\u2079", "\u03a9", "\u03c9", "omega_arag", "pco2", "caco3",
        "hco3", "subscript", "superscript", "stoichiometry", "formula", "equation", "carbonate equilibrium",
    )
    has_explicit_formula = any(item.get("action") == "formula" for item in labels)
    has_formula = (
        has_explicit_formula
        or any(tok in combined_text for tok in formula_markers)
        or any(cue in combined_raw for cue in zh_formula_cues)
    )

    has_cjk_terms = any(has_cjk(str(item.get("expected_text", ""))) for item in terms_entries)
    has_zh_bilingual_cue = any(cue in combined_raw for cue in zh_bilingual_cues)
    has_bilingual = (
        len(terms_entries) > 0
        or has_cjk_terms
        or has_zh_bilingual_cue
        or (bool(src_lang) and bool(tgt_lang) and src_lang != tgt_lang)
        or any(has_cjk(str(item.get("expected_text", ""))) != has_cjk(str(item.get("before", ""))) for item in labels)
        or bool(re.search(r"\b(translate|translation|bilingual|glossary)\b", combined_text))
    )

    if has_bilingual:
        return ("glossary_translate", "Detected bilingual glossary terms or cross-language label translation")
    if has_explicit_formula:
        reason = "Detected explicit scientific/chemical formula edit"
        if artwork_info.get("wide_banner"):
            reason += " on wide-banner canvas (W/H >= 1.8)"
        return ("formula_fix", reason)
    if has_delete and (has_long_title or bool(re.search(r"\btitle\b", combined_text)) or ("\u6807\u9898" in combined_raw)):
        return ("long_title_and_delete", "Detected combined long title replacement and clean label deletion")
    if has_formula:
        reason = "Detected scientific/chemical formula symbols or subscripts"
        if artwork_info.get("wide_banner"):
            reason += " on wide-banner canvas (W/H >= 1.8)"
        return ("formula_fix", reason)
    if has_delete:
        return ("long_title_and_delete", "Detected label/watermark clean deletion workflow")
    if has_long_title:
        return ("long_title_and_delete", "Detected long two-line title wrap workflow")
    return ("targeted_typo", "Default localized typo/label correction in target language")


def _load_default_font_rules() -> Dict[str, Any]:
    default_path = Path(__file__).resolve().parent.parent / "manuals" / "font_rules_default.json"
    if default_path.exists():
        loaded, _ = load_json_safe(default_path)
        if isinstance(loaded, dict):
            return loaded
    return {
        "family": "DejaVu Sans",
        "preferred_families": ["DejaVu Sans", "Arial", "Liberation Sans"],
        "min_font_size_px": 11,
        "max_font_size_px": 42,
        "default_font_size_px": 18,
        "text_color": "#0B1F3A",
        "min_contrast_ratio": 3.0,
        "fallback_colors": ["#0B1F3A", "#111827", "#000000", "#FFFFFF"],
    }


def run_inspect(
    input_dir: Path,
    work_dir: Path,
    output_dir: Optional[Path] = None,
    explicit_resources: Optional[Path] = None,
    explicit_capability: Optional[Path] = None,
) -> Dict[str, Any]:
    """Execute zero-box intake and write inspect_digest.md, plan.starter.json, locked_prompt.txt."""
    work_dir.mkdir(parents=True, exist_ok=True)
    warnings: List[str] = []

    search_dirs = [
        input_dir,
        input_dir / "environment",
        input_dir.parent / "environment",
        Path("/app/environment"),
        Path("/input/environment"),
        Path("inbox/environment"),
        input_dir / "inbox" / "environment",
    ]

    # 1. Discover resources.yaml across all 3 canonical paths
    res_info = discover_resources_yaml(input_dir, work_dir, explicit_path=explicit_resources)
    if res_info.get("warning"):
        warnings.append(str(res_info["warning"]))
    resources_data = res_info.get("data", {})

    # 2. Discover case.json
    case_path = _find_optional_file(["case.json"], [input_dir])
    case_data: Dict[str, Any] = {}
    if case_path is not None:
        loaded_case, err = load_json_safe(case_path)
        if err:
            warnings.append(err)
        elif isinstance(loaded_case, dict):
            case_data = loaded_case

    # 3. Discover task.md
    task_path = _find_optional_file(["task.md", "TASK.md", "prompt.md"], [input_dir])
    task_text = ""
    if task_path is not None:
        try:
            task_text = task_path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            warnings.append("Could not read task.md: " + str(exc))

    # 4. Discover capability_scope.json
    cap_path = _find_optional_file(["capability_scope.json"], search_dirs, explicit_path=explicit_capability)
    cap_data: Dict[str, Any] = {}
    if cap_path is not None:
        loaded_cap, err = load_json_safe(cap_path)
        if err:
            warnings.append(err)
        elif isinstance(loaded_cap, dict):
            cap_data = loaded_cap

    # 5. Discover terms.json / terms.csv
    terms_path = _find_optional_file(["terms.json", "terms.csv", "glossary.json", "glossary.csv"], [input_dir])
    terms_entries: List[Dict[str, Any]] = []
    if terms_path is not None:
        terms_entries, err = _load_terms_file(terms_path)
        if err:
            warnings.append(err)

    # 6. Discover font_rules.json
    font_path = _find_optional_file(["font_rules.json"], search_dirs)
    font_rules = _load_default_font_rules()
    if font_path is not None:
        loaded_font, err = load_json_safe(font_path)
        if err:
            warnings.append(err)
        elif isinstance(loaded_font, dict):
            font_rules.update(loaded_font)

    # 7. Discover standalone output_contract.json if not embedded in case.json
    raw_contract = case_data.get("output_contract")
    contract_path = _find_optional_file(["output_contract.json"], [input_dir])
    if raw_contract is None and contract_path is not None:
        loaded_c, err = load_json_safe(contract_path)
        if err:
            warnings.append(err)
        elif isinstance(loaded_c, dict):
            raw_contract = loaded_c

    # 8. Discover artwork
    artwork_path = _discover_artwork(input_dir, case_data)
    if artwork_path is not None:
        artwork_info = inspect_image_geometry(artwork_path)
    else:
        artwork_info = {
            "path": None,
            "filename": None,
            "format": "UNKNOWN",
            "is_svg": False,
            "width": 0,
            "height": 0,
            "aspect_ratio": 1.0,
            "wide_banner": False,
        }
        warnings.append("NO_ARTWORK_DISCOVERED_IN_INPUT_DIR")

    # 9. Extract labels & classify scenario
    labels = _extract_labels_from_case_and_task(case_data, terms_entries, task_text)
    scenario, scenario_reason = classify_scenario(case_data, task_text, terms_entries, labels, artwork_info)

    # Enrich formula char guides and 2-line title wraps onto plan labels
    for item in labels:
        exp = str(item.get("expected_text", ""))
        if scenario == "formula_fix" and exp:
            item["char_guide"] = build_char_by_char_guide(exp)
        if scenario == "long_title_and_delete" and item.get("action") != "delete" and len(exp) >= 40:
            l1, l2 = balance_two_line_title(exp)
            item["line_wrap"] = [l1, l2] if l2 else [l1]

    combined_lang_raw = "\n".join([str(case_data.get("title") or ""), str(case_data.get("description") or ""), task_text])
    has_zh_target = (
        any(has_cjk(str(x.get("expected_text", ""))) for x in labels)
        or any(has_cjk(str(x.get("expected_text", ""))) for x in terms_entries)
        or _has_zh_translation_cue(combined_lang_raw)
    )
    explicit_target_lang = str(case_data.get("target_language") or "").strip()
    if explicit_target_lang:
        target_language = explicit_target_lang
    elif scenario == "glossary_translate" and has_zh_target:
        target_language = "zh"
    elif _has_zh_translation_cue(combined_lang_raw):
        target_language = "zh"
    else:
        target_language = "en"
    allow_text_only = bool(_detect_text_only(cap_data, resources_data))
    text_only = bool(allow_text_only)
    case_id = str(case_data.get("case_id") or input_dir.name or "figure_case")
    parsed_contract = parse_output_contract(raw_contract if isinstance(raw_contract, dict) else None, is_svg=bool(artwork_info.get("is_svg", False)))

    recommended_workflow: List[str] = ["inspect"]
    if not artwork_info.get("is_svg", False) and not text_only:
        recommended_workflow.append("grid (work-only reference; never send to model)")
        recommended_workflow.append("Full-Canvas Native Edit using locked_prompt.txt (default primary first pass)")
        recommended_workflow.append("audit-only (non-destructive scenario-adaptive pixel guard + diff/tiles/strips in work/)")
        recommended_workflow.append("Optional Localized Rescue (crop -> native edit -> composite) ONLY if 1-2 stubborn glyphs or tiny wide-banner formula defects persist after audit-only")
        recommended_workflow.append("repair-prompt (bounded 2-3 rounds) or tools/reef_pil_fix.py (1 residual ghost/typo)")
    elif text_only:
        recommended_workflow.append("text_only mode: record visual_verified=false + UNVERIFIABLE_BITMAP_OCR warning")
    else:
        recommended_workflow.append("editable SVG update + native <text> verification")
    recommended_workflow.append("finalize (single-pass atomic delivery to output/)")

    plan_ready = len(labels) > 0
    empty_plan_action = (
        "EMPTY_STARTER_PLAN: inspect original figure and task.md, write non-empty labels[] "
        "to /app/work/plan.json, then run reef_labels.py plan --plan /app/work/plan.json --work-dir /app/work"
    )

    plan: Dict[str, Any] = {
        "case_id": case_id,
        "scenario": scenario,
        "scenario_reason": scenario_reason,
        "target_language": target_language,
        "text_only": bool(text_only),
        "allow_text_only": bool(allow_text_only),
        "wide_banner_alert": bool(artwork_info.get("wide_banner", False)),
        "plan_ready": plan_ready,
        "artwork": artwork_info,
        "discovered_files": {
            "case_json": str(case_path) if case_path else None,
            "task_md": str(task_path) if task_path else None,
            "resources_yaml": res_info.get("matched_path"),
            "capability_scope": str(cap_path) if cap_path else None,
            "terms": str(terms_path) if terms_path else None,
            "font_rules": str(font_path) if font_path else None,
            "output_contract": str(contract_path) if contract_path else None,
        },
        "resources_probed_paths": res_info.get("probed_paths", []),
        "font_rules": font_rules,
        "output_contract": parsed_contract,
        "labels": labels,
        "recommended_workflow": recommended_workflow,
        "warnings": sorted(set(warnings)),
    }
    if not plan_ready:
        plan["action_required"] = empty_plan_action

    locked_prompt, prompt_warnings = build_locked_prompt(plan)
    if prompt_warnings:
        plan["warnings"] = sorted(set(plan["warnings"] + prompt_warnings))

    # Write deliverables strictly into work_dir (never output_dir)
    plan_path = work_dir / "plan.starter.json"
    prompt_path = work_dir / "locked_prompt.txt"
    digest_path = work_dir / "inspect_digest.md"

    atomic_write_json(plan_path, plan, work_dir)
    atomic_write_text(prompt_path, locked_prompt, work_dir)

    digest_lines: List[str] = [
        "# Zero-Box Figure Label Inspect Digest",
        "",
        "- **Case ID**: `{}`".format(case_id),
        "- **Scenario**: `{}` ({})".format(scenario, scenario_reason),
        "- **Target Language**: `{}`".format(target_language),
        "- **Execution Modality**: `{}`".format("text_only" if text_only else "vision_enabled"),
        "- **Artwork**: `{}` ({}x{}, W/H={:.2f}, wide_banner_alert={})".format(
            artwork_info.get("filename") or "NONE",
            artwork_info.get("width", 0),
            artwork_info.get("height", 0),
            float(artwork_info.get("aspect_ratio", 1.0)),
            str(bool(artwork_info.get("wide_banner", False))).lower(),
        ),
        "- **Resources YAML**: `{}`".format(res_info.get("matched_path") or "NOT_FOUND"),
        "- **Output Contract Mode**: `{}` (figure=`{}`, labels_check=`{}`)".format(
            parsed_contract.get("mode", "open"),
            parsed_contract.get("figure_filename"),
            parsed_contract.get("labels_check_filename"),
        ),
        "- **Planned Labels**: {} (`plan_ready={}`)".format(len(labels), str(plan_ready).lower()),
        "",
        "## Recommended Closed-Loop Workflow",
    ]
    if not plan_ready:
        digest_lines.append("- **ACTION REQUIRED**: `{}`".format(empty_plan_action))
        digest_lines.append("")
    for step_idx, step in enumerate(recommended_workflow, start=1):
        digest_lines.append("{}. {}".format(step_idx, step))
    digest_lines.append("")
    digest_lines.append("## Artifacts Written to Work Directory")
    digest_lines.append("- `{}`".format(str(digest_path)))
    digest_lines.append("- `{}`".format(str(plan_path)))
    digest_lines.append("- `{}`".format(str(prompt_path)))
    if plan["warnings"]:
        digest_lines.append("")
        digest_lines.append("## Advisories / Warnings")
        for w in plan["warnings"]:
            digest_lines.append("- `{}`".format(w))
    digest_lines.append("")

    atomic_write_text(digest_path, "\n".join(digest_lines), work_dir)

    inspect_summary: Dict[str, Any] = {
        "status": "inspected",
        "exit_code": 0,
        "case_id": case_id,
        "scenario": scenario,
        "target_language": target_language,
        "text_only": bool(text_only),
        "allow_text_only": bool(allow_text_only),
        "wide_banner_alert": bool(artwork_info.get("wide_banner", False)),
        "label_count": len(labels),
        "plan_ready": plan_ready,
        "resources_yaml": res_info.get("matched_path"),
        "work_artifacts": {
            "inspect_digest": str(digest_path),
            "plan_starter": str(plan_path),
            "locked_prompt": str(prompt_path),
        },
        "warnings": plan["warnings"],
        "output_dir_untouched": True,
    }
    if not plan_ready:
        inspect_summary["action_required"] = empty_plan_action
    return inspect_summary
