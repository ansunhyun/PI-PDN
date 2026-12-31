"""Observe hardware without changing global power, driver or CPU affinity settings."""
import os
from pathlib import Path
import shutil
import subprocess

import psutil


def memory_budget(total, available, maximum_percent=90, reserve_gib=8):
    budget = min(total * maximum_percent / 100, available - reserve_gib * 2**30)
    if budget < 2**30:
        raise ValueError('SYSTEM_MEMORY_UNAVAILABLE: less than 1 GiB available after reserve')
    return max(1, int(budget // 2**30))


def gpu_policy(version, description, route='SIwave-HFSSRegion'):
    release = str(version)
    newer = release.startswith('2026.')
    workstation = any(x in description.lower() for x in ('rtx a4000', 'quadro', 'workstation', 'rtx'))
    supported_family = any(x in description.lower() for x in ('tesla', 'a100', 'a30', 'gv100'))
    hardware_supported = supported_family and (not workstation or 'gv100' in description.lower())
    return {'solverAccelerationEnabled': False, 'release': release, 'solverRoute': route,
            'hardwareSupport': 'candidate_requires_exact_model_check' if hardware_supported else 'not_verified_or_unsupported',
            'cudssBeta': True, 'directSolverRequired': True,
            'frequencySweepSupport': 'requires_save_fields' if newer else 'unsupported',
            'reason': 'Workstation RTX/Quadro (except GV100) are excluded by the HFSS frequency-domain '
                      'GPU support table; SIwave-HFSS Region activation is not established. '
                      + ('2026 R1 cuDSS extends sweep support only with Save Fields and Direct solver.'
                         if newer else '2025 R2 cuDSS supports adaptive solves only, not frequency sweeps.')}


def inventory(workspace, version='2025.2'):
    memory = psutil.virtual_memory()
    gpu = {'status': 'not_detected', 'solverAccelerationEnabled': False}
    executable = shutil.which('nvidia-smi')
    if executable:
        try:
            result = subprocess.run([executable, '--query-gpu=name,memory.total,driver_version',
                '--format=csv,noheader'], capture_output=True, text=True, timeout=5,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            gpu.update(status='detected' if result.returncode == 0 else 'probe_failed',
                       description=result.stdout.strip())
        except (OSError, subprocess.TimeoutExpired):
            gpu['status'] = 'probe_failed'
    gpu.update(gpu_policy(version, gpu.get('description', '')))
    disk = shutil.disk_usage(Path(workspace))
    try:
        affinity = psutil.Process().cpu_affinity()
    except (AttributeError, psutil.Error):
        affinity = None
    return {'physicalCores': psutil.cpu_count(logical=False),
            'logicalProcessors': psutil.cpu_count(), 'parentCpuAffinity': affinity,
            'parentAffinityRestricted': bool(affinity and len(affinity) < (psutil.cpu_count() or 1)),
            'memoryTotalGiB': round(memory.total / 2**30, 2),
            'memoryAvailableGiB': round(memory.available / 2**30, 2),
            'solverMemoryBudgetGiB': memory_budget(memory.total, memory.available),
            'workspace': str(Path(workspace).resolve()), 'workspaceFreeGiB': round(disk.free/2**30, 2),
            'gpu': gpu, 'caseExecution': 'sequential',
            'gpuReason': gpu['reason']}
