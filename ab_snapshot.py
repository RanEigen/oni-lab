"""Environment 01: isolated Linux SimDLL v15 snapshot microbenchmark."""
import argparse
import ctypes as C
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import struct
import subprocess
import sys
import tempfile
import time


def digest(data):
    return hashlib.sha256(data).hexdigest()


def measure(path, w, h, runs):
    lib = C.CDLL(str(path))
    I, P = C.c_int, C.c_void_p

    def bind(name, result, *args):
        fn = getattr(lib, 'SIM_' + name)
        fn.argtypes, fn.restype = args, result
        return fn

    init = bind('Initialize', None, P)
    shutdown = bind('Shutdown', None)
    allocate = bind('HandleMessages', P, I, I, I, P)
    begin = bind('BeginSave', P, C.POINTER(I), I, I)
    end = bind('EndSave', None)
    payload = C.create_string_buffer(struct.pack('<iiBB', w, h, 0, 0))
    header = struct.pack('<8sIII', b'SIMSAVE\0', 15, w+2, h+2)
    expected = 29 + 36*(w+2)*(h+2)
    samples = []
    fingerprint = None
    init(None)
    try:
        if not allocate(1092408308, 10, 1, payload):
            raise ValueError('allocation failed')
        for n in range(5 + runs):
            size = I()
            before = time.perf_counter_ns()
            buf = begin(C.byref(size), 0, 0)
            if not buf:
                raise ValueError('null snapshot')
            try:
                if size.value != expected:
                    raise ValueError(f'expected {expected} bytes, received {size.value}')
                data = C.string_at(buf, expected)
            finally:
                end()
            elapsed = time.perf_counter_ns() - before
            if not data.startswith(header):
                raise ValueError('unexpected SIMSAVE version or dimensions')
            current = digest(data)
            if fingerprint is not None and fingerprint != current:
                raise ValueError('snapshot changed without simulation steps')
            fingerprint = current
            if n >= 5:
                samples.append(elapsed)
    finally:
        shutdown()
    return dict(snapshot_sha256=fingerprint, samples_ns=samples)


def run(args):
    paths = {k: v.resolve(strict=True) for k, v in
             [('original', args.original), ('rust', args.rust)] if v}
    ids = {k: digest(v.read_bytes()) for k, v in paths.items()}
    if len(set(ids.values())) != len(ids):
        raise ValueError('identical backend binaries')
    w, h = (int(x) for x in args.grid.split('x'))
    results = {}
    for key in list(paths) + list(reversed(paths)):
        with tempfile.TemporaryDirectory() as tmp:
            cmd = [sys.executable, str(Path(__file__).resolve()), '--child',
                   str(paths[key]), '--grid', args.grid, '--runs', str(args.runs)]
            proc = subprocess.run(cmd, cwd=tmp, timeout=90, capture_output=True)
            if proc.returncode:
                raise ValueError(f'{key} child exit {proc.returncode}: {proc.stderr[-400:].decode(errors="replace")}')
            obj = json.loads((Path(tmp)/'result.json').read_text())
            if digest(paths[key].read_bytes()) != ids[key]:
                raise ValueError('backend file changed')
            rec = results.setdefault(key, dict(library_sha256=ids[key], samples_ns=[],
                                               snapshot_sha256=obj['snapshot_sha256']))
            if rec['snapshot_sha256'] != obj['snapshot_sha256']:
                raise ValueError('snapshot changed across processes')
            rec['samples_ns'].extend(obj['samples_ns'])
    for rec in results.values():
        times = sorted(rec['samples_ns'])
        rec.update(median_ns=statistics.median(times), p95_ns=times[math.ceil(.95*len(times))-1])
    report = dict(case='blank-v15-begin-copy-end', grid=[w,h], warmup_per_process=5,
                  order=list(paths)+list(reversed(paths)), platform=platform.platform(),
                  affinity=sorted(os.sched_getaffinity(0)), python=platform.python_version(),
                  backends=results, status='single')
    if len(paths) == 2:
        a, b = results['original'], results['rust']
        if a['snapshot_sha256'] != b['snapshot_sha256']:
            report['status'] = 'different'
        else:
            report.update(status='equal', original_over_rust=a['median_ns']/b['median_ns'])
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--original', type=Path)
    p.add_argument('--rust', type=Path)
    p.add_argument('--child', type=Path, help=argparse.SUPPRESS)
    p.add_argument('--grid', choices=['4x4','64x64','256x384'], default='256x384')
    p.add_argument('--runs', type=int, default=30)
    args = p.parse_args()
    if not 1 <= args.runs <= 1000:
        p.error('runs must be in 1..1000')
    if args.child:
        w,h = map(int, args.grid.split('x'))
        Path('result.json').write_text(json.dumps(measure(args.child, w, h, args.runs)))
        return 0
    if not (args.original or args.rust):
        p.error('supply --original and/or --rust')
    result = run(args)
    print(json.dumps(result, indent=2))
    return int(result['status'] == 'different')


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print(exc, file=sys.stderr)
        sys.exit(2)
