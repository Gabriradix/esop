"""Dependency-free, nonblocking ESOP resource monitor.

Embed this file in a Text DAT and create ONE ``ResourceMonitor()`` in the UI
extension; call ``sample()`` or ``snapshot()`` from a timer (about 1 Hz is
enough) and ``close()`` when the extension is destroyed. The module never
imports ``td`` and never uses the TD API.

Public API
----------
``ResourceMonitor()``
    No arguments.

``snapshot(fps=None, td_gpu_mem=None, pids=()) -> dict``
``sample(fps=None, td_gpu_mem=None, pids=()) -> str``
    fps         number or None; frames per second, passed through.
    td_gpu_mem  number or None; GPU memory of the TD process in MiB, passed
                through (snapshot only, not part of the sample() line).
    pids        ESOP child processes to measure. Any of:
                  {'Trainer': 1234, 'Aligner': 5678}     (label -> pid)
                  [('Trainer', 1234), ('Trainer', 99)]   (label, pid) pairs
                  [1234, 5678]                           (labelled 'Child')
                A pid of None is ignored. Pass ``Popen.pid``: figures include
                all descendant processes (venv launcher -> python.exe,
                align -> spirula-sfm.exe).

``close()``
    Stops further polling. Does not wait for a query that is in flight.

snapshot() keys
---------------
Memory values are MiB (1024**2 bytes). Any measurement that is unavailable or
not collected yet is None.

    cpu             0..1, whole system CPU load
    ram_frac        0..1, system RAM used / total
    gpu_util        0..1, utilisation of the first GPU
    vram_frac       0..1, VRAM used / total of the first GPU
    cpu_percent     0..100, same measurement as ``cpu``
    ram_used_mib    system RAM in use
    ram_total_mib   system RAM installed (visible to the OS)
    ram_available_mib
    td_ram_mib      working set of the current (TouchDesigner) process
    vram_used_mib   first GPU, all processes
    vram_total_mib  first GPU
    gpu_temp_c      first GPU temperature, degrees Celsius
    gpus            list of dicts, one per GPU: index (str),
                    utilization_percent, memory_used_mib, memory_total_mib,
                    temperature_c
    gpu_age_seconds age of the GPU figures
    fps             the ``fps`` argument
    td_gpu_mib      the ``td_gpu_mem`` argument
    processes       list, one dict per requested pid, in request order:
                    label (str), pid (int), running (True / False / None while
                    not measured yet), ram_mib (working set, process tree),
                    vram_mib (GPU memory, process tree)

sample() line
-------------
One English line; "GB" means 1024**3 bytes; unavailable values read N/A. A
requested process appears only while it is measured as running. Example (the
separator is a middle dot)::

    CPU 34% . RAM 18.2/31.9 GB . TD 3.9 GB . GPU 87% 64 C . VRAM 5.3/7.9 GB .
    Trainer 2.1 GB VRAM / 1.4 GB RAM . 58 fps

Threading and platforms
-----------------------
The calling thread only reads cheap native counters (CPU/RAM, at most 2 Hz) and
cached values. nvidia-smi and all per-process queries run in a worker thread, at
most once every two seconds, so GPU and process figures are None on the first
call and lag by a few seconds. CPU load needs two samples at least 0.5 s apart.

CPU, RAM and process figures are Windows only (None elsewhere). GPU figures need
nvidia-smi (None without an NVIDIA driver). Per-process GPU memory comes from
``nvidia-smi --query-compute-apps``; Windows (WDDM) drivers usually answer N/A
there, so the "GPU Process Memory / Dedicated Usage" performance counter, which
Task Manager also uses, is the fallback.
"""

import ctypes
import math
import os
import re
import shutil
import subprocess
import threading
import time


_GPU_QUERY = '--query-gpu=index,utilization.gpu,memory.used,memory.total,temperature.gpu'
_APPS_QUERY = '--query-compute-apps=pid,used_memory'
_SEPARATOR = ' \u00b7 '
_MIB = 1024 ** 2
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_PDH_FMT_LARGE = 0x400
_PDH_MORE_DATA = 0x800007D2


class _FileTime(ctypes.Structure):
    _fields_ = [('low', ctypes.c_uint32), ('high', ctypes.c_uint32)]

    def ticks(self):
        return (self.high << 32) | self.low


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ('length', ctypes.c_uint32), ('load', ctypes.c_uint32),
        ('total_phys', ctypes.c_uint64), ('available_phys', ctypes.c_uint64),
        ('total_page', ctypes.c_uint64), ('available_page', ctypes.c_uint64),
        ('total_virtual', ctypes.c_uint64), ('available_virtual', ctypes.c_uint64),
        ('available_extended', ctypes.c_uint64),
    ]


class _ProcessMemory(ctypes.Structure):
    _fields_ = [
        ('cb', ctypes.c_uint32), ('page_faults', ctypes.c_uint32),
        ('peak_working_set', ctypes.c_size_t), ('working_set', ctypes.c_size_t),
        ('peak_paged_pool', ctypes.c_size_t), ('paged_pool', ctypes.c_size_t),
        ('peak_nonpaged_pool', ctypes.c_size_t), ('nonpaged_pool', ctypes.c_size_t),
        ('pagefile', ctypes.c_size_t), ('peak_pagefile', ctypes.c_size_t),
    ]


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ('size', ctypes.c_uint32), ('usage', ctypes.c_uint32), ('pid', ctypes.c_uint32),
        ('heap_id', ctypes.c_size_t), ('module_id', ctypes.c_uint32),
        ('threads', ctypes.c_uint32), ('parent_pid', ctypes.c_uint32),
        ('priority', ctypes.c_int32), ('flags', ctypes.c_uint32),
        ('exe', ctypes.c_wchar * 260),
    ]


class _CounterValue(ctypes.Structure):
    # PDH_FMT_COUNTERVALUE, large-integer member of the union.
    _fields_ = [('status', ctypes.c_uint32), ('large', ctypes.c_int64)]


class _CounterItem(ctypes.Structure):
    _fields_ = [('name', ctypes.c_wchar_p), ('value', _CounterValue)]


def _number(value):
    """Reject non-finite optional measurements rather than displaying nonsense."""
    if value is None:
        return None
    result = float(value)
    return result if math.isfinite(result) and result >= 0 else None


def _field(text):
    """One nvidia-smi CSV field; '[N/A]' and friends become None."""
    try:
        return _number(text.strip())
    except ValueError:
        return None


def _fraction(value, total):
    if value is None or not total:
        return None
    return max(0.0, min(1.0, value / total))


def _requests(pids):
    """Normalise the ``pids`` argument to a list of unique (label, pid) pairs."""
    if not pids:
        return []
    items = pids.items() if hasattr(pids, 'items') else pids
    result, seen = [], set()
    for item in items:
        label, pid = item if isinstance(item, (tuple, list)) else ('Child', item)
        if pid is None or int(pid) <= 0 or int(pid) in seen:
            continue
        seen.add(int(pid))
        result.append((str(label), int(pid)))
    return result


class ResourceMonitor:
    def __init__(self):
        self._closed = False
        self._last_sample = float('-inf')
        self._cpu_previous = None
        self._system = dict(cpu_percent=None, ram_total_mib=None,
                            ram_available_mib=None, td_ram_mib=None)
        # Replaced as whole objects by the worker, never mutated in place.
        self._gpu = []
        self._gpu_time = None
        self._processes = {}
        self._next_query = float('-inf')
        self._worker = None
        self._kernel = None
        self._psapi = None
        self._pdh = None
        self._nvidia = shutil.which('nvidia-smi')
        if os.name == 'nt':
            self._load_windows()
            if self._nvidia is None:
                candidate = os.path.join(os.environ.get('WINDIR', r'C:\Windows'),
                                         'System32', 'nvidia-smi.exe')
                if os.path.isfile(candidate):
                    self._nvidia = candidate

    def _load_windows(self):
        # Private DLL instances, so argtypes do not leak into other users of ctypes.
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        psapi = ctypes.WinDLL('psapi', use_last_error=True)
        handle, dword, boolean = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int
        times = ctypes.POINTER(_FileTime)
        entry = ctypes.POINTER(_ProcessEntry)
        for function, argtypes, restype in (
                (kernel.GetSystemTimes, [times] * 3, boolean),
                (kernel.GlobalMemoryStatusEx, [ctypes.POINTER(_MemoryStatus)], boolean),
                (kernel.GetCurrentProcess, [], handle),
                (kernel.OpenProcess, [dword, boolean, dword], handle),
                (kernel.CloseHandle, [handle], boolean),
                (kernel.GetExitCodeProcess, [handle, ctypes.POINTER(dword)], boolean),
                (kernel.GetProcessTimes, [handle] + [times] * 4, boolean),
                (kernel.CreateToolhelp32Snapshot, [dword, dword], handle),
                (kernel.Process32FirstW, [handle, entry], boolean),
                (kernel.Process32NextW, [handle, entry], boolean),
                (psapi.GetProcessMemoryInfo,
                 [handle, ctypes.POINTER(_ProcessMemory), dword], boolean)):
            function.argtypes = argtypes
            function.restype = restype
        self._kernel, self._psapi = kernel, psapi
        try:
            pdh = ctypes.WinDLL('pdh')
            out = ctypes.POINTER(handle)
            for function, argtypes in (
                    (pdh.PdhOpenQueryW, [ctypes.c_wchar_p, ctypes.c_size_t, out]),
                    (pdh.PdhAddEnglishCounterW,
                     [handle, ctypes.c_wchar_p, ctypes.c_size_t, out]),
                    (pdh.PdhCollectQueryData, [handle]),
                    (pdh.PdhGetFormattedCounterArrayW,
                     [handle, dword, ctypes.POINTER(dword), ctypes.POINTER(dword), handle]),
                    (pdh.PdhCloseQuery, [handle])):
                function.argtypes = argtypes
                function.restype = dword
            self._pdh = pdh
        except (OSError, AttributeError):
            self._pdh = None  # per-process VRAM then depends on nvidia-smi alone

    # -- calling thread: cheap native counters only ---------------------------

    def _working_set_mib(self, handle):
        memory = _ProcessMemory()
        memory.cb = ctypes.sizeof(memory)
        if not self._psapi.GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.cb):
            return None
        return memory.working_set / _MIB

    def _sample_system(self):
        if self._kernel is None:
            return
        idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
        if self._kernel.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel),
                                       ctypes.byref(user)):
            current = (idle.ticks(), kernel.ticks() + user.ticks())
            if self._cpu_previous is not None:
                idle_delta = current[0] - self._cpu_previous[0]
                total_delta = current[1] - self._cpu_previous[1]
                self._system['cpu_percent'] = (
                    max(0.0, min(100.0, 100.0 * (1.0 - idle_delta / total_delta)))
                    if total_delta > 0 else None)
            self._cpu_previous = current
        else:
            self._system['cpu_percent'] = None
        memory = _MemoryStatus()
        memory.length = ctypes.sizeof(memory)
        if self._kernel.GlobalMemoryStatusEx(ctypes.byref(memory)):
            self._system['ram_total_mib'] = memory.total_phys / _MIB
            self._system['ram_available_mib'] = memory.available_phys / _MIB
        else:
            self._system['ram_total_mib'] = self._system['ram_available_mib'] = None
        self._system['td_ram_mib'] = self._working_set_mib(self._kernel.GetCurrentProcess())

    # -- worker thread --------------------------------------------------------

    @staticmethod
    def _parse_gpu(output):
        """Parse one CSV row per GPU; unsupported fields stay unavailable."""
        result = []
        for line in output.splitlines():
            fields = line.strip().split(',')
            if len(fields) != 5:
                continue
            util, used, total, temperature = (_field(f) for f in fields[1:])
            result.append(dict(index=fields[0].strip(), utilization_percent=util,
                               memory_used_mib=used, memory_total_mib=total,
                               temperature_c=temperature))
        return result

    @staticmethod
    def _parse_apps(output):
        """'pid, MiB' rows -> {pid: MiB}; rows without a figure are left out."""
        result = {}
        for line in output.splitlines():
            fields = line.split(',')
            if len(fields) != 2 or not fields[0].strip().isdigit():
                continue
            used = _field(fields[1])
            if used is not None:
                pid = int(fields[0])
                result[pid] = result.get(pid, 0.0) + used  # one row per GPU
        return result

    def _run_nvidia_smi(self, query):
        """Return nvidia-smi's CSV output, or '' when it is unavailable."""
        if not self._nvidia:
            return ''
        try:
            return subprocess.run(
                [self._nvidia, query, '--format=csv,noheader,nounits'],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, errors='replace',
                timeout=5, check=True,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
        except (OSError, subprocess.SubprocessError):
            return ''  # missing/broken driver tool is a supported state (N/A)

    def _process_info(self, pid):
        """(creation time, working set MiB) of a live process, else None."""
        handle = self._kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            code = ctypes.c_uint32()
            if (not self._kernel.GetExitCodeProcess(handle, ctypes.byref(code))
                    or code.value != _STILL_ACTIVE):
                return None
            created, ended, kernel, user = (_FileTime() for _ in range(4))
            if not self._kernel.GetProcessTimes(
                    handle, ctypes.byref(created), ctypes.byref(ended),
                    ctypes.byref(kernel), ctypes.byref(user)):
                return None
            return created.ticks(), self._working_set_mib(handle)
        finally:
            self._kernel.CloseHandle(handle)

    def _children(self):
        """{parent pid: [child pids]} for every process on the system."""
        result = {}
        snapshot = self._kernel.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if snapshot is None or snapshot == ctypes.c_void_p(-1).value:
            return result
        try:
            entry = _ProcessEntry()
            entry.size = ctypes.sizeof(entry)
            ok = self._kernel.Process32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                result.setdefault(entry.parent_pid, []).append(entry.pid)
                ok = self._kernel.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            self._kernel.CloseHandle(snapshot)
        return result

    def _process_tree(self, root, children):
        """{pid: working set MiB} for a live root and its live descendants."""
        info = self._process_info(root)
        if info is None:
            return {}
        tree = {root: info[1]}
        pending = [(root, info[0])]
        while pending:
            parent, parent_created = pending.pop()
            for pid in children.get(parent, ()):
                child = None if pid in tree else self._process_info(pid)
                # Windows reuses pids: a "child" older than its parent is unrelated.
                if child is not None and child[0] >= parent_created:
                    tree[pid] = child[1]
                    pending.append((pid, child[0]))
        return tree

    def _counter_vram(self):
        """{pid: dedicated GPU memory MiB} from the Windows performance counters."""
        result = {}
        if self._pdh is None:
            return result
        query, counter = ctypes.c_void_p(), ctypes.c_void_p()
        if self._pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)):
            return result
        try:
            # The "English" variant works on localised Windows installations too.
            if (self._pdh.PdhAddEnglishCounterW(
                    query, r'\GPU Process Memory(*)\Dedicated Usage', 0,
                    ctypes.byref(counter))
                    or self._pdh.PdhCollectQueryData(query)):
                return result
            size, count = ctypes.c_uint32(0), ctypes.c_uint32(0)
            status = self._pdh.PdhGetFormattedCounterArrayW(
                counter, _PDH_FMT_LARGE, ctypes.byref(size), ctypes.byref(count), None)
            if status != _PDH_MORE_DATA:
                return result
            buffer = ctypes.create_string_buffer(size.value)
            if self._pdh.PdhGetFormattedCounterArrayW(
                    counter, _PDH_FMT_LARGE, ctypes.byref(size), ctypes.byref(count),
                    buffer):
                return result
            for item in (_CounterItem * count.value).from_buffer(buffer):
                match = re.match(r'pid_(\d+)_', item.name or '')
                if match and item.value.status in (0, 1):  # valid / new data
                    pid = int(match.group(1))
                    result[pid] = result.get(pid, 0.0) + item.value.large / _MIB
        finally:
            self._pdh.PdhCloseQuery(query)
        return result

    def _query_processes(self, roots):
        """{root pid: dict(running, ram_mib, vram_mib)}."""
        if self._kernel is None:
            # No process inspection here; only nvidia-smi's per-pid figure exists.
            apps = self._parse_apps(self._run_nvidia_smi(_APPS_QUERY))
            return {pid: dict(running=True if pid in apps else None, ram_mib=None,
                              vram_mib=apps.get(pid)) for pid in roots}
        children = self._children()
        trees = {pid: self._process_tree(pid, children) for pid in roots}
        members = set().union(*trees.values())
        vram = {}
        if members:
            vram = self._parse_apps(self._run_nvidia_smi(_APPS_QUERY))
            if members - set(vram):
                for pid, used in self._counter_vram().items():
                    vram.setdefault(pid, used)
        result = {}
        for root, tree in trees.items():
            ram = [value for value in tree.values() if value is not None]
            gpu = [vram[pid] for pid in tree if pid in vram]
            result[root] = dict(running=bool(tree),
                                ram_mib=sum(ram) if ram else None,
                                vram_mib=sum(gpu) if gpu else None)
        return result

    def _query(self, roots):
        if self._nvidia:
            gpu = self._parse_gpu(self._run_nvidia_smi(_GPU_QUERY))
            if self._closed:
                return
            self._gpu, self._gpu_time = gpu, time.monotonic()
        processes = {}
        if roots:
            try:
                processes = self._query_processes(roots)
            except (OSError, ValueError, ctypes.ArgumentError):
                pass  # keep the monitor alive; these figures read N/A
        if not self._closed:
            self._processes = processes

    # -- public API -----------------------------------------------------------

    def snapshot(self, fps=None, td_gpu_mem=None, pids=()):
        """Return the latest metrics without blocking; keys: module docstring."""
        requests = _requests(pids)
        now = time.monotonic()
        if not self._closed and now - self._last_sample >= 0.5:
            self._sample_system()
            self._last_sample = now
        roots = tuple(pid for _, pid in requests)
        if (not self._closed and (self._nvidia or roots) and now >= self._next_query
                and (self._worker is None or not self._worker.is_alive())):
            self._next_query = now + 2.0
            self._worker = threading.Thread(target=self._query, args=(roots,),
                                            name='esop-resource-monitor', daemon=True)
            self._worker.start()

        result = dict(self._system)
        total, available = result['ram_total_mib'], result['ram_available_mib']
        ram_used = None if total is None or available is None else total - available
        gpus = [dict(gpu) for gpu in self._gpu]
        first = gpus[0] if gpus else {}
        processes, measured = [], self._processes
        for label, pid in requests:
            entry = dict(label=label, pid=pid, running=None, ram_mib=None, vram_mib=None)
            entry.update(measured.get(pid, {}))
            processes.append(entry)
        result.update(
            cpu=_fraction(result['cpu_percent'], 100.0),
            ram_used_mib=ram_used, ram_frac=_fraction(ram_used, total),
            gpu_util=_fraction(first.get('utilization_percent'), 100.0),
            vram_used_mib=first.get('memory_used_mib'),
            vram_total_mib=first.get('memory_total_mib'),
            vram_frac=_fraction(first.get('memory_used_mib'), first.get('memory_total_mib')),
            gpu_temp_c=first.get('temperature_c'),
            gpus=gpus,
            gpu_age_seconds=None if self._gpu_time is None else now - self._gpu_time,
            fps=_number(fps), td_gpu_mib=_number(td_gpu_mem), processes=processes)
        return result

    def sample(self, fps=None, td_gpu_mem=None, pids=()):
        """Return the one-line status text for the UI strip."""
        return self._format(self.snapshot(fps, td_gpu_mem, pids))

    @staticmethod
    def _format(data):
        def percent(value):
            return 'N/A' if value is None else '{:.0f}%'.format(value * 100)

        def gb(mib, unit=' GB'):
            return 'N/A' if mib is None else '{:.1f}{}'.format(mib / 1024, unit)

        def pair(used, total):
            if used is None or total is None:
                return 'N/A'
            return '{}/{}'.format(gb(used, ''), gb(total))

        temperature = data['gpu_temp_c']
        gpu = 'GPU ' + percent(data['gpu_util'])
        if temperature is not None:
            gpu += ' {:.0f}\u00b0C'.format(temperature)
        parts = ['CPU ' + percent(data['cpu']),
                 'RAM ' + pair(data['ram_used_mib'], data['ram_total_mib']),
                 'TD ' + gb(data['td_ram_mib']), gpu,
                 'VRAM ' + pair(data['vram_used_mib'], data['vram_total_mib'])]
        for process in data['processes']:
            if process['running']:
                vram = process['vram_mib']
                text = '{} {} VRAM'.format(process['label'], gb(vram))
                if process['ram_mib'] is not None:
                    text += ' / {} RAM'.format(gb(process['ram_mib']))
                parts.append(text)
        if data['fps'] is not None:
            parts.append('{:.0f} fps'.format(data['fps']))
        return _SEPARATOR.join(parts)

    def close(self):
        """Prevent further polling without blocking on an in-flight query."""
        self._closed = True
