"""Established 4-layer SIW net/plane handling reused by the Region path.

These functions are copied without behavioral changes from legacy_pipeline.py;
the established 4+ layer entry points remain unchanged.
"""
from pathlib import Path
import re
from core.logger import Logger, LogLevel

def apply_selected_nets_to_siw_file(siw_path: Path, selected_nets, logger: Logger):
    if not siw_path or not siw_path.exists():
        return False
    nets = []
    seen = set()
    invalid_tokens = []
    valid_token = re.compile(r"^[A-Za-z0-9_\+\-\.\/:$]+$")
    for n in (selected_nets or []):
        name = str(n).strip()
        if not name:
            continue
        # SIW parser safety: reject net names that can break quoted token format.
        if any(ch in name for ch in ('"', '\n', '\r', '\t')):
            logger.log(f"[NET][WARNING] Skip invalid net token for SIW injection: {name!r}", level=LogLevel.WARNING)
            continue
        if not valid_token.match(name):
            invalid_tokens.append(name)
            continue
        k = name.upper()
        if k in seen:
            continue
        seen.add(k)
        nets.append(name)
    if invalid_tokens:
        logger.log(
            f"[NET][WARNING] Skip unsupported net token(s) for SIW injection: {invalid_tokens}",
            level=LogLevel.WARNING,
        )
    if not nets:
        return False

    try:
        text = siw_path.read_text(encoding="utf-8", errors="ignore")
    except Exception as e:
        logger.log(f"[NET][WARNING] Failed to read SIW for net injection: {e}", level=LogLevel.WARNING)
        return False

    def _replace_block(src, begin_token, end_token, payload_lines):
        lines = src.splitlines()
        begin_idx = -1
        end_idx = -1
        for i, line in enumerate(lines):
            if line.strip() == begin_token:
                begin_idx = i
                break
        if begin_idx >= 0:
            for j in range(begin_idx + 1, len(lines)):
                if lines[j].strip() == end_token:
                    end_idx = j
                    break
        if begin_idx < 0 or end_idx < 0 or end_idx <= begin_idx:
            return src, False
        new_lines = lines[: begin_idx + 1] + payload_lines + lines[end_idx:]
        out = "\n".join(new_lines)
        if src.endswith("\n"):
            out += "\n"
        return out, True

    def _extract_block(src, begin_token, end_token):
        lines = src.splitlines()
        begin_idx = next((i for i, line in enumerate(lines) if line.strip() == begin_token), -1)
        if begin_idx < 0:
            return []
        end_idx = next((j for j in range(begin_idx + 1, len(lines)) if lines[j].strip() == end_token), -1)
        if end_idx < 0:
            return []
        return lines[begin_idx + 1 : end_idx]

    quoted_payload = [f"\"{n}\"" for n in nets]
    counted_payload = [str(len(nets))] + quoted_payload

    new_text, ok_sim = _replace_block(
        text,
        "B_USER_SELECTED_NETS_FOR_SIMULATION",
        "E_USER_SELECTED_NETS_FOR_SIMULATION",
        counted_payload,
    )
    new_text, ok_cpl = _replace_block(
        new_text,
        "B_USER_SELECTED_NETS_FOR_COUPLING",
        "E_USER_SELECTED_NETS_FOR_COUPLING",
        counted_payload,
    )
    new_text, ok_mod = _replace_block(
        new_text,
        "B_SELECTED_NETS_MOD_GEN",
        "E_SELECTED_NETS_MOD_GEN",
        counted_payload,
    )

    if new_text == text:
        logger.log("[NET][WARNING] SIW selected-net block injection made no changes.", level=LogLevel.WARNING)
        return False

    try:
        siw_path.write_text(new_text, encoding="utf-8")
        verify = siw_path.read_text(encoding="utf-8", errors="ignore")
        sim_block = _extract_block(verify, "B_USER_SELECTED_NETS_FOR_SIMULATION", "E_USER_SELECTED_NETS_FOR_SIMULATION")
        mod_block = _extract_block(verify, "B_SELECTED_NETS_MOD_GEN", "E_SELECTED_NETS_MOD_GEN")
        logger.log(
            f"[NET] Injected selected nets into SIW: count={len(nets)}, blocks(sim/coupling/mod)=({ok_sim}/{ok_cpl}/{ok_mod}), "
            f"verify_sizes(sim={len(sim_block)}, mod={len(mod_block)})",
            level=LogLevel.INFO,
        )
        # Minimal verification: at least one net token must remain in simulation block.
        return any(line.strip().startswith('"') for line in sim_block)
    except Exception as e:
        logger.log(f"[NET][WARNING] Failed to write SIW net injection: {e}", level=LogLevel.WARNING)
        return False


def verify_selected_nets_block_in_siw(siw_path: Path):
    if not siw_path or not siw_path.exists():
        return {"ok": False, "reason": "siw_missing"}
    text = siw_path.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines()

    def _extract(begin_token, end_token):
        begin_idx = next((i for i, line in enumerate(lines) if line.strip() == begin_token), -1)
        if begin_idx < 0:
            return []
        end_idx = next((j for j in range(begin_idx + 1, len(lines)) if lines[j].strip() == end_token), -1)
        if end_idx < 0:
            return []
        return lines[begin_idx + 1 : end_idx]

    sim = _extract("B_USER_SELECTED_NETS_FOR_SIMULATION", "E_USER_SELECTED_NETS_FOR_SIMULATION")
    cpl = _extract("B_USER_SELECTED_NETS_FOR_COUPLING", "E_USER_SELECTED_NETS_FOR_COUPLING")
    mod = _extract("B_SELECTED_NETS_MOD_GEN", "E_SELECTED_NETS_MOD_GEN")
    sim_count = int(sim[0].strip()) if sim and sim[0].strip().isdigit() else None
    sim_tokens = [line.strip() for line in sim[1:] if line.strip().startswith('"') and line.strip().endswith('"')]
    return {
        "ok": bool(sim_tokens) and (sim_count is None or sim_count == len(sim_tokens)),
        "sim_size": len(sim),
        "cpl_size": len(cpl),
        "mod_size": len(mod),
        "sim_count": sim_count,
        "sim_tokens": len(sim_tokens),
    }


def relax_siw_plane_filters_for_pdn(siw_path: Path, conf_data: dict, logger: Logger):
    """
    Relax overly strict SIW plane filtering that can cancel SYZ solve with
    'no significant planes detected' on compact PDN regions.
    Configurable via:
      PDN.setup.syzPlaneFilter.ignore_small_planes (default: false)
      PDN.setup.syzPlaneFilter.min_plane_area_mm2 (default: 0.0)
      PDN.setup.syzPlaneFilter.min_plane_area_to_mesh_mm2 (default: 0.0)
      PDN.setup.syzPlaneFilter.min_dc_plane_area_to_mesh_mm2 (default: 0.0)
    """
    if not siw_path or not siw_path.exists():
        return False
    setup = (conf_data or {}).get("PDN", {}).get("setup", {})
    pf = setup.get("syzPlaneFilter", {}) if isinstance(setup, dict) else {}
    ignore_small_planes = 1 if bool(pf.get("ignore_small_planes", False)) else 0
    min_plane_area = float(pf.get("min_plane_area_mm2", 0.0))
    min_plane_mesh = float(pf.get("min_plane_area_to_mesh_mm2", 0.0))
    min_dc_plane_mesh = float(pf.get("min_dc_plane_area_to_mesh_mm2", 0.0))

    try:
        text = siw_path.read_text(encoding="utf-8", errors="ignore")
    except Exception as e:
        logger.log(f"[NET][WARNING] Failed to read SIW for plane-filter patch: {e}", level=LogLevel.WARNING)
        return False

    replacements = [
        (r"(?im)^(\s*IGNORE_PLANES_WITH_AREA_LESS_THAN_THRESOLD\s+).*$", rf"\g<1>{ignore_small_planes}"),
        (r"(?im)^(\s*MIN_PLANE_AREA\s+).*$", rf"\g<1>{min_plane_area:.12g}"),
        (r"(?im)^(\s*MIN_PLANE_AREA_TO_MESH\s+).*$", rf"\g<1>{min_plane_mesh:.12g}"),
        (r"(?im)^(\s*MIN_DC_PLANE_AREA_TO_MESH\s+).*$", rf"\g<1>{min_dc_plane_mesh:.12g}"),
    ]

    patched = text
    total_hits = 0
    for pattern, repl in replacements:
        patched, n = re.subn(pattern, repl, patched)
        total_hits += n

    if patched == text:
        logger.log("[NET][WARNING] Plane-filter patch made no SIW changes.", level=LogLevel.WARNING)
        return False

    try:
        siw_path.write_text(patched, encoding="utf-8")
        logger.log(
            "[NET] Relaxed SIW plane filters for PDN: "
            f"ignore_small_planes={ignore_small_planes}, min_plane_area={min_plane_area}, "
            f"min_plane_area_to_mesh={min_plane_mesh}, min_dc_plane_area_to_mesh={min_dc_plane_mesh}, "
            f"updated_tokens={total_hits}",
            level=LogLevel.INFO,
        )
        return True
    except Exception as e:
        logger.log(f"[NET][WARNING] Failed to write SIW plane-filter patch: {e}", level=LogLevel.WARNING)
        return False
