import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class SnapshotBenchmark(unittest.TestCase):
    def test_comparison(self):
        root = Path(__file__).resolve().parent
        src = (root/'tests/reference_init_backend.cpp').read_text()
        with tempfile.TemporaryDirectory() as tmp:
            def build(name, code):
                lib = Path(tmp)/(name+'.so')
                subprocess.run(['c++','-std=c++23','-pthread','-shared','-fPIC',
                                '-DTEST_REFERENCE_BORDER','-x','c++','-','-o',lib],
                               input=code, text=True, check=True)
                return lib

            def invoke(expected, *args):
                r = subprocess.run([sys.executable,root/'ab_snapshot.py','--grid','4x4',
                                    '--runs','2','--original',a,*args],capture_output=True)
                self.assertEqual(r.returncode, expected, r.stderr)
                return json.loads(r.stdout) if r.stdout else {}

            a = build('a', src)
            b = build('b', src+'\nextern "C" int distinct(){return 1;}')
            c = build('c', src.replace('block[29] = marker;', 'block[29] = marker+1;'))
            self.assertEqual(invoke(0)['status'], 'single')
            invoke(2,'--rust',a)
            equal = invoke(0,'--rust',b)
            self.assertGreater(equal['original_over_rust'],0)
            self.assertEqual(len(equal['backends']['rust']['samples_ns']),4)
            different = invoke(1,'--rust',c)
            self.assertEqual(different['status'],'different')
            self.assertNotIn('original_over_rust',different)
