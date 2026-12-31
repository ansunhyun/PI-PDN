"""Bounded observation of native logs; no result, ETA or convergence guesses."""
from datetime import datetime
from pathlib import Path
import re
import time


def read_native_timing(log_paths, process_timing):
    """Measure gaps between SIwave process boundaries and HFSS profiles."""
    starts, stops = [], []
    for path in log_paths:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        for label, timestamp in re.findall(
            r"(Start|Stop) Time:\s+(\d{1,2}/\d{1,2}/\d{4} \d{1,2}:\d{2}:\d{2})", text
        ):
            try:
                epoch = datetime.strptime(timestamp, "%m/%d/%Y %H:%M:%S").timestamp()
            except ValueError:
                continue
            (starts if label == "Start" else stops).append(epoch)
    if not starts or not stops:
        return {}
    started, returned = process_timing["startedEpoch"], process_timing["returnedEpoch"]
    first, last = min(starts), max(stops)
    # HFSS profile timestamps have one-second resolution.
    if not started - 1 <= first <= last <= returned:
        return {}
    return {
        "beforeHfssSeconds": round(max(0, first - started), 1),
        "hfssSpanSeconds": round(last - first, 1),
        "afterHfssSeconds": round(returned - last, 1),
    }


def read_native_progress(siw_path):
    log = Path(siw_path).with_suffix('.siwaveresults')/'0000'/'HFR0'/'HFR0.log'
    if not log.is_file():
        return {'stage': 'native_startup', 'meaning': 'No native HFR log yet'}
    with log.open('rb') as stream:
        stream.seek(max(0, log.stat().st_size-65536))
        lines = stream.read(65536).decode('utf-8', errors='replace').splitlines()
    result = {'stage': 'native_running', 'nativeLog': str(log),
              'nativeLogAgeSeconds': round(max(0, time.time()-log.stat().st_mtime),1),
              'meaning': 'Last logged stage; total groups and completion percentage are unknown'}
    for line in lines:
        if 'Initial Meshing : Time:' in line:
            result['stage'] = 'initial_mesh'
        adaptive = re.search(r'Adaptive Pass (\d+) : Adaptive',line)
        if adaptive:
            result.update(stage='adaptive_mesh', adaptivePass=int(adaptive[1]))
        group = re.search(r'(?:Distributed Solve Group|Frequency Group) #(\d+)',line)
        if group:
            result.update(stage='frequency_sweep', frequencyGroup=int(group[1]))
        frequency = re.search(r'Frequency - (.*?) :',line)
        if frequency:
            result['lastFrequency'] = frequency[1]
        basis = re.search(r'Basis Element #\s*(\d+).*?S Matrix Error\s*=\s*([\d.]+)%',line)
        if basis:
            result.update(lastBasisElement=int(basis[1]), lastReportedSMatrixErrorPercent=float(basis[2]))
        matrix = re.search(r'Matrix Solve :.*?Memory ([\d.]+) G.*?Cores: (\d+).*?Matrix size: (\d+)',line)
        if matrix:
            result.update(lastMatrixMemoryGB=float(matrix[1]), lastMatrixCores=int(matrix[2]),
                          lastMatrixSize=int(matrix[3]))
    return result


def read_native_profile(log_paths):
    """Extract HFSS profile events for diagnosis without summing parallel wall times."""
    events = []
    groups = set()
    adaptive_passes = set()
    current_group = None
    current_frequency = None
    basis_errors = []
    nonconverged_basis = 0
    completion_markers = 0
    previous_profile_time = None
    previous_profile_kind = None

    def duration_seconds(value):
        parts = [int(part) for part in value.split(':')]
        if len(parts) != 3:
            return None
        hours, minutes, seconds = parts
        return hours * 3600 + minutes * 60 + seconds

    for raw_path in log_paths:
        path = Path(raw_path)
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        current_group = current_frequency = None
        for line_number, line in enumerate(lines, 1):
            group = re.search(r'(?:Distributed Solve Group|Frequency Group) #(\d+)', line)
            if group:
                current_group = int(group[1])
                groups.add(current_group)
            adaptive = re.search(r'Adaptive Pass (\d+) : Adaptive', line)
            if adaptive:
                adaptive_passes.add(int(adaptive[1]))

            timestamp_match = re.search(
                r'\((\d{1,2}:\d{2}:\d{2} (?:AM|PM)\s+[A-Za-z]{3}\s+\d{1,2},\s+\d{4})\)\s*$', line
            )
            timestamp = timestamp_match[1] if timestamp_match else None
            timestamp_value = None
            if timestamp:
                try:
                    timestamp_value = datetime.strptime(timestamp, '%I:%M:%S %p %b %d, %Y')
                except ValueError:
                    timestamp_value = None
            profile_line = re.search(r'\[PROFILE\]\s*(.*?)\s*$', line)
            profile_detail = profile_line[1] if profile_line else ''
            frequency_match = re.search(r'Frequency - (.*?) :', line)
            line_frequency = frequency_match[1].strip() if frequency_match else None
            if line_frequency:
                current_frequency = line_frequency
            profile_kind = None
            if profile_detail:
                if profile_detail.startswith('Adaptive Passes converged'):
                    profile_kind = 'adaptive_converged'
                elif profile_detail.startswith('Adaptive Pass '):
                    profile_kind = 'adaptive_pass'
                elif profile_detail.startswith('Initial Meshing'):
                    profile_kind = 'initial_meshing'
                elif profile_detail.startswith('Frequency - '):
                    profile_kind = ('frequency' if re.search(
                        r'Elapsed time\s*:\s*\d{2,}:\d{2}:\d{2}', profile_detail) else 'frequency_started')
                elif re.search(r'(?:Real Time|Elapsed time)\s*:?\s*\d{2,}:\d{2}:\d{2}|Time:\s*\d{2,}:\d{2}:\d{2}', profile_detail):
                    profile_kind = profile_detail.split(' :', 1)[0].strip()
                elif profile_detail.startswith('Basis Element #'):
                    profile_kind = 'basis_element'

            def timeline_fields():
                nonlocal previous_profile_time, previous_profile_kind
                fields = {}
                if timestamp_value is not None:
                    if previous_profile_time is not None:
                        fields['secondsSincePreviousProfileEvent'] = max(
                            0, int((timestamp_value - previous_profile_time).total_seconds()))
                        fields['previousProfileEvent'] = previous_profile_kind
                    previous_profile_time = timestamp_value
                    previous_profile_kind = profile_kind
                return fields

            if group and '[PROFILE]' in line:
                events.append({'kind': 'frequency_group_started', 'group': current_group,
                               'timestamp': timestamp, **timeline_fields(),
                               'sourceLog': str(path), 'line': line_number})
            if profile_kind == 'initial_meshing':
                events.append({'kind': 'initial_meshing', 'group': current_group,
                               'timestamp': timestamp, **timeline_fields(),
                               'sourceLog': str(path), 'line': line_number})
            if profile_kind == 'frequency_started':
                # Native HFSS declares the group immediately after the
                # frequency start, including at the first point of a new group.
                next_group = (re.search(r'Distributed Solve Group #(\d+)', lines[line_number])
                              if line_number < len(lines) else None)
                events.append({'kind': 'frequency_started', 'frequency': line_frequency or current_frequency,
                               'group': int(next_group[1]) if next_group else current_group,
                               'timestamp': timestamp, **timeline_fields(),
                               'sourceLog': str(path), 'line': line_number})
            if 'Adaptive Passes converged' in line:
                completion_markers += 1
                events.append({'kind': 'adaptive_converged', 'adaptivePass': max(adaptive_passes) if adaptive_passes else None,
                               'timestamp': timestamp, **timeline_fields(),
                               'sourceLog': str(path), 'line': line_number})
                continue
            if profile_kind == 'adaptive_pass' and adaptive:
                events.append({'kind': 'adaptive_pass', 'adaptivePass': int(adaptive[1]),
                               'timestamp': timestamp, **timeline_fields(),
                               'sourceLog': str(path), 'line': line_number})

            basis = re.search(r'Basis Element #\s*(\d+).*?S Matrix Error\s*=\s*([\d.]+)%', line)
            if basis:
                error_percent = float(basis[2])
                basis_errors.append(error_percent)
                if 'not converged' in line.lower():
                    nonconverged_basis += 1
                events.append({'kind': 'basis_element', 'basisElement': int(basis[1]),
                               'group': current_group,
                               'frequency': (re.search(r'Frequency:\s*([^;,:]+)', line) or [None, current_frequency])[1],
                               'sMatrixErrorPercent': error_percent,
                               'secondaryCriterionConverged': 'not converged' not in line.lower(),
                               'timestamp': timestamp, **timeline_fields(),
                               'sourceLog': str(path), 'line': line_number})

            # Matrix sizing is often emitted on a native detail line separate
            # from the timed [PROFILE] event, so retain it even without a duration.
            if 'matrix solve' in line.lower() and not profile_line:
                matrix_size_match = re.search(r'Matrix size:\s*(\d+)', line)
                if matrix_size_match:
                    matrix_event = {'kind': 'matrix_solve_details', 'group': current_group,
                                    'frequency': current_frequency, 'matrixSize': int(matrix_size_match[1]),
                                    'timestamp': timestamp, 'sourceLog': str(path), 'line': line_number}
                    memory_match = re.search(r'Memory\s+([\d.]+)\s*G', line)
                    cores_match = re.search(r'Cores:\s*(\d+)', line)
                    tetrahedra_match = re.search(r'Tetrahedra:\s*(\d+)', line)
                    if memory_match:
                        matrix_event['memoryGB'] = float(memory_match[1])
                    if cores_match:
                        matrix_event['cores'] = int(cores_match[1])
                    if tetrahedra_match:
                        matrix_event['tetrahedra'] = int(tetrahedra_match[1])
                    events.append(matrix_event)

            profile = re.search(r'\[PROFILE\]\s*(.*?)\s*$', line)
            if not profile:
                continue
            detail = profile[1]
            duration_match = re.search(
                r'(?:Real Time|Elapsed time)\s*:?\s*(\d{2,}:\d{2}:\d{2})|Time:\s*(\d{2,}:\d{2}:\d{2})', detail)
            if not duration_match:
                continue
            kind = 'frequency' if detail.startswith('Frequency - ') else detail.split(' :', 1)[0].strip()
            event = {'kind': kind, 'frequency': line_frequency or current_frequency, 'group': current_group,
                     'reportedRealSeconds': duration_seconds(duration_match[1] or duration_match[2]),
                     'timestamp': timestamp, **timeline_fields(),
                     'sourceLog': str(path), 'line': line_number}
            cpu_match = re.search(r'CPU Time\s+(\d{2,}:\d{2}:\d{2})', detail)
            if cpu_match:
                event['reportedCpuSeconds'] = duration_seconds(cpu_match[1])
            memory = re.search(r'Memory\s+([\d.]+)\s*G', detail)
            if memory:
                event['memoryGB'] = float(memory[1])
            cores = re.search(r'Cores:\s*(\d+)', detail)
            if cores:
                event['cores'] = int(cores[1])
            matrix_size = re.search(r'Matrix size:\s*(\d+)', detail)
            if matrix_size:
                event['matrixSize'] = int(matrix_size[1])
            tetrahedra = re.search(r'Tetrahedra:\s*(\d+)', detail)
            if tetrahedra:
                event['tetrahedra'] = int(tetrahedra[1])
            events.append(event)

    categories = {}
    for event in events:
        seconds = event.get('reportedRealSeconds')
        if seconds is None:
            continue
        category = categories.setdefault(event['kind'], {'count': 0, 'reportedRealSecondsSum': 0,
                                                         'maxReportedRealSeconds': 0})
        category['count'] += 1
        category['reportedRealSecondsSum'] += seconds
        category['maxReportedRealSeconds'] = max(category['maxReportedRealSeconds'], seconds)

    group_summaries = {}
    for group in sorted(groups):
        group_events = [event for event in events if event.get('group') == group]
        profile_events = [event for event in group_events if event.get('reportedRealSeconds') is not None]
        frequency_started = [event for event in group_events if event.get('kind') == 'frequency_started']
        frequency_completed = [event for event in group_events if event.get('kind') == 'frequency']
        matrix_details = [event for event in group_events if event.get('kind') == 'matrix_solve_details']
        matrix_profile = [event for event in profile_events
                          if event.get('kind', '').strip().lower() == 'matrix solve']
        # Prefer untimed detail records when available to avoid counting the
        # matching timed profile line a second time.
        matrix_solves = matrix_details or matrix_profile
        basis_group = [event for event in group_events if event.get('kind') == 'basis_element']
        timestamps = []
        for event in group_events:
            stamp = event.get('timestamp')
            if not stamp:
                continue
            try:
                timestamps.append(datetime.strptime(stamp, '%I:%M:%S %p %b %d, %Y'))
            except ValueError:
                continue
        group_summary = {
            'group': group,
            'eventCount': len(group_events),
            'profileEventCount': len(profile_events),
            'frequencyStartedCount': len(frequency_started),
            'frequencyCompletedCount': len(frequency_completed),
            'frequenciesObserved': sorted({event['frequency'] for event in
                                           [*frequency_started, *frequency_completed]
                                           if event.get('frequency')}),
            'matrixSolveCount': len(matrix_solves),
            'matrixSizesObserved': sorted({event['matrixSize'] for event in matrix_solves
                                           if event.get('matrixSize') is not None}),
            'maximumMatrixSize': max((event['matrixSize'] for event in matrix_solves
                                      if event.get('matrixSize') is not None), default=None),
            'maximumMemoryGB': max((event['memoryGB'] for event in matrix_solves
                                    if event.get('memoryGB') is not None), default=None),
            'maximumTetrahedra': max((event['tetrahedra'] for event in matrix_solves
                                      if event.get('tetrahedra') is not None), default=None),
            'basisElementCount': len(basis_group),
            'basisElementMaxSMatrixErrorPercent': max(
                (event['sMatrixErrorPercent'] for event in basis_group), default=None),
            'basisElementSecondaryCriterionNotConvergedCount': sum(
                not event['secondaryCriterionConverged'] for event in basis_group),
            'secondaryCriterionFailures': [
                {'frequency': event['frequency'], 'sMatrixErrorPercent': event['sMatrixErrorPercent']}
                for event in basis_group if not event['secondaryCriterionConverged']
            ],
            'reportedProfileSecondsSum': sum(event['reportedRealSeconds'] for event in profile_events),
            'maximumReportedProfileEventSeconds': max(
                (event['reportedRealSeconds'] for event in profile_events), default=None),
        }
        if timestamps:
            group_summary['firstObservedTimestamp'] = min(timestamps).strftime('%Y-%m-%d %H:%M:%S')
            group_summary['lastObservedTimestamp'] = max(timestamps).strftime('%Y-%m-%d %H:%M:%S')
            group_summary['observedLogSpanSeconds'] = max(
                0, int((max(timestamps) - min(timestamps)).total_seconds()))
        group_summaries[group] = group_summary

    return {
        'schemaVersion': 2,
        'sourceLogs': [str(Path(p)) for p in log_paths],
        'eventCount': len(events),
        'frequencyGroupsObserved': sorted(groups),
        'frequencyGroupSummary': group_summaries,
        'adaptivePassesObserved': sorted(adaptive_passes),
        'adaptiveConvergenceMarkers': completion_markers,
        'basisElementErrorCount': len(basis_errors),
        'basisElementMaxSMatrixErrorPercent': max(basis_errors) if basis_errors else None,
        'basisElementSecondaryCriterionNotConvergedCount': nonconverged_basis,
        'reportedDurationSummary': categories,
        'events': events,
        'timingMeaning': ('Group timestamps describe the observed log span only. Per-event reported durations '
                          'and their sums are diagnostic work totals, not group or total wall time; frequency '
                          'groups can run in parallel.'),
    }
