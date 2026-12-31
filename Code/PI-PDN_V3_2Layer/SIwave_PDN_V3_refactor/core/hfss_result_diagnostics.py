"""Read native HFSS evidence without changing projects, models or solver options."""
import hashlib
import json
import math
from pathlib import Path
import re


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def capture_stackup(edb):
    """Observe public pyedb layer properties; incomplete evidence stays explicit."""
    report = {'status': 'observed', 'layers': [], 'readErrors': [], 'dimensionUnit': 'm'}
    try:
        layers = edb.stackup.stackup_layers
    except Exception as exc:
        report.update(status='unavailable', readErrors=[{'error': str(exc)}])
        return report
    for name, layer in layers.items():
        item = {'name': str(name)}
        for field in ('type', 'material', 'fill_material', 'thickness', 'lower_elevation', 'upper_elevation',
                      'roughness_enabled'):
            try:
                value = getattr(layer, field)
                if field in {'thickness', 'lower_elevation', 'upper_elevation'}:
                    value = float(value)
                    if not math.isfinite(value):
                        raise ValueError('Nonfinite dimension')
                elif field == 'roughness_enabled':
                    value = bool(value)
                else:
                    value = str(value)
                item[field] = value
            except Exception as exc:
                report['readErrors'].append({'layer': str(name), 'field': field, 'error': str(exc)})
        report['layers'].append(item)
    if report['readErrors'] or not report['layers']:
        report['status'] = 'partial'
    return report


def warning_location(message, *, cutout_bounds=None, recorded_pins=()):
    """Decode explicit solver coordinates; proximity never assigns a net."""
    match = re.search(r'\(\s*([+\-\d.eE]+)\s*,\s*([+\-\d.eE]+)\s*\)\s*(mm|m)\b', message)
    if not match:
        return None
    try:
        xy = [float(match[1]), float(match[2])]
    except ValueError:
        return None
    if not all(math.isfinite(value) for value in xy):
        return None
    scale = .001 if match[3] == 'mm' else 1.
    xy = [value * scale for value in xy]
    node = re.search(r'\bnode\s+(\S+)', message, re.I)
    layer = re.search(r'\blayer\s+"([^"]+)"', message, re.I)
    location = {'xyMeters': xy, 'reportedUnit': match[3], 'node': node[1] if node else None,
                'layer': layer[1] if layer else None, 'netName': None,
                'meaning': 'Logged location and pin proximity only; electrical net/connectivity is not established'}
    if cutout_bounds is not None and len(cutout_bounds) == 4:
        x0, y0, x1, y1 = cutout_bounds
        inside = x0 <= xy[0] <= x1 and y0 <= xy[1] <= y1
        distance = (min(abs(xy[0]-x0), abs(xy[0]-x1), abs(xy[1]-y0), abs(xy[1]-y1))
                    if inside else math.hypot(max(x0-xy[0], 0, xy[0]-x1),
                                              max(y0-xy[1], 0, xy[1]-y1)))
        location.update(cutoutBoundsMeters=list(cutout_bounds),
                        insideCutoutBounds=inside, nearestBoundaryDistanceMeters=distance)
    nearby = []
    for pin in recorded_pins:
        position = pin.get('xyMeters', [])
        if (len(position) != 2 or not all(math.isfinite(v) for v in position)
                or (layer and layer[1] not in {pin.get('startLayer'), pin.get('stopLayer')})):
            continue
        nearby.append({**{k: pin.get(k) for k in ('component', 'pin', 'net', 'startLayer', 'stopLayer')},
                       'distanceMeters': math.hypot(position[0]-xy[0], position[1]-xy[1])})
    location['nearestRecordedPins'] = sorted(nearby, key=lambda pin: pin['distanceMeters'])[:3]
    return location


def read_adaptive_frequency_evidence(root):
    """Read successful native frequencies from folders with saved adaptive passes."""
    evidence = []
    for path in sorted(Path(root).rglob('SolverUsage_FS*.txt')):
        directory = path.parent
        if (not (directory / 'hf3d_solver.input').is_file()
                or not any(directory.glob('model.adp_*'))):
            continue
        try:
            data = path.read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError):
            continue
        if re.findall(r'^\s*Success[ \t]+(\d+)[ \t]*\r?$', data, re.M) != ['1']:
            continue
        fields = re.findall(r'^\s*Frequency[ \t]+([0-9.eE+-]+)[ \t]*\r?$', data, re.M)
        if len(fields) != 1:
            continue
        try:
            frequency = float(fields[0])
        except ValueError:
            continue
        if math.isfinite(frequency) and frequency > 0:
            evidence.append({'file': str(path), 'frequencyHz': frequency})
    return evidence


def collect_hfss_diagnostics(case_dir, *, vendor_models=None, native_models=None,
                             model_applications=(), cutout_bounds=None, port_binding=None):
    """Keep warnings distinct from completed-solver/convergence gates.

    Repeated messages are grouped by element and solve phase; every source
    line is retained. An unspecified warning frequency stays unspecified.
    """
    root = Path(case_dir)
    groups, recoveries, sources, errors, native_settings = {}, {}, [], [], []
    hfr_elements, mirrors = set(), {}
    vendor_models, native_models = vendor_models or {}, native_models or {}
    applications = {m['Component']: m for m in model_applications if m.get('Component')}
    pins = {}
    for name, model in native_models.items():
        for pin in model.get('pinGeometry', []):
            pins[(name, pin['pin'])] = {'component': name, **pin}
    for name, model in vendor_models.items():
        for pin in model.get('physicalPinGeometry', []):
            pins[(name, pin['pin'])] = {'component': name, **pin}
    for endpoint in (port_binding or {}).values():
        if isinstance(endpoint, dict) and isinstance(endpoint.get('binding'), dict):
            endpoint = endpoint['binding']
        if isinstance(endpoint, dict) and endpoint.get('component') and endpoint.get('pin') and endpoint.get('xy'):
            pins[(endpoint['component'], endpoint['pin'])] = {
                **endpoint, 'xyMeters': endpoint['xy']}

    def scan(text, path, channel='log'):
        phase = 'setup'
        for number, line in enumerate(text.splitlines(), 1):
            adaptive = re.search(r'Adaptive Pass\s+(\d+)\s*:', line, re.I)
            if adaptive:
                phase = 'adaptive_pass_' + adaptive[1]
            elif re.search(r'Interpolating (?:frequency )?sweep|Frequency Sweep\s*:', line, re.I):
                phase = 'frequency_sweep'
            evidence = {'path': str(path), 'channel': channel, 'line': number}
            if re.search(r'switch from Iterative Solver to Direct Solver', line, re.I):
                item = recoveries.setdefault(('iterative_direct_fallback', phase), {
                    'type': 'iterative_direct_fallback', 'solvePhase': phase,
                    'message': line.strip(), 'count': 0, 'occurrences': []})
                item['count'] += 1
                item['occurrences'].append(evidence)
                continue
            element = re.search(r"Embedded circuit element ['\"](.+?)['\"] has low compatibility", line, re.I)
            geometry = re.search(r'(?:warning\s+0?311\b|Healed self intersecting geometry)', line, re.I)
            disjoint = re.search(r'(?:warning\s+0?121\b|unexpected disjoint net)', line, re.I)
            if not element and not geometry and not re.search(r'\[warning\]|:\s*warning\s+\d+', line, re.I):
                continue
            kind = ('embedded_compatibility' if element else 'geometry_healing' if geometry
                    else 'disjoint_net' if disjoint else 'native_warning')
            identity = element[1] if element else ''
            component = identity.split(':', 1)[0]
            # SIwave stdout mirrors AEDT's HFR messages. HFR is the primary
            # count when present; keep mirrored lines as evidence separately.
            if element and channel != 'log' and identity in hfr_elements:
                item = mirrors.setdefault(identity, {'element': identity, 'count': 0, 'occurrences': []})
                item['count'] += 1
                item['occurrences'].append(evidence)
                continue
            if element and channel == 'log':
                hfr_elements.add(identity)
            message = re.sub(r'\s+\(\d\d?:\d\d:.*?\)\s*$', '', line.strip())
            item = groups.setdefault((kind, identity or message, phase), {
                'type': kind, 'element': identity, 'component': component, 'solvePhase': phase,
                'message': message, 'count': 0, 'occurrences': [],
                'warningFrequencyHz': None, 'nativeModelResponseVerified': False})
            item['count'] += 1
            item['occurrences'].append(evidence)
            if (geometry or disjoint) and 'location' not in item:
                item['location'] = warning_location(message, cutout_bounds=cutout_bounds,
                                                    recorded_pins=pins.values())
            if element and 'modelContext' not in item:
                model = vendor_models.get(component)
                native = native_models.get(component)
                item['modelContext'] = ({
                    'route': 'two_terminal_vendor_s2p',
                    **{k: model.get(k) for k in ('sourceS2P', 'sourceSha256', 'appliedS2P', 'appliedSha256',
                                                'capacitanceF', 'physicalPins', 'physicalPinGeometry')}}
                    if model else {'route': 'native_rlc' if native else 'unclassified', 'nativeModel': native})
                application = applications.get(component)
                if application:
                    item['modelContext']['frequencyEvidence'] = {
                        'sourceRangeHz': application.get('Model_Frequency_Range_Hz'),
                        'requestedRangeHz': application.get('Requested_Frequency_Range_Hz'),
                        'estimatedLowFrequencyData': bool(application.get('Below_Model_Minimum')),
                        'lowFrequencyExtension': application.get('Low_Frequency_Extension'),
                        'numericalValidationStatus': (application.get('Full_Band_Numerical_Validation') or {}).get('status'),
                        'nativeResponseVerified': False}

    for path in sorted(root.rglob('HFR*.log')):
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
            sources.append({'path': str(path), 'sha256': _sha(path), 'kind': 'hfss_log'})
            scan(text, path)
            frequencies = [float(v) * {'Hz': 1, 'kHz': 1e3, 'MHz': 1e6, 'GHz': 1e9}[u]
                           for v, u in re.findall(r'Basis Element #\s*\d+, Frequency:\s*([\d.eE+-]+)(GHz|MHz|kHz|Hz)', text)]
            native_settings.append({'log': str(path),
                                    'observedInterpolationFrequenciesHz': sorted(set(frequencies)),
                                    'frequencyMeaning': 'Logged interpolation basis points; saved Frequency alone is not proof of an adaptive solve'})
        except OSError as exc:
            errors.append({'path': str(path), 'error': str(exc)})
    # Geometry healing can exist only in the outer solver's stderr. Full
    # streams already saved by circuit diagnostics are read, never rewritten.
    for path in sorted(root.glob('solver-attempt-*-diagnostics.json')):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(data, dict):
                raise ValueError('Solver diagnostics must contain a JSON object')
            sources.append({'path': str(path), 'sha256': _sha(path), 'kind': 'solver_streams',
                            'attempt': data.get('attempt'), 'returncode': data.get('returncode')})
            for channel in ('stdout', 'stderr'):
                scan(str(data.get(channel, '') or ''), path, channel)
        except (OSError, ValueError) as exc:
            errors.append({'path': str(path), 'error': str(exc)})
    keys = ('AutoSetup', 'SliderType', 'Frequency', 'Refine', 'BroadbandFreqOption', 'EnhancedLowFreqAccuracy',
            'InterpUseSMatrix', 'MinFreqSMatrixOnlySolve', 'MaxDelta', 'MaxPasses')
    for path in sorted(root.rglob('HFR*.aedt')):
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
            block = re.search(r"\$begin 'Setup'\s*(.*?)\$end 'Setup'", text, re.S)
            fields = {k: re.findall(r'^\s*' + k + r'=(.+)$', block[1], re.M) for k in keys} if block else {}
            native_settings.append({'project': str(path), 'sha256': _sha(path),
                                    'savedSetupFields': {k: v for k, v in fields.items() if v},
                                    'readbackStatus': 'observed' if block else 'setup_block_unavailable'})
        except OSError as exc:
            errors.append({'path': str(path), 'error': str(exc)})
    warnings = list(groups.values())
    components = sorted({w['component'] for w in warnings if w['type'] == 'embedded_compatibility'})
    estimated = sorted(c for c in components if applications.get(c, {}).get('Below_Model_Minimum') is True)
    unextended = sorted(c for c in components if applications.get(c, {}).get('Below_Model_Minimum') is False)
    return {'schemaVersion': 2, 'sources': sources, 'warnings': warnings, 'mirroredWarnings': list(mirrors.values()),
            'recoveries': list(recoveries.values()), 'readErrors': errors, 'nativeSettings': native_settings,
            'summary': {'embeddedCompatibilityComponents': components,
                        'embeddedCompatibilityElementCount': len({w['element'] for w in warnings
                                                                  if w['type'] == 'embedded_compatibility'}),
                        'embeddedCompatibilityOccurrences': sum(w['count'] for w in warnings if w['type'] == 'embedded_compatibility'),
                        'geometryHealingOccurrences': sum(w['count'] for w in warnings if w['type'] == 'geometry_healing'),
                        'disjointNetOccurrences': sum(w['count'] for w in warnings if w['type'] == 'disjoint_net'),
                        'compatibilityWithEstimatedModels': estimated,
                        'compatibilityWithUnextendedModels': unextended,
                        'compatibilityFrequencyUnspecified': any(w['warningFrequencyHz'] is None
                                                                 for w in warnings if w['type'] == 'embedded_compatibility'),
                        'warningGroupCount': len(warnings)},
            'meaning': 'Warnings indicate unresolved accuracy questions, not proof that models were ignored or solve failed'}


def result_reliability(model_applications, diagnostics):
    reasons = []
    if any(m.get('Below_Model_Minimum') for m in model_applications):
        reasons.append('Estimated low-frequency S2P data used below supplied source range; see S2P_Model_Application')
    kinds = {w['type'] for w in diagnostics.get('warnings', [])}
    if 'embedded_compatibility' in kinds:
        count = diagnostics['summary']['embeddedCompatibilityElementCount']
        reasons.append(f'Native HFSS embedded circuit compatibility warnings for {count} elements; native component response remains unverified')
    if 'geometry_healing' in kinds:
        reasons.append('Native solver healed self-intersecting geometry; geometric accuracy impact remains unverified')
    if 'disjoint_net' in kinds:
        reasons.append('Native solver found disjoint net nodes; cutout-only origin and impact on the selected rail/return path are unverified; see node/layer/coordinates and Warning_Impact_Review')
    if 'native_warning' in kinds:
        reasons.append('Additional native solver warnings require review; see Native_Solver_Diagnostics')
    if diagnostics.get('readErrors'):
        reasons.append('Native solver diagnostic evidence could not be fully read')
    return {'Result_Reliability': 'Reduced' if reasons else 'Nominal',
            'Result_Reliability_Reason': '; '.join(reasons), 'Result_Reliability_Reasons': reasons}


def compact_native_warnings(diagnostics, *, case_index, ic, net, evidence_file):
    """One Runner warning per type/component; preserve phase details in evidence."""
    grouped = {}
    for warning in diagnostics['warnings']:
        key = (warning['type'], warning['component'])
        item = grouped.setdefault(key, {
            'type': 'hfss_' + warning['type'], 'caseIndex': case_index, 'ic': ic, 'net': net,
            'component': warning['component'], 'count': 0, 'solvePhases': [],
            'message': warning['message'], 'diagnosticsFile': str(evidence_file)})
        item['count'] += warning['count']
        if warning['solvePhase'] not in item['solvePhases']:
            item['solvePhases'].append(warning['solvePhase'])
        if warning.get('location') is not None:
            locations = item.setdefault('locations', [])
            if warning['location'] not in locations:
                locations.append(warning['location'])
    for error in diagnostics.get('readErrors', []):
        grouped[('diagnostic_read_error', error['path'])] = {
            'type': 'hfss_diagnostic_read_error', 'caseIndex': case_index, 'ic': ic, 'net': net,
            'message': error['error'], 'sourceFile': error['path'], 'diagnosticsFile': str(evidence_file)}
    return list(grouped.values())
