"""Summarize recorded wall times without skipping any validation or solve."""
import ast
from collections import defaultdict
from datetime import datetime
import math
from pathlib import Path
import re


def profile_log(path):
    rows = Path(path).read_text(encoding='utf-8-sig', errors='replace').splitlines()
    times, workers, solves = [], defaultdict(list), []
    for line in rows:
        stamp = re.match(r'^(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d)', line)
        if stamp:
            times.append(datetime.strptime(stamp[1], '%Y/%m/%d %H:%M:%S'))
        worker = re.search(r'\[EDB_WORKER\]\[DONE\] operation=(\w+).*?elapsed_s=([\d.]+)', line)
        if worker:
            workers[worker[1]].append(float(worker[2]))
        if "'phase': 'solve_complete'" in line and '[HFSS_SOLVE]' in line:
            event = ast.literal_eval(line[line.index('{'):])
            value = float(event['elapsed_seconds'])
            if not math.isfinite(value) or value < 0:
                raise ValueError('Invalid recorded solve duration')
            solves.append({'net': event.get('display_net'), 'seconds': value,
                           'ok': event.get('ok'), 'returncode': event.get('returncode')})
    if not times:
        raise ValueError('No recorded timestamps in PDN log')
    total = (times[-1] - times[0]).total_seconds()
    solver = sum(s['seconds'] for s in solves)
    return {'schemaVersion': 1, 'sourceLog': str(Path(path).resolve()),
            'recordedStart': str(times[0]), 'recordedEnd': str(times[-1]),
            'totalWallSeconds': total, 'solverWallSeconds': solver,
            'nonSolverWallSeconds': total - solver, 'solves': solves,
            'completedWorkers': {k: {'count': len(v), 'wallSeconds': sum(v)} for k, v in workers.items()},
            'meaning': 'Recorded wall time; worker sums are part of non-solver time for sequential runs. No new solve performed.'}


def case_runtime_summary(receipt, case_dir, elapsed):
    """Deduplicate worker receipts and count shared-source work at its owner."""
    directory = Path(case_dir).resolve()
    workers = {}
    references = {}
    def visit(value):
        if isinstance(value, dict):
            if value.get('stage') and value.get('file') and 'connectivityPerformance' in value:
                reference_path = Path(value['file']).resolve()
                if reference_path.is_relative_to(directory):
                    references[str(reference_path)] = value
            if value.get('schema') == 'pdn-edb-inspection/2' and value.get('result') and value.get('operation'):
                result = Path(value['result']).resolve()
                if result.is_relative_to(directory) and value.get('elapsedSeconds') is not None:
                    workers[str(result)] = value
            else:
                for child in value.values():
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(receipt)
    sums = defaultdict(float)
    counts = defaultdict(int)
    for value in workers.values():
        sums[value['operation']] += float(value['elapsedSeconds'])
        counts[value['operation']] += 1
    solver = float(receipt.get('solve', {}).get('elapsed_seconds') or 0)
    accuracy_time = float(receipt.get('hfssDiscreteValidation', {}).get('elapsedSeconds') or 0)
    reference_totals = {'observations': len(references)}
    for metric in ('layoutInstanceRequests', 'connectionQueries', 'connectionCacheHits',
                   'groupCacheHits', 'uniqueConnectionTargets', 'nativeSeconds'):
        reference_totals[metric] = sum(r['connectivityPerformance'].get(metric, 0) for r in references.values())
    for metric in ('distanceChecks', 'searchCacheHits'):
        reference_totals['via' + metric[0].upper() + metric[1:]] = sum(
            r.get('viaSearchPerformance', {}).get(metric, 0) for r in references.values())
    return {'schemaVersion': 1, 'caseWallSeconds': elapsed, 'solverWallSeconds': solver,
            'nonSolverWallSeconds': elapsed - solver,
            'accuracyValidationWallSeconds': accuracy_time,
            'accuracyValidationTimingMeaning': 'Part of nonSolverWallSeconds; includes a separate native Discrete solve when enabled',
            'workerWallSecondsByOperation': dict(sums), 'workerCountsByOperation': dict(counts),
            'referenceDiagnostics': reference_totals,
            'sharedSourceCountedOnlyAtOwner': True, 'allValidationStagesRetained': True}
